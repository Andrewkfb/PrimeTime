import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
#if canImport(FoundationXML)
import FoundationXML
#endif

struct LiveConfiguration: Sendable {
    var twitchClientID: String?
    var twitchClientSecret: String?
    var youtubeAPIKey: String?
    var resolverURL: URL?

    init(environment: [String: String] = ProcessInfo.processInfo.environment) throws {
        twitchClientID = environment["TWITCH_CLIENT_ID"].flatMap { $0.isEmpty ? nil : $0 }
        twitchClientSecret = environment["TWITCH_CLIENT_SECRET"].flatMap { $0.isEmpty ? nil : $0 }
        youtubeAPIKey = environment["YOUTUBE_API_KEY"].flatMap { $0.isEmpty ? nil : $0 }
        guard [twitchClientID, twitchClientSecret, youtubeAPIKey].compactMap({ $0 }).allSatisfy({ !$0.contains("\r") && !$0.contains("\n") }) else {
            throw ConfigurationError("Live API credentials must be single-line values.")
        }
        let text = environment["STREAMLINK_URL"] ?? ""
        if !text.isEmpty {
            guard let url = URL(string: text), url.scheme == "http", url.host != nil, url.user == nil,
                  url.password == nil, url.query == nil, url.fragment == nil else {
                throw ConfigurationError("STREAMLINK_URL must be an internal HTTP base URL.")
            }
            resolverURL = url
        } else { resolverURL = nil }
    }
}

enum LiveError: Error, Equatable { case notConfigured, invalidResponse, upstream, quotaExhausted, httpStatus(Int) }



struct LiveHTTP: Sendable {
    var send: @Sendable (URLRequest) async throws -> Data

    static let network = LiveHTTP { request in
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 20
        config.timeoutIntervalForResource = 25
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw LiveError.upstream }
        guard (200..<300).contains(http.statusCode) else { throw LiveError.httpStatus(http.statusCode) }
        guard data.count <= 2_000_000 else { throw LiveError.upstream }
        return data
    }
}

private struct TwitchToken: Decodable { var access_token: String; var expires_in: Int }
private struct TwitchStreams: Decodable {
    struct Stream: Decodable { var title: String; var started_at: String; var type: String }
    var data: [Stream]
}
private struct YouTubeChannels: Decodable { struct Channel: Decodable { var id: String }; var items: [Channel] }
private struct YouTubeVideos: Decodable, Sendable {
    struct Video: Decodable, Sendable {
        struct Snippet: Decodable, Sendable { var title: String; var liveBroadcastContent: String? }
        struct Details: Decodable, Sendable { var actualStartTime: String?; var actualEndTime: String? }
        var id: String
        var snippet: Snippet?
        var liveStreamingDetails: Details?
    }
    var items: [Video]
}

private final class RSSVideoIDs: NSObject, XMLParserDelegate {
    var ids: [String] = []
    private var inEntry = false
    private var inVideoID = false
    private var value = ""
    func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName: String?, attributes: [String: String]) {
        if elementName == "entry" { inEntry = true }
        if inEntry && elementName == "yt:videoId" { inVideoID = true; value = "" }
    }
    func parser(_ parser: XMLParser, foundCharacters string: String) { if inVideoID { value += string } }
    func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName: String?) {
        if elementName == "yt:videoId" {
            if value.count == 11 { ids.append(value) }
            inVideoID = false
        }
        if elementName == "entry" { inEntry = false }
    }
}

