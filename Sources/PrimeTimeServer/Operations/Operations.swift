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
    func record(_ event: Event, outcome: Outcome, id: Int? = nil) {
        lock.lock(); defer { lock.unlock() }
        struct Entry: Encodable { var time: String; var event: String; var outcome: String; var id: Int? }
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
    enum Event: String { case sync, webhook, nightly, live, playback, startup, batch }
    enum Outcome: String { case started, succeeded, failed, live, offline, unavailable }
}

struct SetupStatus: ResponseCodable { var tvConnected: Bool }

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
    api.get("setup") { _, _ -> SetupStatus in
        SetupStatus(tvConnected: try services.db.query("SELECT value FROM settings WHERE key = 'tvConnected'").first?.string("value") == "true")
    }
    api.post("setup/tv-connected") { _, _ -> SetupStatus in
        try services.db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('tvConnected', 'true')")
        return SetupStatus(tvConnected: true)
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
            playbackCredential: jellyfin?.playbackCredentialState() ?? "not configured",
            logging: services.log?.isWritable == true ? "ok" : "unavailable")
    }
}
