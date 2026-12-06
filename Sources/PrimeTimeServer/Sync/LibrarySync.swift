import Foundation
import Hummingbird

struct SyncSummary: Codable, Sendable, Equatable {
    var movies = 0
    var series = 0
    var episodes = 0
    var videos = 0
    var videoGroups = 0
    var collections = 0
    var relinked = 0
    var missing = 0
    var flagged = 0
    var slow = 0
    var probed = 0
    var probeFailures = 0
}

struct SyncStatus: ResponseCodable, Sendable, Equatable {
    var state = "idle" // idle, running, failed
    var waitingForScan = false
    var trigger: String?
    var step: String?
    var stepIndex = 0
    var stepCount = LibrarySync.steps.count
    var detail: String?
    var startedAt: Date?
    var finishedAt: Date?
    var lastSuccessAt: Date?
    var error: String?
    var summary: SyncSummary?
}

/// Mirrors the provider's library into the SQLite cache. Runs are serialized: a full sync, a webhook
/// batch or a recheck never overlap.
actor LibrarySync {
    static let steps = ["Connecting", "Reading libraries", "Reading collections", "Saving", "Checking files"]
    static let probeConcurrency = 4

    let log: OperationLog?
    let db: Database
    let provider: (any LibraryProvider)?
    private let tunerMedia: Bool
    private static let formatKey = "tunerMediaEligibility"
    private(set) var status = SyncStatus()
    private var queue: Task<Void, Never>?
    private var fullSyncQueued = false
    private var scanRetry: Task<Void, Never>?
    private var recheckAfterScan = false
    private var shuttingDown = false
    private var pendingUserData: Set<String> = []
    private var userDebounce: Task<Void, Never>?
    private var pendingChanged: Set<String> = []
    private var pendingRemoved: Set<String> = []
    private var debounce: Task<Void, Never>?
    private var runCounter = 0
    private let scanRetryDelay: Duration
    private let afterUserData: (@Sendable () async -> Void)?
    private let afterSync: (@Sendable () async -> Void)?

    init(db: Database, provider: (any LibraryProvider)?, log: OperationLog? = nil,
         scanRetryDelay: Duration = .seconds(60), tunerMedia: Bool = false, afterUserData: (@Sendable () async -> Void)? = nil,
         afterSync: (@Sendable () async -> Void)? = nil) {
        self.log = log
        self.db = db
        self.provider = provider
        self.tunerMedia = tunerMedia
        self.scanRetryDelay = scanRetryDelay
        self.afterUserData = afterUserData
        self.afterSync = afterSync
        if let row = try? db.query("SELECT finished_at FROM sync_runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1").first,
           let finished = row.string("finished_at") {
            status.lastSuccessAt = ISO8601DateFormatter().date(from: finished)
        }
        if provider != nil {
            let latest = try? db.query("SELECT status FROM sync_runs WHERE trigger <> 'webhook' ORDER BY id DESC LIMIT 1").first
            status.waitingForScan = latest?.string("status") == "deferred"
        }
    }

    var isRunning: Bool { status.state == "running" }

    func requiresMediaFormatRefresh() -> Bool {
        let stored = try? db.query("SELECT value FROM settings WHERE key = ?", Self.formatKey).first?.string("value")
        return (stored == "true") != tunerMedia
    }

    /// Stops queued and running work (the server is being rebuilt with different credentials) and waits for it.
    func shutdown() async {
        shuttingDown = true
        scanRetry?.cancel(); scanRetry = nil
        userDebounce?.cancel(); userDebounce = nil
        debounce?.cancel(); debounce = nil
        let running = queue
        running?.cancel()
        await running?.value
    }

    /// Starts a full sync in the background. Returns false if one is already running or queued.
    @discardableResult
    func startFull(trigger: String, recheck: Bool = false) -> Bool {
        guard provider != nil, !shuttingDown, !isRunning, !fullSyncQueued else { return false }
        fullSyncQueued = true
        enqueue { await $0.performFull(trigger: trigger, recheck: recheck) }
        return true
    }

    /// Runs a full sync and waits for it (scheduler and tests).
    func runFull(trigger: String, recheck: Bool = false) async {
        guard provider != nil, !shuttingDown else { return }
        fullSyncQueued = true
        enqueue { await $0.performFull(trigger: trigger, recheck: recheck) }
        await queue?.value
    }

    /// Webhook entry point: collects item IDs and syncs them after a quiet period, so a library scan's
    /// burst of events becomes one batch.
    func enqueueChanges(changed: [String], removed: [String], delay: Duration? = nil, userDataOnly: Bool = false) {
        if userDataOnly && removed.isEmpty {
            pendingUserData.formUnion(changed)
            // A fixed window also makes progress during continuous playback events.
            if userDebounce == nil {
                userDebounce = Task { [weak self] in
                    try? await Task.sleep(for: delay ?? .seconds(60))
                    guard !Task.isCancelled else { return }
                    await self?.flushUserData()
                }
            }
            return
        }
        pendingChanged.formUnion(changed)
        pendingRemoved.formUnion(removed)
        pendingChanged.subtract(pendingRemoved)
        debounce?.cancel()
        debounce = Task { [weak self] in
            try? await Task.sleep(for: delay ?? .seconds(5))
            guard !Task.isCancelled else { return }
            await self?.flushChanges()
        }
    }

    func flushChanges() async {
        let changed = Array(pendingChanged), removed = Array(pendingRemoved)
        pendingChanged = []
        pendingRemoved = []
        pendingUserData.subtract(changed)
        pendingUserData.subtract(removed)
        if provider != nil, !(changed.isEmpty && removed.isEmpty) {
            enqueue { await $0.performIncremental(changed: changed, removed: removed) }
        }
        // Wait even with nothing pending: the debounce may have started this batch already.
        await flushUserData()
        await queue?.value
    }

    private func flushUserData() async {
        userDebounce?.cancel()
        userDebounce = nil
        let ids = Array(pendingUserData.subtracting(pendingChanged).subtracting(pendingRemoved))
        pendingUserData = []
        if provider != nil, !ids.isEmpty {
            enqueue { await $0.performUserData(ids) }
        }
        await queue?.value
    }

    private func performUserData(_ ids: [String]) async {
        guard let provider else { return }
        if (try? PersonalDataCache(db: db).state()) != .ready { return }
        let (stamp, runID) = begin(trigger: "webhook")
        do {
            let items = try await provider.userData(ids: ids)
            let writer = LibraryWriter(db: db, stamp: stamp, tunerMedia: tunerMedia)
            try db.transaction { try writer.writeUserData(items) }
            finish(runID: runID, summary: try writer.counts(writer.summary), error: nil)
            await afterUserData?()
        } catch { finish(runID: runID, summary: nil, error: error) }
    }

    private func enqueue(_ work: @escaping @Sendable (LibrarySync) async -> Void) {
        let previous = queue
        queue = Task {
            await previous?.value
            await work(self)
        }
    }

    // MARK: Runs

    private func begin(trigger: String) -> (stamp: String, runID: Int64) {
        log?.record(trigger == "webhook" ? .webhook : .sync, outcome: .started)
        runCounter += 1
        let started = Date()
        status = SyncStatus(state: "running", waitingForScan: status.waitingForScan,
                            trigger: trigger, step: Self.steps[0], stepIndex: 0,
                            startedAt: started, lastSuccessAt: status.lastSuccessAt)
        let iso = ISO8601DateFormatter().string(from: started)
        let runID = try? db.insert("INSERT INTO sync_runs (trigger, started_at, status) VALUES (?, ?, 'running')", trigger, iso)
        return (iso + "#\(runCounter)", runID ?? 0)
    }

    private func step(_ index: Int, _ detail: String? = nil) {
        status.stepIndex = index
        status.step = Self.steps[index]
        status.detail = detail
    }

    private func finish(runID: Int64, summary: SyncSummary?, error: Error?, deferred: Bool = false) {
        log?.record(status.trigger == "webhook" ? .webhook : .sync,
                    outcome: deferred ? .deferred : error == nil ? .succeeded : .failed)
        let finished = Date()
        status.finishedAt = finished
        status.summary = summary
        status.detail = nil
        if let error {
            status.state = "failed"
            status.error = SyncStepError.describe(error)
        } else {
            status.state = "idle"
            status.step = nil
            if !deferred { status.lastSuccessAt = finished }
        }
        let summaryJSON = summary.flatMap { try? String(decoding: JSONEncoder().encode($0), as: UTF8.self) }
        _ = try? db.run("UPDATE sync_runs SET finished_at = ?, status = ?, error = ?, summary = ? WHERE id = ?",
                    ISO8601DateFormatter().string(from: finished), deferred ? "deferred" : error == nil ? "ok" : "failed",
                    status.error, summaryJSON, runID)
    }

    private func performFull(trigger: String, recheck: Bool) async {
        fullSyncQueued = false
        guard let provider, !shuttingDown else { return }
        scanRetry?.cancel()
        scanRetry = nil
        let recheck = recheck || recheckAfterScan
        recheckAfterScan = false
        status.waitingForScan = false
        let (stamp, runID) = begin(trigger: trigger)
        do {
            let initialScan = await provider.libraryScan()
            try Task.checkCancellation()
            if initialScan?.active == true {
                deferFull(runID: runID, trigger: trigger, recheck: recheck)
                return
            }
            let libraries = try await provider.libraries().filter(LibraryWriter.isSupported)
            step(1)
            var fetched: [(ProviderLibrary, [ProviderItem])] = []
            for library in libraries {
                status.detail = library.name
                do {
                    fetched.append((library, try await provider.items(in: library)))
                } catch {
                    throw SyncStepError(context: "Reading \u{201C}\(library.name)\u{201D}", underlying: error)
                }
            }
            step(2)
            let collections = try await provider.collections()
            let finalScan = await provider.libraryScan()
            try Task.checkCancellation()
            if let finalScan, finalScan.active || (initialScan != nil && finalScan.lastFinishedAt != initialScan?.lastFinishedAt) {
                deferFull(runID: runID, trigger: trigger, recheck: recheck)
                return
            }
            step(3)
            let writer = LibraryWriter(db: db, stamp: stamp, tunerMedia: tunerMedia)
            var summary = try db.transaction {
                if recheck { try db.run("UPDATE items SET faststart = NULL, faststart_size = NULL WHERE faststart = 0") }
                try writer.writeFull(fetched, collections: collections)
                try PersonalDataCache(db: db).completeFullSync()
                try db.run("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", Self.formatKey, tunerMedia ? "true" : "false")
                return writer.summary
            }
            try await refreshVideoFolders(provider: provider, libraries: libraries)
            step(4)
            try await probe(provider: provider, writer: writer, summary: &summary)
            summary = try writer.counts(summary)
            finish(runID: runID, summary: summary, error: nil)
            await afterSync?()
        } catch {
            finish(runID: runID, summary: nil, error: error)
        }
    }

    private func deferFull(runID: Int64, trigger: String, recheck: Bool) {
        status.waitingForScan = true
        finish(runID: runID, summary: nil, error: nil, deferred: true)
        guard !shuttingDown else { return }
        recheckAfterScan = recheck
        scanRetry = Task { [weak self, scanRetryDelay] in
            do { try await Task.sleep(for: scanRetryDelay) } catch { return }
            await self?.retryAfterScan(trigger: trigger)
        }
    }

    private func retryAfterScan(trigger: String) {
        guard !Task.isCancelled, !shuttingDown, !fullSyncQueued else { return }
        fullSyncQueued = true
        enqueue { await $0.performFull(trigger: trigger, recheck: false) }
    }

    private func performIncremental(changed: [String], removed: [String]) async {
        guard let provider else { return }
        let (stamp, runID) = begin(trigger: "webhook")
        do {
            step(1, "\(changed.count) changed, \(removed.count) removed")
            let items = changed.isEmpty ? [] : try await provider.items(ids: changed)
            step(2)
            let collections = try await provider.collections()
            step(3)
            let writer = LibraryWriter(db: db, stamp: stamp, tunerMedia: tunerMedia)
            let complete = try db.transaction {
                try writer.writeIncremental(items, removed: removed, collections: collections)
            }
            guard complete else {
                // An episode arrived before its series was cached: fall back to a full sync.
                finish(runID: runID, summary: writer.summary, error: nil)
                await performFull(trigger: "webhook", recheck: false)
                return
            }
            let cachedLibraries = try writer.cachedLibraries()
            let touchedLibraryIDs = Set(items.compactMap { $0.path }.compactMap {
                LibraryWriter.library(containing: $0, in: cachedLibraries)?.0.id
            })
            let libraries = cachedLibraries.map(\.0).filter { touchedLibraryIDs.contains($0.id) }
            try await refreshVideoFolders(provider: provider, libraries: libraries)
            step(4)
            var summary = writer.summary
            try await probe(provider: provider, writer: writer, summary: &summary)
            summary = try writer.counts(summary)
            finish(runID: runID, summary: summary, error: nil)
            if try PersonalDataCache(db: db).state() != .pending { await afterSync?() }
        } catch {
            finish(runID: runID, summary: nil, error: error)
        }
    }

    private func refreshVideoFolders(provider: any LibraryProvider, libraries: [ProviderLibrary]) async throws {
        for library in libraries where library.isVideoLibrary {
            let folders = try await provider.videoFolders(in: library)
            try db.transaction {
                for folder in folders {
                    let path = folder.path.hasSuffix("/") ? String(folder.path.dropLast()) : folder.path
                    try db.run("UPDATE video_groups SET provider_id = ?, favorite = ? WHERE path = ? AND missing = 0",
                               folder.id, folder.favorite, path)
                }
            }
        }
    }

    private func probe(provider: any LibraryProvider, writer: LibraryWriter, summary: inout SyncSummary) async throws {
        let candidates = try writer.probeCandidates()
        var done = 0
        var results: [(Int64, FaststartProbe.Result?)] = []
        // Probe in small batches to keep the NAS and Jellyfin responsive.
        for start in stride(from: 0, to: candidates.count, by: Self.probeConcurrency) {
            let batch = candidates[start..<min(start + Self.probeConcurrency, candidates.count)]
            results = await withTaskGroup(of: (Int64, FaststartProbe.Result?).self) { group in
                for candidate in batch {
                    group.addTask {
                        (candidate.id, try? await FaststartProbe.probe(itemID: candidate.providerID, provider: provider))
                    }
                }
                var batchResults: [(Int64, FaststartProbe.Result?)] = []
                for await result in group { batchResults.append(result) }
                return batchResults
            }
            for (id, result) in results {
                done += 1
                if let result, result.faststart != nil {
                    try writer.recordProbe(itemID: id, result: result)
                    summary.probed += 1
                } else {
                    summary.probeFailures += 1
                }
            }
            status.detail = "\(done) of \(candidates.count)"
        }
    }
}

