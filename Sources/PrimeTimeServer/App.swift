import CSQLite
import Foundation
import Hummingbird
import PrimeTimeCore

struct HealthResponse: ResponseCodable {
    let status: String
    let milestone: String
    let sqliteVersion: String
    let schemaVersion: Int
    let jellyfinConfigured: Bool
}

struct PingResponse: ResponseCodable {
    let libraries: [MediaLibrary]
}

/// Everything the routes need, built once at startup.
struct AppServices: Sendable {
    var provider: (any LibraryProvider)?
    var db: Database
    var sync: LibrarySync
    var webhookSecret: String?
    var publicDirectory: String?

    init(provider: (any LibraryProvider)?, db: Database, webhookSecret: String? = nil, publicDirectory: String? = nil) {
        self.provider = provider
        self.db = db
        self.sync = LibrarySync(db: db, provider: provider)
        self.webhookSecret = webhookSecret
        self.publicDirectory = publicDirectory
    }
}

func makeRouter(services: AppServices) -> Router<BasicRequestContext> {
    let router = Router()
    if let publicDirectory = services.publicDirectory {
        router.add(middleware: FileMiddleware(publicDirectory, searchForIndexHtml: true))
    }
    let provider = services.provider
    router.get("health") { _, _ in
        HealthResponse(status: "ok", milestone: "M1", sqliteVersion: String(cString: sqlite3_libversion()),
                       schemaVersion: services.db.schemaVersion, jellyfinConfigured: provider != nil)
    }
    router.get("jellyfin/ping") { _, _ -> PingResponse in
        let provider = try requireProvider(provider)
        return PingResponse(libraries: try await upstream { try await provider.libraries() }.map(\.mediaLibrary))
    }
    addLibraryRoutes(router.group("api"), services: services)
    return router
}

func requireProvider(_ provider: (any LibraryProvider)?) throws -> any LibraryProvider {
    guard let provider else {
        throw HTTPError(.serviceUnavailable, message: "Jellyfin is not configured. Set JELLYFIN_URL and JELLYFIN_API_KEY.")
    }
    return provider
}

/// Runs `body` against the provider, hiding upstream details: errors may contain credentials, URLs or media paths.
func upstream<T>(_ body: () async throws -> T) async throws -> T {
    do {
        return try await body()
    } catch let error as JellyfinError {
        if case .userRequired = error { throw HTTPError(.badGateway, message: error.description) }
        throw HTTPError(.badGateway, message: "Jellyfin connection failed. Check its address, API key and availability.")
    } catch let error as HTTPError {
        throw error
    } catch {
        throw HTTPError(.badGateway, message: "Jellyfin connection failed. Check its address, API key and availability.")
    }
}

/// Seconds until the next local 3:00 AM.
func secondsUntilNextNightlyRun(from now: Date = Date(), calendar: Calendar = .current) -> TimeInterval {
    let next = calendar.nextDate(after: now, matching: DateComponents(hour: 3, minute: 0, second: 0),
                                 matchingPolicy: .nextTime) ?? now.addingTimeInterval(86_400)
    return max(1, next.timeIntervalSince(now))
}

@main
enum PrimeTimeServer {
    static func main() async throws {
        let configuration = try ServerConfiguration()
        try FileManager.default.createDirectory(atPath: configuration.configDirectory, withIntermediateDirectories: true)
        let db = try Database(path: configuration.databasePath)
        try db.migrate()
        let provider = configuration.jellyfin.map { JellyfinClient(configuration: $0) }
        var isDirectory: ObjCBool = false
        let hasPublic = FileManager.default.fileExists(atPath: configuration.publicDirectory, isDirectory: &isDirectory)
            && isDirectory.boolValue
        let services = AppServices(provider: provider, db: db, webhookSecret: configuration.webhookSecret,
                                   publicDirectory: hasPublic ? configuration.publicDirectory : nil)

        // Full sync daily at 3:00 AM local time (TZ), and at startup if the last one is over a day old.
        Task {
            let lastSuccess = await services.sync.status.lastSuccessAt
            if lastSuccess.map({ Date().timeIntervalSince($0) > 86_400 }) ?? true {
                await services.sync.startFull(trigger: "startup")
            }
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(secondsUntilNextNightlyRun()))
                await services.sync.runFull(trigger: "schedule")
            }
        }

        let app = Application(
            router: makeRouter(services: services),
            configuration: .init(address: .hostname(configuration.host, port: configuration.port))
        )
        try await app.runService()
    }
}
