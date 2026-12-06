import Foundation
import Hummingbird

/// Only fixed event names, outcomes and numeric identifiers enter the persistent log.
final class OperationLog: @unchecked Sendable {
    private let lock = NSLock()
    private let directory: URL
    private let maxBytes: Int
    private let generations: Int
    private(set) var failed = false
    init(directory: String, maxBytes: Int = 1_048_576, generations: Int = 5) {
        self.directory = URL(fileURLWithPath: directory).appendingPathComponent("logs")
        self.maxBytes = maxBytes; self.generations = generations
    }
    struct Entry: Codable, Sendable { var time: String; var event: String; var outcome: String; var id: Int? }
    func record(_ event: Event, outcome: Outcome, id: Int? = nil) {
        lock.lock(); defer { lock.unlock() }
        do {
            let fm = FileManager.default
            try fm.createDirectory(at: directory, withIntermediateDirectories: true)
            let file = directory.appendingPathComponent("operations.jsonl")
            let size = (try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            if size >= maxBytes {
                let oldest = directory.appendingPathComponent("operations.\(generations).jsonl")
                if fm.fileExists(atPath: oldest.path) { try fm.removeItem(at: oldest) }
                for n in stride(from: generations - 1, through: 0, by: -1) {
                    let source = n == 0 ? file : directory.appendingPathComponent("operations.\(n).jsonl")
                    if fm.fileExists(atPath: source.path) {
                        try fm.moveItem(at: source, to: directory.appendingPathComponent("operations.\(n + 1).jsonl"))
                    }
                }
            }
            if !fm.fileExists(atPath: file.path) { fm.createFile(atPath: file.path, contents: nil) }
            let handle = try FileHandle(forWritingTo: file); defer { try? handle.close() }
            try handle.seekToEnd()
            try handle.write(contentsOf: JSONEncoder().encode(Entry(time: isoNow(), event: event.rawValue, outcome: outcome.rawValue, id: id)) + Data([10]))
            failed = false
        } catch { failed = true }
    }
    var isWritable: Bool { lock.lock(); defer { lock.unlock() }; return !failed }

    /// The active file first, then each rotated generation: newest file to oldest.
    private var files: [URL] {
        [directory.appendingPathComponent("operations.jsonl")] + (1...max(generations, 1)).map { directory.appendingPathComponent("operations.\($0).jsonl") }
    }

    /// The most recent entries, newest first. Unreadable lines are skipped.
    func recent(limit: Int) -> [Entry] {
        lock.lock(); defer { lock.unlock() }
        var entries: [Entry] = []
        let decoder = JSONDecoder()
        for file in files where entries.count < limit {
            guard let data = try? Data(contentsOf: file) else { continue }
            for line in data.split(separator: 10).reversed() {
                guard let entry = try? decoder.decode(Entry.self, from: Data(line)) else { continue }
                entries.append(entry)
                if entries.count == limit { break }
            }
        }
        return entries
    }

    /// Every retained generation joined oldest to newest, as JSON Lines.
    func export() -> Data {
        lock.lock(); defer { lock.unlock() }
        var data = Data()
        for file in files.reversed() {
            guard var part = try? Data(contentsOf: file), !part.isEmpty else { continue }
            if part.last != 10 { part.append(10) }
            data.append(part)
        }
        return data
    }
    enum Event: String { case sync, webhook, nightly, live, playback, startup, batch }
    enum Outcome: String { case started, succeeded, failed, deferred, live, offline, unavailable }
}

struct SetupStatus: ResponseCodable { var tvConnected: Bool }

struct OperationLogPage: ResponseCodable {
    struct Line: Codable { var time: String; var event: String; var outcome: String; var id: Int?; var subject: String? }
    var available: Bool
    var entries: [Line]
}

struct SystemStatus: ResponseCodable {
    struct Run: Codable { var startedAt: String?; var finishedAt: String?; var status: String? }
    struct Horizon: Codable { var id: Int; var name: String; var seconds: Int; var warning: Bool }
    var fullSync: Run?
    var webhookSync: Run?
    var nightly: String?
    var channels: [Horizon]
    var live: LiveDiagnostics?
    var jellyfinVersion: String?
    var playbackCredential: String
    var logging: String
}

func addSystemRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    if !services.usesPrivateTuner {
        api.get("setup") { _, _ -> SetupStatus in
            SetupStatus(tvConnected: try services.db.query("SELECT value FROM settings WHERE key = 'tvConnected'").first?.string("value") == "true")
        }
        api.post("setup/tv-connected") { _, _ -> SetupStatus in
            try services.db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('tvConnected', 'true')")
            return SetupStatus(tvConnected: true)
        }
    }