/// Names the step a sync failed in and why, without the raw error text: provider and transport errors can
/// carry URLs, tokens or paths.
struct SyncStepError: Error {
    var context: String
    var underlying: Error

    static func describe(_ error: Error) -> String {
        if let step = error as? SyncStepError { return "\(step.context) failed: \(reason(step.underlying))" }
        if let jellyfin = error as? JellyfinError { return jellyfin.description }
        return "Sync failed: \(reason(error))"
    }

    private static func reason(_ error: Error) -> String {
        if let jellyfin = error as? JellyfinError { return jellyfin.description }
        if let url = error as? URLError {
            switch url.code {
            case .timedOut: return "Jellyfin took too long to respond."
            case .cannotConnectToHost, .cannotFindHost, .networkConnectionLost, .notConnectedToInternet:
                return "PrimeTime lost its connection to Jellyfin."
            default: return "network error \(url.code.rawValue)."
            }
        }
        if let decoding = error as? DecodingError {
            // Coding keys and indexes only, never values.
            let path: [CodingKey]
            switch decoding {
            case .typeMismatch(_, let context), .valueNotFound(_, let context), .dataCorrupted(let context): path = context.codingPath
            case .keyNotFound(let key, let context): path = context.codingPath + [key]
            @unknown default: path = []
            }
            let keys = path.map { $0.intValue.map { "[\($0)]" } ?? "." + $0.stringValue }.joined()
                .filter { $0.isLetter || $0.isNumber || "[]._".contains($0) }
            return "Jellyfin sent an item PrimeTime couldn't read" + (keys.isEmpty ? "." : " (at \(keys.prefix(120))).")
        }
        if error is CancellationError { return "it was cancelled." }
        return "\(type(of: error))."
    }
}