actor LiveMonitor {
    let configuration: LiveConfiguration
    let http: LiveHTTP
    private var values: [Int: (url: String, status: LiveStatus)] = [:]
    private var channelIDs: [String: String] = [:]
    private var token: (value: String, expires: Date)?
    private var checking: Set<Int> = []
    private let settings: SettingsStore
    private var generation = 0
    private var enabled: Bool { (try? settings.liveEnabled()) == true }

    func settingsChanged() {
        generation += 1
        values.removeAll()
    }

    private let budget: YouTubeBudget
    private let log: OperationLog?
    private var terminalVideos: Set<String> = []
    private var pendingVideos: [(ids: [String], continuation: CheckedContinuation<YouTubeVideos, any Error>)] = []
    private var videoFlushScheduled = false


    init(configuration: LiveConfiguration, http: LiveHTTP = .network, db: Database? = nil, log: OperationLog? = nil) {
        // Tests get an isolated budget; production always supplies its persistent database.
        let storage = db ?? (try! Database(path: ":memory:"))
        if db == nil { try! storage.migrate() }
        self.settings = SettingsStore(db: storage)
        self.budget = YouTubeBudget(db: storage)
        self.log = log
        self.configuration = configuration
        self.http = http
    }

    func status(channelID: Int, creator: LiveCreator) -> LiveStatus {
        guard enabled else { return LiveStatus(state: "disabled", title: nil, watchURL: nil, startedAt: nil, checkedAt: nil, message: "Live creator streaming is disabled in Settings.") }
        guard let entry = values[channelID], entry.url == creator.url else { return .checking }
        let interval: TimeInterval = creator.platform == .twitch ? 60 : 120
        if let checked = entry.status.checkedAt, Date().timeIntervalSince(checked) > interval * 3 {
            return LiveStatus(state: "unavailable", title: nil, watchURL: nil, startedAt: nil,
                              checkedAt: checked, message: "Live status is out of date.")
        }
        return entry.status
    }

    func poll(_ channels: [(Int, LiveCreator)]) async {
        guard enabled else { values.removeAll(); return }
        let ids = Set(channels.map(\.0))
        values = values.filter { ids.contains($0.key) }
        await withTaskGroup(of: Void.self) { group in
            for (id, creator) in channels {
                let interval: TimeInterval = creator.platform == .twitch ? 60 : 120
                let old = values[id]
                if old?.url != creator.url || old?.status.checkedAt.map({ Date().timeIntervalSince($0) >= interval }) != false {
                    group.addTask { await self.refresh(channelID: id, creator: creator) }
                }
            }
        }
    }

    func refresh(channelID: Int, creator: LiveCreator) async {
        guard enabled, checking.insert(channelID).inserted else { return }
        let startedGeneration = generation
        defer { checking.remove(channelID) }
        var status: LiveStatus
        do {
            status = try await creator.platform == .twitch ? twitch(creator) : youtube(creator)
        } catch {
            status = LiveStatus(state: "unavailable", title: nil, watchURL: nil, startedAt: nil,
                                checkedAt: Date(), message: (error as? LiveError) == .notConfigured
                                    ? "Set the platform API credentials on the server." : "Live status check failed.")
        }
        guard enabled, generation == startedGeneration else { return }
        if status.state == "live", status.startedAt == nil {
            status.startedAt = values[channelID]?.url == creator.url && values[channelID]?.status.state == "live"
                ? values[channelID]?.status.startedAt ?? values[channelID]?.status.checkedAt : status.checkedAt
        }
        if values[channelID]?.status.state != status.state {
            log?.record(.live, outcome: status.state == "live" ? .live : status.state == "offline" ? .offline : .unavailable, id: channelID)
        }
        values[channelID] = (creator.url, status)
    }

    private func twitch(_ creator: LiveCreator) async throws -> LiveStatus {
        guard let id = configuration.twitchClientID, let secret = configuration.twitchClientSecret else { throw LiveError.notConfigured }
        if token?.expires ?? .distantPast <= Date().addingTimeInterval(60) {
            var request = URLRequest(url: URL(string: "https://id.twitch.tv/oauth2/token")!)
            request.httpMethod = "POST"
            request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
            var body = URLComponents(); body.queryItems = [URLQueryItem(name: "client_id", value: id),
                URLQueryItem(name: "client_secret", value: secret), URLQueryItem(name: "grant_type", value: "client_credentials")]
            request.httpBody = Data((body.percentEncodedQuery ?? "").utf8)
            let response = try JSONDecoder().decode(TwitchToken.self, from: try await http.send(request))
            token = (response.access_token, Date().addingTimeInterval(TimeInterval(response.expires_in)))
        }
        guard enabled else { throw LiveError.notConfigured }
        var parts = URLComponents(string: "https://api.twitch.tv/helix/streams")!
        parts.queryItems = [URLQueryItem(name: "user_login", value: creator.twitchLogin)]
        var request = URLRequest(url: parts.url!)
        request.setValue("Bearer \(token!.value)", forHTTPHeaderField: "Authorization")
        request.setValue(id, forHTTPHeaderField: "Client-Id")
        let usedToken = token?.value
        let data: Data
        do { data = try await http.send(request) }
        catch {
            if let error = error as? LiveError, [LiveError.httpStatus(401), .httpStatus(403)].contains(error), token?.value == usedToken {
                token = nil
            }
            throw error
        }
        let streams = try JSONDecoder().decode(TwitchStreams.self, from: data)
        guard let stream = streams.data.first(where: { $0.type == "live" }) else { return offline() }
        return LiveStatus(state: "live", title: stream.title, watchURL: creator.url,
                          startedAt: Self.parseDate(stream.started_at), checkedAt: Date(), message: nil)
    }

    private func youtube(_ creator: LiveCreator) async throws -> LiveStatus {
        guard let key = configuration.youtubeAPIKey else { throw LiveError.notConfigured }
        var id = creator.youtubeID
        if id == nil, let handle = creator.youtubeHandle {
            if let cached = channelIDs[handle] { id = cached }
            else {
                var parts = URLComponents(string: "https://www.googleapis.com/youtube/v3/channels")!
                parts.queryItems = [URLQueryItem(name: "part", value: "id"), URLQueryItem(name: "forHandle", value: handle),
                                    URLQueryItem(name: "key", value: key)]
                try budget.reserve()
                let found = try JSONDecoder().decode(YouTubeChannels.self, from: try await http.send(URLRequest(url: parts.url!)))
                id = found.items.first?.id
                if let id { channelIDs[handle] = id }
            }
        }
        guard enabled else { throw LiveError.notConfigured }
        guard let id else { throw LiveError.invalidResponse }
        var rss = URLComponents(string: "https://www.youtube.com/feeds/videos.xml")!
        rss.queryItems = [URLQueryItem(name: "channel_id", value: id)]
        let parserData = try await http.send(URLRequest(url: rss.url!))
        let collector = RSSVideoIDs()
        let parser = XMLParser(data: parserData); parser.delegate = collector
        guard parser.parse() else { throw LiveError.invalidResponse }
        let ids = Array(collector.ids.prefix(15))
        guard !ids.isEmpty else { return offline() }
        let candidates = ids.filter { !terminalVideos.contains($0) }
        guard !candidates.isEmpty else { return offline() }
        let videos = try await batchedVideos(candidates)
        guard let video = videos.items.first(where: { $0.id.count == 11 && $0.id.allSatisfy { "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-".contains($0) }
            && $0.snippet?.liveBroadcastContent == "live" &&
            $0.liveStreamingDetails?.actualStartTime != nil && $0.liveStreamingDetails?.actualEndTime == nil }) else { return offline() }
        return LiveStatus(state: "live", title: video.snippet?.title, watchURL: "https://www.youtube.com/watch?v=\(video.id)",
                          startedAt: video.liveStreamingDetails?.actualStartTime.flatMap(Self.parseDate),
                          checkedAt: Date(), message: nil)
    }

    /// Coalesce concurrent RSS checks, up to 50 IDs per videos.list request. Keep polling live and
    /// upcoming entries even when RSS is unchanged so stream starts and ends remain detectable.
    private func batchedVideos(_ ids: [String]) async throws -> YouTubeVideos {
        try await withCheckedThrowingContinuation { continuation in
            pendingVideos.append((ids, continuation))
            if !videoFlushScheduled {
                videoFlushScheduled = true
                Task {
                    try? await Task.sleep(for: .milliseconds(50))
                    await self.flushVideos()
                }
            }
        }
    }

    private func flushVideos() async {
        let pending = pendingVideos; pendingVideos = []; videoFlushScheduled = false
        let ids = Array(Set(pending.flatMap(\.ids))).sorted()
        do {
            var result: [YouTubeVideos.Video] = []
            for offset in stride(from: 0, to: ids.count, by: 50) {
                guard enabled else { throw LiveError.notConfigured }
                let batch = Array(ids[offset..<min(offset + 50, ids.count)])
                var parts = URLComponents(string: "https://www.googleapis.com/youtube/v3/videos")!
                parts.queryItems = [URLQueryItem(name: "part", value: "snippet,liveStreamingDetails"),
                    URLQueryItem(name: "id", value: batch.joined(separator: ",")), URLQueryItem(name: "key", value: configuration.youtubeAPIKey)]
                try budget.reserve()
                let response = try JSONDecoder().decode(YouTubeVideos.self, from: try await http.send(URLRequest(url: parts.url!)))
                result += response.items
                // Only a definitive non-live result is terminal. Missing results may be upcoming/private.
                for video in response.items where video.liveStreamingDetails?.actualEndTime != nil || video.snippet?.liveBroadcastContent == "none" {
                    terminalVideos.insert(video.id)
                }
                if terminalVideos.count > 20000 { terminalVideos.removeAll(keepingCapacity: true) }
            }
            for entry in pending {
                entry.continuation.resume(returning: YouTubeVideos(items: result.filter { entry.ids.contains($0.id) }))
            }
        } catch {
            for entry in pending { entry.continuation.resume(throwing: error) }
        }
    }

    func diagnostics() async -> LiveDiagnostics {
        var state = enabled ? "not configured" : "disabled"
        var version: String?
        if enabled, let base = configuration.resolverURL {
            struct Health: Decodable { var version: String }
            do {
                version = try JSONDecoder().decode(Health.self, from: try await http.send(URLRequest(url: base.appendingPathComponent("health")))).version
                state = "reachable"
            } catch { state = "unavailable" }
        }
        return LiveDiagnostics(sidecar: state, streamlinkVersion: version,
            twitchToken: configuration.twitchClientID == nil ? "not configured" : (token?.expires ?? .distantPast) > Date() ? "valid" : "pending or expired",
            youtubeUsed: (try? budget.used()) ?? 0, youtubeBudget: YouTubeBudget.limit, youtubeDay: YouTubeBudget.day(Date()))
    }

    private func offline() -> LiveStatus {
        LiveStatus(state: "offline", title: nil, watchURL: nil, startedAt: nil, checkedAt: Date(), message: nil)
    }

    private static func parseDate(_ text: String) -> Date? {
        let plain = ISO8601DateFormatter()
        if let date = plain.date(from: text) { return date }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return fractional.date(from: text)
    }

    func resolve(channelID: Int, creator: LiveCreator) async throws -> URL {
        let startedGeneration = generation
        guard enabled, let base = configuration.resolverURL, status(channelID: channelID, creator: creator).state == "live",
              let watchURL = values[channelID]?.status.watchURL else { throw LiveError.notConfigured }
        var parts = URLComponents(url: base.appendingPathComponent("resolve"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "url", value: watchURL), URLQueryItem(name: "quality", value: creator.quality.rawValue)]
        struct Result: Decodable { var url: String }
        let result = try JSONDecoder().decode(Result.self, from: try await http.send(URLRequest(url: parts.url!)))
        guard enabled, generation == startedGeneration else { throw LiveError.notConfigured }
        guard let url = URL(string: result.url), url.scheme == "https", url.host != nil else { throw LiveError.invalidResponse }
        return url
    }
}
