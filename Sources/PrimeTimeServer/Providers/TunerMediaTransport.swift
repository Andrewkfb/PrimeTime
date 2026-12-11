import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import HTTPTypes
import Hummingbird

/// Reads finite byte ranges from Jellyfin so neither FoundationNetworking nor the response
/// writer buffers a movie. Each downstream writer holds at most one block at a time.
enum TunerMediaTransport {
    private static let blockSize: Int64 = 2 * 1024 * 1024

    static func open(_ request: URLRequest) async throws -> TunerSourceResponse {
        guard let lease = TunerSourceLease.acquire() else { throw TunerTransferError.unavailable }
        let probe = try await fetch(request, bytes: 0...0)
        guard probe.status == 206 else {
            // Only a missing item or an empty file passes through. Anything else (for example a
            // proxy that strips Range and answers 200) must not reach the tuner as a short body.
            guard [404, 416].contains(probe.status) else { throw TunerTransferError.unavailable }
            var headers = HTTPFields()
            headers[.contentRange] = probe.response.value(forHTTPHeaderField: "Content-Range")
            return TunerSourceResponse(status: probe.status, headers: headers, body: .init())
        }

        guard let range = probe.response.value(forHTTPHeaderField: "Content-Range"),
              let total = Int64(range.split(separator: "/").last ?? ""), total > 0,
              probe.matches(bytes: 0...0, total: total) else { throw TunerTransferError.unavailable }
        let requestedRange = request.value(forHTTPHeaderField: "Range")
        guard let bounds = bounds(for: requestedRange, total: total) else {
            return TunerSourceResponse(status: 416, headers: [.contentRange: "bytes */\(total)"], body: .init())
        }
        var headers: HTTPFields = [.acceptRanges: "bytes"]
        headers[.contentType] = probe.response.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
        headers[.contentLength] = String(bounds.upperBound - bounds.lowerBound + 1)
        if requestedRange != nil {
            headers[.contentRange] = "bytes \(bounds.lowerBound)-\(bounds.upperBound)/\(total)"
        }
        let status = requestedRange == nil ? 200 : 206
        if request.httpMethod == "HEAD" {
            return TunerSourceResponse(status: status, headers: headers, body: .init())
        }
        let body = ResponseBody { writer in
            defer { withExtendedLifetime(lease) {} }
            var start = bounds.lowerBound
            while start <= bounds.upperBound {
                try Task.checkCancellation()
                let end = start + min(blockSize - 1, bounds.upperBound - start)
                let slice = start...end
                let block = slice == 0...0 ? probe : try await fetch(request, bytes: slice, validator: probe.validator)
                guard block.matches(bytes: slice, total: total), block.validator == probe.validator else {
                    throw TunerTransferError.unavailable
                }
                try await writer.write(ByteBuffer(bytes: block.data))
                start = end + 1
            }
            try await writer.finish(nil)
        }
        return TunerSourceResponse(status: status, headers: headers, body: body)
    }

    private static func bounds(for range: String?, total: Int64) -> ClosedRange<Int64>? {
        guard let range else { return 0...(total - 1) }
        let parts = range.dropFirst("bytes=".count).split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 2 else { return nil }
        if parts[0].isEmpty {
            guard let suffix = Int64(parts[1]), suffix > 0 else { return nil }
            return (total - min(suffix, total))...(total - 1)
        }
        guard let start = Int64(parts[0]), start >= 0, start < total else { return nil }
        if parts[1].isEmpty { return start...(total - 1) }
        guard let end = Int64(parts[1]), end >= start else { return nil }
        return start...min(end, total - 1)
    }

    private static func fetch(_ original: URLRequest, bytes: ClosedRange<Int64>, validator: String? = nil) async throws -> TunerBlock {
        var request = original
        request.httpMethod = "GET"
        request.setValue("bytes=\(bytes.lowerBound)-\(bytes.upperBound)", forHTTPHeaderField: "Range")
        request.setValue(validator, forHTTPHeaderField: "If-Range")

        let read = TunerBlockRead(length: Int(bytes.upperBound - bytes.lowerBound + 1))
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 8
        configuration.timeoutIntervalForResource = 15
        configuration.urlCache = nil
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.connectionProxyDictionary = [:]
        let session = URLSession(configuration: configuration, delegate: read, delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let task = session.dataTask(with: request)
        return try await withTaskCancellationHandler {
            try await read.start(task)
        } onCancel: {
            task.cancel()
        }
    }
}

private final class TunerSourceLease: Sendable {
    private static let slots = DispatchSemaphore(value: 16)
    private init() {}
    static func acquire() -> TunerSourceLease? {
        slots.wait(timeout: .now()) == .success ? TunerSourceLease() : nil
    }
    deinit { Self.slots.signal() }
}

private enum TunerTransferError: Error { case unavailable }

private struct TunerBlock: Sendable {
    let response: HTTPURLResponse
    let data: Data

    var status: Int { response.statusCode }
    var validator: String? {
        if let tag = response.value(forHTTPHeaderField: "ETag"), !tag.hasPrefix("W/") { return tag }
        return response.value(forHTTPHeaderField: "Last-Modified")
    }

    func matches(bytes: ClosedRange<Int64>, total: Int64) -> Bool {
        status == 206 && data.count == bytes.upperBound - bytes.lowerBound + 1
            && response.value(forHTTPHeaderField: "Content-Range") == "bytes \(bytes.lowerBound)-\(bytes.upperBound)/\(total)"
    }
}

private final class TunerBlockRead: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let length: Int
    // The delegate queue serializes all callbacks after the task starts.
    private var response: HTTPURLResponse?
    private var data = Data()
    // The callback may arrive before start if the caller cancels while the task is suspended.
    private let lock = NSLock()
    private var result: Result<TunerBlock, any Error>?
    private var waiter: CheckedContinuation<TunerBlock, any Error>?

    init(length: Int) { self.length = length }

    func start(_ task: URLSessionTask) async throws -> TunerBlock {
        try await withCheckedThrowingContinuation { continuation in
            lock.withLock {
                if let result { continuation.resume(with: result) }
                else { waiter = continuation }
            }
            task.resume()
        }
    }

    private func complete(_ result: Result<TunerBlock, any Error>) {
        let continuation = lock.withLock { () -> CheckedContinuation<TunerBlock, any Error>? in
            guard self.result == nil else { return nil }
            self.result = result
            defer { waiter = nil }
            return waiter
        }
        continuation?.resume(with: result)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping @Sendable (URLSession.ResponseDisposition) -> Void) {
        guard let http = response as? HTTPURLResponse else {
            complete(.failure(TunerTransferError.unavailable))
            completionHandler(.cancel)
            return
        }
        guard http.statusCode == 206 else {
            complete(.success(TunerBlock(response: http, data: Data())))
            completionHandler(.cancel)
            return
        }
        guard http.expectedContentLength == Int64(length) else {
            complete(.failure(TunerTransferError.unavailable))
            completionHandler(.cancel)
            return
        }
        self.response = http
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard data.count <= length - self.data.count else {
            complete(.failure(TunerTransferError.unavailable))
            dataTask.cancel()
            return
        }
        self.data.append(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: (any Error)?) {
        if error == nil, let response, data.count == length {
            complete(.success(TunerBlock(response: response, data: data)))
        } else {
            complete(.failure(TunerTransferError.unavailable))
        }
    }
}