    api.get("system/status") { _, _ -> SystemStatus in
        let db = services.db
        func run(_ condition: String) throws -> SystemStatus.Run? {
            try db.query("SELECT started_at, finished_at, status FROM sync_runs WHERE \(condition) ORDER BY id DESC LIMIT 1").first.map {
                .init(startedAt: $0.string("started_at"), finishedAt: $0.string("finished_at"), status: $0.string("status"))
            }
        }
        let now = Int(Date().timeIntervalSince1970)
        let horizons = try db.query("SELECT c.id, c.name, MAX(a.end) AS end FROM channels c LEFT JOIN airings a ON a.channel_id = c.id GROUP BY c.id ORDER BY c.number").map {
            let seconds = max(0, ($0.int("end") ?? now) - now)
            return SystemStatus.Horizon(id: $0.int("id")!, name: $0.string("name")!, seconds: seconds, warning: seconds < 2 * 86400)
        }
        let jellyfin = services.provider as? JellyfinClient
        return SystemStatus(fullSync: try run("trigger != 'webhook'"), webhookSync: try run("trigger = 'webhook'"),
            nightly: try db.query("SELECT value FROM settings WHERE key = 'lastNightly'").first?.string("value"),
            channels: horizons, live: await services.live?.diagnostics(), jellyfinVersion: try? await jellyfin?.serverVersion(),
            playbackCredential: services.usesPrivateTuner && jellyfin != nil ? "not required"
                : jellyfin?.playbackCredentialState() ?? "not configured",
            logging: services.log?.isWritable == true ? "ok" : "unavailable")
    }
    // Entries hold only fixed event/outcome names and numeric IDs; names are looked up here for display.
    api.get("system/logs") { request, _ -> OperationLogPage in
        guard let log = services.log else { return OperationLogPage(available: false, entries: []) }
        let limit = min(max(request.uri.queryParameters.get("limit", as: Int.self) ?? 200, 1), 1000)
        let entries = log.recent(limit: limit)
        func names(_ table: String, _ column: String, _ ids: [Int]) throws -> [Int: String] {
            guard !ids.isEmpty else { return [:] }
            let placeholders = Array(repeating: "?", count: ids.count).joined(separator: ",")
            let rows = try services.db.query("SELECT id, \(column) AS name FROM \(table) WHERE id IN (\(placeholders))", ids.map { $0 as any SQLBindable })
            return Dictionary(rows.compactMap { row in row.int("id").flatMap { id in row.string("name").map { (id, $0) } } }, uniquingKeysWith: { a, _ in a })
        }
        let channels = try names("channels", "name", Array(Set(entries.filter { $0.event == "live" }.compactMap(\.id))))
        let items = try names("items", "title", Array(Set(entries.filter { $0.event == "playback" }.compactMap(\.id))))
        return OperationLogPage(available: true, entries: entries.map { entry in
            let subject = entry.id.flatMap { entry.event == "live" ? channels[$0] : entry.event == "playback" ? items[$0] : nil }
            return .init(time: entry.time, event: entry.event, outcome: entry.outcome, id: entry.id, subject: subject)
        })
    }
    api.get("system/logs/download") { _, _ -> Response in
        var headers = HTTPFields()
        headers[.contentType] = "application/x-ndjson"
        headers[.contentDisposition] = "attachment; filename=\"primetime-operations.jsonl\""
        headers[.cacheControl] = "no-store"
        let data = services.log?.export() ?? Data()
        return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(bytes: data)))
    }
}
