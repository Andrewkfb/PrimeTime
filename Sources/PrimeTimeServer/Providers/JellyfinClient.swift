import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import PrimeTimeCore

enum JellyfinError: Error {
    case invalidResponse
    case httpStatus(Int)
}

// Never forward the dedicated API key to a redirect destination.
private final class NoRedirects: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) { completionHandler(nil) }
}

struct JellyfinClient: LibraryProvider {
    typealias Transport = @Sendable (URLRequest) async throws -> (Data, Int)
    let configuration: JellyfinConfiguration
    let transport: Transport

    init(configuration: JellyfinConfiguration, transport: Transport? = nil) {
        self.configuration = configuration
        if let transport {
            self.transport = transport
        } else {
            let settings = URLSessionConfiguration.ephemeral
            settings.timeoutIntervalForRequest = 10
            settings.timeoutIntervalForResource = 15
            let session = URLSession(configuration: settings, delegate: NoRedirects(), delegateQueue: nil)
            self.transport = { request in
                let (data, response) = try await session.data(for: request)
                guard let response = response as? HTTPURLResponse else { throw JellyfinError.invalidResponse }
                return (data, response.statusCode)
            }
        }
    }

    func libraries() async throws -> [MediaLibrary] {
        let url = configuration.baseURL.appendingPathComponent("Library/VirtualFolders")
        var request = URLRequest(url: url)
        // Jellyfin 12 rejects the legacy X-Emby-Token header with 401.
        request.setValue("MediaBrowser Token=\"\(configuration.apiKey)\"", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, status) = try await transport(request)
        guard status == 200 else { throw JellyfinError.httpStatus(status) }
        return try JSONDecoder().decode([VirtualFolder].self, from: data).map {
            MediaLibrary(id: $0.itemID, name: $0.name, kind: $0.collectionType)
        }
    }
}

private struct VirtualFolder: Decodable {
    let itemID: String
    let name: String
    let collectionType: String?
    enum CodingKeys: String, CodingKey {
        case itemID = "ItemId", name = "Name", collectionType = "CollectionType"
    }
}
