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
    var publisher: CollectionPublisher
    var batchEditor: BatchEditor
    var log: OperationLog?
    var provider: (any LibraryProvider)?
    var db: Database
    var sync: LibrarySync
    var playout: PlayoutService
    var live: LiveMonitor?
    var liveTVAdapter: LiveTVAdapter?
    /// The standard install uses the socket. Older standalone tuner installs can still run during upgrade.
    var usesPrivateTuner = false
    var webhookSecret: String?
    /// fanart.tv logo suggestions; nil without FANART_API_KEY.
    var fanart: FanartClient?
    var publicDirectory: String?
    /// Credentials entered in the web admin (`credentials.json`); nil where saving isn't supported.
    var credentials: CredentialStore?
    var jellyfinSource: JellyfinSource = .none
    /// Transport for the connect-Jellyfin flow; nil uses the network. Tests inject a stub.
    var setupTransport: JellyfinClient.Transport?
    /// Rebuilds the server from its current configuration (see `ReloadSignal`).
    var reload: @Sendable () -> Void = {}
    var reloadDelay: Duration = .milliseconds(500)
    /// Where uploaded logos live; `logos/` under the config directory.
    var configDirectory: String
    var databasePath: String

    init(provider: (any LibraryProvider)?, db: Database, webhookSecret: String? = nil, publicDirectory: String? = nil,
         configDirectory: String = NSTemporaryDirectory(), databasePath: String = ":memory:",
         playout: PlayoutService? = nil, live: LiveMonitor? = nil, log: OperationLog? = nil, usesPrivateTuner: Bool = false) {
        let publisher = CollectionPublisher(db: db, provider: provider)
        self.publisher = publisher
        self.batchEditor = BatchEditor(db: db)
        self.log = log
        self.provider = provider
        self.db = db
        let playout = playout ?? PlayoutService(db: db)
        self.playout = playout
        self.live = live
        self.usesPrivateTuner = usesPrivateTuner
        // A sync can add, remove or fix items; rebuild only the channels whose program list changed.
        self.sync = LibrarySync(db: db, provider: provider, log: log, tunerMedia: usesPrivateTuner,
                                afterUserData: { try? await playout.refreshAll() },
                                afterSync: { try? await playout.refreshAll(); await publisher.refreshAll() })
        self.webhookSecret = webhookSecret
        self.publicDirectory = publicDirectory
        self.configDirectory = configDirectory
        self.databasePath = databasePath
    }

    func logoPath(_ file: String) -> String {
        ((configDirectory as NSString).appendingPathComponent("logos") as NSString).appendingPathComponent(file)
    }

    /// Uploaded collection images, under `images/` in the config directory.
    func imagePath(_ file: String) -> String {
        ((configDirectory as NSString).appendingPathComponent("images") as NSString).appendingPathComponent(file)
    }
}

func makeRouter(services: AppServices) -> Router<BasicRequestContext> {
    let router = Router()
    if let publicDirectory = services.publicDirectory {
        router.add(middleware: FileMiddleware(publicDirectory, cacheControl: .init([(.text, [.noCache])]), searchForIndexHtml: true))
    }
    let provider = services.provider
    router.get("health") { _, _ in
        HealthResponse(status: "ok", milestone: "Phase 1", sqliteVersion: String(cString: sqlite3_libversion()),
                       schemaVersion: services.db.schemaVersion, jellyfinConfigured: provider != nil)
    }
    router.get("jellyfin/ping") { _, _ -> PingResponse in
        let provider = try requireProvider(provider)
        return PingResponse(libraries: try await upstream { try await provider.libraries() }.map(\.mediaLibrary))
    }
    addBackupRoutes(router.group("api"), services: services)
    addSetupRoutes(router.group("api"), services: services)
    addLiveTVViewingRoute(router.group("api"), services: services)
    addSystemRoutes(router.group("api"), services: services)
    addLibraryRoutes(router.group("api"), services: services)
    addChannelRoutes(router.group("api"), services: services)
    addRuleRoutes(router.group("api"), services: services)
    addBatchRoutes(router.group("api"), services: services)
    addLogoSuggestionRoutes(router.group("api"), services: services)
    addCollectionRoutes(router.group("api"), services: services)
    addPublicationRoutes(router.group("api"), services: services)
    if !services.usesPrivateTuner {
        addPlaybackRoutes(router.group("api"), services: services)
        addOnDemandRoutes(router.group("api"), services: services)
    }
    return router
}

