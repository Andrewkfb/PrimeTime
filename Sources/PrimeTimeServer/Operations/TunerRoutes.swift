import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HTTPTypes
import PrimeTimeCore

enum TunerSourceAccess: String, Codable, Sendable { case unchecked, available, missing, unavailable }

struct TunerSourceResponse: Sendable {
    var status: Int
    var headers: HTTPFields
    var body: ResponseBody
    var cancel: @Sendable () -> Void = {}
}

private struct TunerAiring: Encodable, Sendable {
    let start: Date
    let end: Date
    let airingKind: String?
    let inPoint: Double?
    let outPoint: Double?
    let loop: Bool?
    let sourcePath: String?

    init(_ airing: Airing, includeSource: Bool) {
        start = airing.start
        end = airing.end
        airingKind = airing.airingKind
        inPoint = airing.inPoint
        outPoint = airing.outPoint
        loop = airing.loop
        sourcePath = includeSource && airing.itemID > 0 ? "/v1/channels/\(airing.channelID)/airings/\(airing.id)/source" : nil
    }
}

private struct TunerNow: ResponseEncodable {
    let current: TunerAiring?
    let next: TunerAiring?
}

private struct TunerStatus: ResponseCodable {
    let sourceAccess: TunerSourceAccess
}

/// This router runs only on the Unix socket. It has no admin middleware or publicly served paths.
func makeTunerRouter(
    services: AppServices, clock: @escaping @Sendable () -> Date = { Date() },
    open: @escaping @Sendable (URLRequest) async throws -> TunerSourceResponse
) -> Router<BasicRequestContext> {
    let router = Router()
    let channels = ChannelStore(db: services.db)
    let guide = GuideQueries(db: services.db, provider: nil)
    let provider = services.provider as? JellyfinClient
    let db = services.db

    router.get("/v1/channels/:id/now") { _, context -> TunerNow in
        let id = try context.parameters.require("id", as: Int.self)
        guard let channel = try channels.summary(id: id) else { throw HTTPError(.notFound) }
        let now = try await guide.now(channel: channel, at: clock(), live: services.live)
        return TunerNow(current: now.current.map { TunerAiring($0, includeSource: true) },
                        next: now.next.map { TunerAiring($0, includeSource: false) })
    }

    router.get("/v1/channels/:id/live") { _, context -> LiveStreamResponse in
        let id = try context.parameters.require("id", as: Int.self)
        guard let creator = try channels.liveCreator(channelID: id), let live = services.live,
              let url = try? await live.resolve(channelID: id, creator: creator) else {
            throw HTTPError(.serviceUnavailable)
        }
        return LiveStreamResponse(url: url.absoluteString)
    }

    router.get("/v1/source-status") { _, _ -> TunerStatus in
        let now = Int(clock().timeIntervalSince1970)
        let source = try db.query("""
            SELECT i.provider_id, i.missing FROM airings a JOIN items i ON a.item_id = i.id
            WHERE a.start <= ? AND a.end > ? ORDER BY i.missing, a.channel_id LIMIT 1
            """, now, now).first
        guard let source else { return TunerStatus(sourceAccess: .unchecked) }
        guard let id = source.string("provider_id"), source.bool("missing") != true else {
            return TunerStatus(sourceAccess: .missing)
        }
        guard let provider, let upstream = try? await open(provider.tunerSourceRequest(itemID: id, method: "GET", range: "bytes=0-0")) else {
            return TunerStatus(sourceAccess: .unavailable)
        }
        defer { upstream.cancel() }
        let status: TunerSourceAccess
        switch upstream.status {
        case 206: status = .available
        case 404: status = .missing
        default: status = .unavailable
        }
        return TunerStatus(sourceAccess: status)
    }

    @Sendable func source(_ request: Request, _ context: BasicRequestContext) async throws -> Response {
        let channel = try context.parameters.require("id", as: Int.self)
        let airing = try context.parameters.require("airing", as: Int.self)
        let now = Int(clock().timeIntervalSince1970)
        // FFmpeg can issue a second range read while the previous slice is winding down.
        guard let id = try db.query("""
            SELECT i.provider_id FROM airings a JOIN items i ON a.item_id = i.id
            WHERE a.id = ? AND a.channel_id = ? AND a.start <= ? AND a.end > ? AND i.missing = 0
            """, airing, channel, now, now - 5).first?.string("provider_id") else {
            throw HTTPError(.notFound)
        }
        guard let provider else { throw HTTPError(.serviceUnavailable) }
        let range = request.headers[.range]
        if let range, range.utf8.count > 60 || range.wholeMatch(of: /bytes=(?:[0-9]+-[0-9]*|-[0-9]+)/) == nil {
            throw HTTPError(.badRequest)
        }
        let upstream: TunerSourceResponse
        do {
            upstream = try await open(provider.tunerSourceRequest(itemID: id, method: request.method.rawValue, range: range))
        } catch {
            throw HTTPError(.badGateway)
        }
        var headers: HTTPFields = [.cacheControl: "no-store"]
        for name in [HTTPField.Name.contentType, .contentLength, .contentRange, .acceptRanges] {
            headers[name] = upstream.headers[name]
        }
        switch upstream.status {
        case 200 where range == nil, 206 where upstream.headers[.contentRange] != nil:
            let status = HTTPResponse.Status(code: upstream.status)
            if request.method == .head {
                upstream.cancel()
                return Response(status: status, headers: headers)
            }
            return Response(status: status, headers: headers, body: upstream.body)
        case 416:
            upstream.cancel()
            headers[.contentType] = nil
            headers[.contentLength] = "0"
            return Response(status: .rangeNotSatisfiable, headers: headers)
        case 404:
            upstream.cancel()
            throw HTTPError(.notFound)
        default:
            upstream.cancel()
            throw HTTPError(.badGateway)
        }
    }

    router.get("/v1/channels/:id/airings/:airing/source", use: source)
    router.head("/v1/channels/:id/airings/:airing/source", use: source)
    return router
}