func requireProvider(_ provider: (any LibraryProvider)?) throws -> any LibraryProvider {
    guard let provider else {
        throw HTTPError(.serviceUnavailable, message: "Jellyfin is not connected. Open Channels or Library to connect Jellyfin (or set JELLYFIN_URL and JELLYFIN_API_KEY on the container).")
    }
    return provider
}

/// Runs `body` against the provider, hiding upstream details: errors may contain credentials, URLs or media paths.
func upstream<T>(_ body: () async throws -> T) async throws -> T {
    do {
        return try await body()
    } catch let error as JellyfinError {
        switch error {
        case .userRequired, .playbackUserRequired:
            throw HTTPError(.badGateway, message: error.description)
        default: break
        }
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
        var configuration = try ServerConfiguration(loadSavedCredentials: true)
        try FileManager.default.createDirectory(atPath: configuration.configDirectory, withIntermediateDirectories: true)
        let configLock = try ConfigLock(directory: configuration.configDirectory)
        defer { withExtendedLifetime(configLock) {} }
        try Backups.recoverInterruptedRestore(directory: configuration.configDirectory)
        if CommandLine.arguments.count > 1 {
            guard CommandLine.arguments.count == 3, CommandLine.arguments[1] == "restore" else {
                throw ConfigurationError("Usage: PrimeTimeServer restore BACKUP.json (server must be stopped)")
            }
            let file = URL(fileURLWithPath: CommandLine.arguments[2])
            guard (try file.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? Int.max) <= Backups.maxBytes * 2 else {
                throw ConfigurationError("Backup archive is too large.")
            }
            let previous = try Backups.restore(Data(contentsOf: file), directory: configuration.configDirectory)
            print("Restore complete. Previous state retained at \(previous)")
            return
        }
        // The lock, database and log live for the whole process. Everything else is rebuilt in each
        // "generation" when Jellyfin credentials change, without exiting (a container may have no restart policy).
        let db = try Database(path: configuration.databasePath)
        try db.migrate()
        let log = OperationLog(directory: configuration.configDirectory)
        log.record(.startup, outcome: .started)
        var isReload = false
        while try await runGeneration(configuration, db: db, log: log, isReload: isReload) {
            isReload = true
            configuration = try ServerConfiguration(loadSavedCredentials: true)
        }
    }

    /// Runs one generation of the server. Returns true when asked to reload (the port is released and
    /// the background work has stopped), false when the process is shutting down.
    static func runGeneration(_ configuration: ServerConfiguration, db: Database, log: OperationLog, isReload: Bool) async throws -> Bool {
        let provider = configuration.jellyfin.map { JellyfinClient(configuration: $0, source: configuration.jellyfinSource) }
        let personalData = PersonalDataCache(db: db)
        try personalData.prepare(for: configuration.jellyfin)
        let waitingForPersonalData = try personalData.state() == .pending
        let live = LiveMonitor(configuration: try LiveConfiguration(), db: db, log: log)
        var isDirectory: ObjCBool = false
        let hasPublic = FileManager.default.fileExists(atPath: configuration.publicDirectory, isDirectory: &isDirectory)
            && isDirectory.boolValue
        let reloadSignal = ReloadSignal()
        var assembled = AppServices(provider: provider, db: db, webhookSecret: configuration.webhookSecret,
                                   publicDirectory: hasPublic ? configuration.publicDirectory : nil,
                                   configDirectory: configuration.configDirectory, databasePath: configuration.databasePath, live: live, log: log,
                                   usesPrivateTuner: configuration.tunerSocket != nil)
        assembled.fanart = configuration.fanartKey.map { FanartClient(apiKey: $0) }
        assembled.liveTVAdapter = configuration.liveTVAdapterURL.map { LiveTVAdapter(baseURL: $0) }
        assembled.credentials = CredentialStore(directory: configuration.configDirectory)
        assembled.jellyfinSource = configuration.jellyfinSource
        assembled.reload = { reloadSignal.fire() }
        let services = assembled

        // Catch the playout up at startup, then sync daily at 3:00 AM local time (TZ) and extend every
        // channel's 7-day playout. A startup sync also runs if the last one is over a day old, and after
        // a reload (new credentials mean a different server or viewer).
        let background = [
            Task {
                if !waitingForPersonalData { try? await services.playout.refreshAll() }
                let syncAtStartup = await services.sync.status
                let refreshMediaFormats = await services.sync.requiresMediaFormatRefresh()
                if isReload || waitingForPersonalData || syncAtStartup.waitingForScan || refreshMediaFormats
                    || (syncAtStartup.lastSuccessAt.map({ Date().timeIntervalSince($0) > 86_400 }) ?? true) {
                    await services.sync.startFull(trigger: isReload ? "reconnect" : "startup")
                }
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(secondsUntilNextNightlyRun()))
                    guard !Task.isCancelled else { break }
                    await services.sync.runFull(trigger: "schedule")
                    log.record(.nightly, outcome: .started)
                    do {
                        // Successful full sync already refreshed playout through afterSync. Keep
                        // extending the last usable cache when the provider is absent/unavailable.
                        let sync = await services.sync.status
                        if provider == nil || (sync.state == "failed" || sync.waitingForScan)
                            && (try? personalData.state()) != .pending {
                            try await services.playout.refreshAll()
                        }
                        try db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('lastNightly', ?)", isoNow())
                        log.record(.nightly, outcome: .succeeded)
                    } catch { log.record(.nightly, outcome: .failed) }
                }
            },
            Task {
                while !Task.isCancelled {
                    if !services.usesPrivateTuner { await provider?.validatePlaybackCredential() }
                    let status = await services.sync.status
                    if status.state == "failed", let finished = status.finishedAt, Date().timeIntervalSince(finished) >= 60 {
                        await services.sync.startFull(trigger: "recovery")
                    }
                    try? await Task.sleep(for: .seconds(60))
                }
            },
            // The monitor owns transient status only; scheduled airings remain the offline fallback.
            Task {
                while !Task.isCancelled {
                    if let channels = try? ChannelStore(db: db).liveChannels() { await live.poll(channels) }
                    try? await Task.sleep(for: .seconds(10))
                }
            },
        ]
        func stopBackground() async {
            for task in background { task.cancel() }
            await services.sync.shutdown()
            for task in background { _ = await task.value }
        }

        var app = Application(
            router: makeRouter(services: services),
            configuration: .init(address: .hostname(configuration.host, port: configuration.port))
        )
        if let socket = configuration.tunerSocket {
            app.addServices(Application(router: makeTunerRouter(services: services, open: TunerMediaTransport.open),
                                        configuration: .init(address: .unixDomainSocket(path: socket)),
                                        onServerRunning: { _ in
                                            try? FileManager.default.setAttributes([.posixPermissions: 0o660], ofItemAtPath: socket)
                                        }))
        }
        let publicApp = app
        let reloading: Bool
        do {
            reloading = try await withThrowingTaskGroup(of: Bool.self) { group in
                group.addTask {
                    // Cancelling this task is a graceful shutdown of the server: it stops listening and returns.
                    do { try await publicApp.runService() } catch where Task.isCancelled {}
                    return false
                }
                group.addTask { await reloadSignal.wait(); return !Task.isCancelled }
                let first = try await group.next() ?? false
                group.cancelAll()
                while try await group.next() != nil {}
                return first
            }
        } catch {
            await stopBackground()
            throw error
        }
        await stopBackground()
        return reloading
    }
}
