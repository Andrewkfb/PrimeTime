import Foundation
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

/// An in-memory provider. Files are byte arrays served through `readBytes`, like Jellyfin's static stream.
final class FakeProvider: LibraryProvider, @unchecked Sendable {
    private let lock = NSLock()
    private var _libraries: [ProviderLibrary] = []
    private var _items: [String: [ProviderItem]] = [:]
    private var _collections: [ProviderCollection] = []
    private var _files: [String: [UInt8]] = [:]
    private var pendingScans: [ProviderLibraryScan] = []
    private(set) var rangeReads = 0
    private var _played: [String] = []
    var played: [String] { lock.withLock { _played } }
    private var _favorites: [(String, Bool)] = []
    var favorites: [(String, Bool)] { lock.withLock { _favorites } }
    private var _playback: [(String, OnDemandPlaybackEvent)] = []
    var playback: [(String, OnDemandPlaybackEvent)] { lock.withLock { _playback } }

    func set(libraries: [ProviderLibrary], items: [String: [ProviderItem]], collections: [ProviderCollection] = [],
             files: [String: [UInt8]] = [:]) {
        lock.withLock {
            _libraries = libraries
            _items = items
            _collections = collections
            _files.merge(files) { $1 }
        }
    }

    func remove(_ id: String) {
        lock.withLock { _items = _items.mapValues { $0.filter { $0.id != id } } }
    }

    func setScans(_ scans: [ProviderLibraryScan]) { lock.withLock { pendingScans = scans } }
    func libraryScan() async -> ProviderLibraryScan? {
        lock.withLock { pendingScans.isEmpty ? nil : pendingScans.removeFirst() }
    }

    func libraries() async throws -> [ProviderLibrary] { lock.withLock { _libraries } }
    func items(in library: ProviderLibrary) async throws -> [ProviderItem] { lock.withLock { _items[library.id] ?? [] } }
    func items(ids: [String]) async throws -> [ProviderItem] {
        lock.withLock { _items.values.flatMap { $0 }.filter { ids.contains($0.id) } }
    }
    func collections() async throws -> [ProviderCollection] { lock.withLock { _collections } }
    func videoFolders(in library: ProviderLibrary) async throws -> [ProviderVideoFolder] { [] }
    func streamURL(itemID: String) -> URL? { URL(string: "http://fake/Videos/\(itemID)")! }
    func webURL(itemID: String) -> URL { URL(string: "http://fake/web/#/details?id=\(itemID)")! }
    func markPlayed(itemID: String) async throws { lock.withLock { _played.append(itemID) } }
    func setFavorite(itemID: String, favorite: Bool) async throws { lock.withLock { _favorites.append((itemID, favorite)) } }
    func reportPlayback(itemID: String, event: OnDemandPlaybackEvent) async throws { lock.withLock { _playback.append((itemID, event)) } }
    /// Edits change the in-memory items, as Jellyfin would.
    func editItem(itemID: String, edits: [MetadataEdit]) async throws {
        lock.withLock {
            _items = _items.mapValues { list in
                list.map { item in
                    guard item.id == itemID else { return item }
                    var item = item
                    for edit in edits {
                        switch edit.field {
                        case .genres: item.genres = edit.apply(to: item.genres)
                        case .tags: item.tags = edit.apply(to: item.tags)
                        case .studios: item.studios = edit.apply(to: item.studios)
                        case .officialRating: item.officialRating = edit.op == "clear" ? nil : edit.values.first
                        }
                    }
                    return item
                }
            }
        }
    }
    func image(itemID: String, tag: String?, maxHeight: Int) async throws -> (data: Data, contentType: String)? {
        (Data([0xFF, 0xD8]), "image/jpeg")
    }
    func readBytes(itemID: String, range: ClosedRange<Int64>) async throws -> RangeRead {
        try lock.withLock {
            rangeReads += 1
            guard let file = _files[itemID] else { throw JellyfinError.httpStatus(404) }
            let size = Int64(file.count)
            guard range.lowerBound < size else { return RangeRead(data: Data(), totalSize: size) }
            let upper = min(range.upperBound, size - 1)
            return RangeRead(data: Data(file[Int(range.lowerBound)...Int(upper)]), totalSize: size)
        }
    }
}

/// Builds an MP4-like byte layout from (type, size) boxes; payloads are zeros.
func mp4(_ boxes: [(String, Int)]) -> [UInt8] {
    boxes.flatMap { type, size -> [UInt8] in
        let header = withUnsafeBytes(of: UInt32(size).bigEndian, Array.init) + Array(type.utf8)
        return header + [UInt8](repeating: 0, count: size - 8)
    }
}

let fastFile = mp4([("ftyp", 24), ("moov", 40), ("mdat", 64)])
let slowFile = mp4([("ftyp", 24), ("free", 8), ("mdat", 64), ("moov", 40)])

func video(_ id: String, _ path: String, size: Int64? = nil, streams: [ProviderStream]? = nil) -> ProviderItem {
    ProviderItem(id: id, kind: .video, title: (path as NSString).lastPathComponent, path: path, runtimeTicks: 600_000_000,
                 fileSize: size ?? Int64(fastFile.count), container: "mp4",
                 streams: streams ?? [ProviderStream(type: "Video", codec: "h264", isDefault: true),
                                      ProviderStream(type: "Audio", codec: "aac", isDefault: true)])
}

let moviesLibrary = ProviderLibrary(id: "lib-movies", name: "Movies", kind: "movies", locations: ["/media/Movies"])
let showsLibrary = ProviderLibrary(id: "lib-shows", name: "Shows", kind: "tvshows", locations: ["/media/Shows"])
let videosLibrary = ProviderLibrary(id: "lib-videos", name: "Videos", kind: "homevideos", locations: ["/media/Videos"])
let musicLibrary = ProviderLibrary(id: "lib-music", name: "Music", kind: "music", locations: ["/media/Music"])

@Test func fullSyncDefersWhileJellyfinScansOrWhenAScanFinishesDuringTheRead() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let firstSuccess = try #require(await sync.status.lastSuccessAt)
    let initial = ProviderLibraryScan(active: false, lastFinishedAt: "first")
    let running = ProviderLibraryScan(active: true, lastFinishedAt: "first")
    let finished = ProviderLibraryScan(active: false, lastFinishedAt: "second")
    provider.remove("m2")

    for scans in [[running], [initial, running], [initial, finished]] {
        provider.setScans(scans)
        await sync.runFull(trigger: "schedule")
        #expect(await sync.status.waitingForScan)
        #expect(await sync.status.lastSuccessAt == firstSuccess)
        #expect(try db.query("SELECT missing FROM items WHERE provider_id = 'm2'").first?.bool("missing") == false)
        #expect(try db.query("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").first?.string("status") == "deferred")
    }
    #expect(await LibrarySync(db: db, provider: provider).status.waitingForScan)

    provider.setScans([finished, finished])
    await sync.runFull(trigger: "manual")
    #expect(await !sync.status.waitingForScan)
    #expect(try db.query("SELECT missing FROM items WHERE provider_id = 'm2'").first?.bool("missing") == true)
    await sync.shutdown()
}

@Test func aDeferredFullSyncRetriesAfterTheScan() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let finished = ProviderLibraryScan(active: false, lastFinishedAt: "finished")
    provider.setScans([ProviderLibraryScan(active: true), finished, finished])
    let sync = LibrarySync(db: db, provider: provider, scanRetryDelay: .milliseconds(20))
    await sync.runFull(trigger: "schedule")
    let clock = ContinuousClock()
    let deadline = clock.now.advanced(by: .seconds(5))
    while await sync.status.lastSuccessAt == nil && clock.now < deadline {
        try await Task.sleep(for: .milliseconds(20))
    }
    #expect(await sync.status.lastSuccessAt != nil)
    #expect(await !sync.status.waitingForScan)
    #expect(try db.query("SELECT status FROM sync_runs ORDER BY id").compactMap { $0.string("status") } == ["deferred", "ok"])
    await sync.shutdown()
}

@Test func jellyfinLibraryScanUsesTheGlobalScanTask() async throws {
    let configuration = try JellyfinConfiguration(url: "http://fixture/jellyfin", apiKey: "fixture")
    let client = JellyfinClient(configuration: configuration) { request in
        #expect(request.url?.path == "/jellyfin/ScheduledTasks")
        return HTTPResult(status: 200, data: Data(#"[{"Key":"Other","State":"Idle"},{"Key":"RefreshLibrary","State":"Cancelling","LastExecutionResult":{"EndTimeUtc":"2026-12-02T00:00:00Z"}}]"#.utf8))
    }
    #expect(await client.libraryScan() == ProviderLibraryScan(active: true, lastFinishedAt: "2026-12-02T00:00:00Z"))
    let unavailable = JellyfinClient(configuration: configuration) { _ in HTTPResult(status: 403, data: Data()) }
    #expect(await unavailable.libraryScan() == nil)
}

@Test func seriesDetailsWarnOnlyWhenEpisodePathsSuggestSeparateSeasonTrees() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    let path = "/media/Shows/Netflix"
    let series = ProviderItem(id: "category", kind: .series, title: "Netflix Presents: The Characters", path: path)
    var first = video("first", path + "/One/Season 01/Episode.mp4")
    first.kind = .episode
    first.seriesID = series.id
    var second = first
    second.id = "second"
    second.path = path + "/Two/S01/Episode.mp4"
    provider.set(libraries: [showsLibrary], items: [showsLibrary.id: [series, first, second]])
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let seriesID = try #require(try db.query("SELECT id FROM items WHERE provider_id = 'category'").first?.int("id"))
    let queries = LibraryQueries(db: db)
    #expect(try queries.item(id: seriesID, provider: provider)?.possibleSeriesFolderMismatch == true)

    first.path = path + "/Season 01/Episode.mp4"
    second.path = path + "/Season 02/Episode.mp4"
    provider.set(libraries: [showsLibrary], items: [showsLibrary.id: [series, first, second]])
    await sync.runFull(trigger: "test")
    #expect(try queries.item(id: seriesID, provider: provider)?.possibleSeriesFolderMismatch == nil)
}

func sampleLibrary(_ provider: FakeProvider) {
    var movie = video("m1", "/media/Movies/Heat (1995).mp4", size: Int64(slowFile.count))
    movie.kind = .movie
    movie.title = "Heat"
    movie.genres = ["Crime", "Drama"]
    movie.year = 1995
    var mkv = video("m2", "/media/Movies/Alien.mkv")
    mkv.kind = .movie
    mkv.title = "Alien"
    mkv.container = "mkv"
    let series = ProviderItem(id: "s1", kind: .series, title: "Lost", path: "/media/Shows/Lost")
    let season = ProviderItem(id: "se1", kind: .season, title: "Season 1", path: "/media/Shows/Lost/S01", seriesID: "s1", seasonNumber: 1)
    var episode = video("e1", "/media/Shows/Lost/S01/Lost S01E01.mp4")
    episode.kind = .episode
    episode.title = "Pilot"
    episode.seriesID = "s1"
    episode.seasonID = "se1"
    episode.seasonNumber = 1
    episode.episodeNumber = 1
    provider.set(
        libraries: [moviesLibrary, showsLibrary, videosLibrary, musicLibrary],
        items: [
            "lib-movies": [movie, mkv],
            // Episodes before their series, as a provider might return them.
            "lib-shows": [episode, season, series],
            "lib-videos": [
                video("v10", "/media/Videos/Course/10 Ten.mp4"),
                video("v2", "/media/Videos/Course/2 Two.mp4"),
                video("v1", "/media/Videos/Course/Extras/1 One.mp4"),
                video("vr", "/media/Videos/Root.mp4"),
            ],
        ],
        collections: [ProviderCollection(id: "c1", title: "Favourites", itemIDs: ["m1", "s1", "unknown"])],
        files: ["m1": slowFile, "e1": fastFile, "v10": fastFile, "v2": fastFile, "v1": fastFile, "vr": fastFile])
}

@Test func fullSyncCachesLibraryGroupsCollectionsAndFlags() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let status = await sync.status
    #expect(status.state == "idle")
    let summary = try #require(status.summary)
    #expect(summary.movies == 2 && summary.series == 1 && summary.episodes == 1 && summary.videos == 4)
    #expect(summary.videoGroups == 3 && summary.collections == 1)
    #expect(summary.flagged == 1 && summary.slow == 1)
    #expect(summary.probed == 6) // the MKV isn't probed
    #expect(try db.query("SELECT COUNT(*) AS n FROM libraries").first?.int("n") == 3) // music is skipped

    let episode = try #require(try db.query("SELECT * FROM items WHERE provider_id = 'e1'").first)
    let seriesID = try db.query("SELECT id FROM items WHERE provider_id = 's1'").first?.int64("id")
    #expect(episode.int64("series_id") == seriesID)
    #expect(episode.int64("season_id") != nil)
    #expect(try db.query("SELECT problems FROM items WHERE provider_id = 'm1'").first?.string("problems") == "faststart")
    #expect(try db.query("SELECT problems FROM items WHERE provider_id = 'm2'").first?.string("problems") == "container")

    let order = try db.query("""
        SELECT i.provider_id, g.name FROM items i JOIN video_groups g ON g.id = i.video_group_id
        ORDER BY g.name, i.group_order
        """).map { "\($0.string("name")!):\($0.string("provider_id")!)" }
    #expect(order == ["Course:v1", "Course:v2", "Course:v10", "Videos:vr"])
    let members = try db.query("SELECT i.provider_id FROM provider_collection_items c JOIN items i ON i.id = c.item_id ORDER BY position")
    #expect(members.compactMap { $0.string("provider_id") } == ["m1", "s1"])

    // A second sync re-probes nothing.
    let reads = provider.rangeReads
    await sync.runFull(trigger: "test")
    #expect(provider.rangeReads == reads)
    #expect(await sync.status.summary?.probed == 0)
}

@Test func resyncRelinksChangedIDsAndMarksMissing() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let idsBefore = Dictionary(uniqueKeysWithValues: try db.query("SELECT id, path FROM items").map { ($0.string("path")!, $0.int64("id")!) })

    // The library was re-created (same paths, new IDs), one video moved folders, and one vanished.
    var movie = video("m1-new", "/media/Movies/Heat (1995).mp4", size: Int64(slowFile.count))
    movie.kind = .movie
    var moved = video("v2-new", "/media/Videos/Elsewhere/2 Two.mp4")
    moved.fileSize = Int64(fastFile.count)
    provider.set(
        libraries: [moviesLibrary, videosLibrary],
        items: ["lib-movies": [movie], "lib-videos": [video("v10", "/media/Videos/Course/10 Ten.mp4"), moved]],
        files: ["m1-new": slowFile, "v2-new": fastFile])
    await sync.runFull(trigger: "test")
    let summary = try #require(await sync.status.summary)
    let resyncStatus = await sync.status
    #expect(resyncStatus.state == "idle", "\(resyncStatus.error ?? "")")
    #expect(summary.relinked == 2)
    #expect(try db.query("SELECT id FROM items WHERE provider_id = 'm1-new'").first?.int64("id") == idsBefore["/media/Movies/Heat (1995).mp4"])
    #expect(try db.query("SELECT id FROM items WHERE provider_id = 'v2-new'").first?.int64("id") == idsBefore["/media/Videos/Course/2 Two.mp4"])
    // The relinked movie kept its faststart result, so it isn't probed again.
    #expect(try db.query("SELECT faststart FROM items WHERE provider_id = 'm1-new'").first?.bool("faststart") == false)

    let missing = try db.query("SELECT provider_id, problems FROM items WHERE missing = 1 ORDER BY provider_id")
    #expect(missing.compactMap { $0.string("provider_id") } == ["e1", "m2", "s1", "se1", "v1", "vr"])
    #expect(missing.first { $0.string("provider_id") == "e1" }?.string("problems") == "missing")
    #expect(missing.first { $0.string("provider_id") == "s1" }?.string("problems") == "") // not a playable item
    #expect(try db.query("SELECT missing FROM libraries WHERE provider_id = 'lib-shows'").first?.bool("missing") == true)
    #expect(try db.query("SELECT missing FROM provider_collections").first?.bool("missing") == true)
    let groups = try db.query("SELECT name, missing FROM video_groups ORDER BY name").map { "\($0.string("name")!)=\($0.int("missing")!)" }
    #expect(groups == ["Course=0", "Elsewhere=0", "Extras=1", "Videos=1"])
}

@Test func replacedFileIsProbedAgain() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    // Heat was fixed with faststart: same ID and path, new size.
    let fixed = mp4([("ftyp", 24), ("moov", 56), ("mdat", 64)])
    var movie = video("m1", "/media/Movies/Heat (1995).mp4", size: Int64(fixed.count))
    movie.kind = .movie
    provider.set(libraries: [moviesLibrary], items: ["lib-movies": [movie]], files: ["m1": fixed])
    await sync.runFull(trigger: "test")
    let row = try #require(try db.query("SELECT faststart, problems FROM items WHERE provider_id = 'm1'").first)
    #expect(row.bool("faststart") == true)
    #expect(row.string("problems") == "")
}

@Test func webhookBatchSyncsOnlyChangedItems() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")

    var items = [video("v10", "/media/Videos/Course/10 Ten.mp4"), video("v2", "/media/Videos/Course/2 Two.mp4"),
                 video("v1", "/media/Videos/Course/Extras/1 One.mp4"), video("vr", "/media/Videos/Root.mp4"),
                 video("v3", "/media/Videos/Course/3 Three.mp4")]
    items[0].userData.played = true
    provider.set(libraries: [moviesLibrary, showsLibrary, videosLibrary],
                 items: ["lib-movies": try await provider.items(in: moviesLibrary),
                         "lib-shows": try await provider.items(in: showsLibrary), "lib-videos": items],
                 files: ["v3": fastFile])
    await sync.enqueueChanges(changed: ["v3", "v10"], removed: ["vr"], delay: .milliseconds(10))
    await sync.enqueueChanges(changed: ["v3"], removed: [], delay: .milliseconds(10))
    try await Task.sleep(for: .milliseconds(100))
    await sync.flushChanges()

    #expect(await sync.status.trigger == "webhook")
    #expect(try db.query("SELECT played FROM items WHERE provider_id = 'v10'").first?.bool("played") == true)
    #expect(try db.query("SELECT missing FROM items WHERE provider_id = 'vr'").first?.bool("missing") == true)
    let order = try db.query("SELECT provider_id FROM items WHERE video_group_id IS NOT NULL AND missing = 0 ORDER BY video_group_id, group_order")
    #expect(order.compactMap { $0.string("provider_id") } == ["v1", "v2", "v3", "v10"])
    #expect(try db.query("SELECT faststart FROM items WHERE provider_id = 'v3'").first?.bool("faststart") == true)
}

@Test func webhookEpisodeForUnknownSeriesFallsBackToFullSync() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let series = ProviderItem(id: "s2", kind: .series, title: "Dark", path: "/media/Shows/Dark")
    var episode = video("e2", "/media/Shows/Dark/S01/Dark S01E01.mp4")
    episode.kind = .episode
    episode.seriesID = "s2"
    provider.set(libraries: [moviesLibrary, showsLibrary, videosLibrary],
                 items: ["lib-shows": [series, episode],
                         "lib-movies": try await provider.items(in: moviesLibrary),
                         "lib-videos": try await provider.items(in: videosLibrary)], files: ["e2": fastFile])
    await sync.enqueueChanges(changed: ["e2"], removed: [], delay: .milliseconds(1))
    await sync.flushChanges()
    let row = try #require(try db.query("SELECT series_id FROM items WHERE provider_id = 'e2'").first)
    #expect(row.int64("series_id") == (try db.query("SELECT id FROM items WHERE provider_id = 's2'").first?.int64("id")))
    #expect(try db.query("SELECT trigger FROM sync_runs ORDER BY id DESC LIMIT 1").first?.string("trigger") == "webhook")
}

@Test func faststartProbeWalksTopLevelBoxes() async throws {
    let provider = FakeProvider()
    let large = withUnsafeBytes(of: UInt32(1).bigEndian, Array.init) + Array("free".utf8)
        + withUnsafeBytes(of: UInt64(32).bigEndian, Array.init) + [UInt8](repeating: 0, count: 16)
    provider.set(libraries: [], items: [:], files: [
        "fast": fastFile, "slow": slowFile, "large": mp4([("ftyp", 16)]) + large + mp4([("moov", 16)]),
        "short": [0, 0, 0], "neither": mp4([("ftyp", 16), ("free", 16)]),
    ])
    #expect(try await FaststartProbe.probe(itemID: "fast", provider: provider) == .init(faststart: true, fileSize: Int64(fastFile.count)))
    #expect(try await FaststartProbe.probe(itemID: "slow", provider: provider).faststart == false)
    #expect(try await FaststartProbe.probe(itemID: "large", provider: provider).faststart == true)
    #expect(try await FaststartProbe.probe(itemID: "short", provider: provider).faststart == nil)
    #expect(try await FaststartProbe.probe(itemID: "neither", provider: provider).faststart == nil)
    await #expect(throws: JellyfinError.self) { try await FaststartProbe.probe(itemID: "absent", provider: provider) }
}

@Test func libraryRoutesServeTheCache() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let services = AppServices(provider: provider, db: db, webhookSecret: "hook-secret")
    await services.sync.runFull(trigger: "test")
    let decoder = JSONDecoder()
    decoder.dateDecodingStrategy = .iso8601

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/library", method: .get) { response in
            let overview = try decoder.decode(LibraryOverview.self, from: Data(response.body.readableBytesView))
            #expect(overview.counts.movies == 2 && overview.counts.flagged == 1 && overview.counts.slow == 1)
            #expect(overview.counts.playable == 6)
            #expect(overview.genres == ["Crime", "Drama"])
        }
        try await client.execute(uri: "/api/library/items?tab=movies&genre=Crime", method: .get) { response in
            let page = try decoder.decode(LibraryPage.self, from: Data(response.body.readableBytesView))
            #expect(page.entries.map(\.title) == ["Heat"])
            #expect(page.entries.first?.status == "slow")
        }
        try await client.execute(uri: "/api/library/items?tab=movies&q=%25", method: .get) { response in
            let page = try decoder.decode(LibraryPage.self, from: Data(response.body.readableBytesView))
            #expect(page.total == 0) // % is a literal, not a wildcard
        }
        try await client.execute(uri: "/api/library/items?tab=shows", method: .get) { response in
            let page = try decoder.decode(LibraryPage.self, from: Data(response.body.readableBytesView))
            #expect(page.entries.first?.subtitle == "1 episode")
        }
        var groupID = 0
        try await client.execute(uri: "/api/library/items?tab=videos&q=One", method: .get) { response in
            let page = try decoder.decode(LibraryPage.self, from: Data(response.body.readableBytesView))
            #expect(page.entries.map(\.title) == ["Course", "Extras"])
            #expect(page.entries.first?.count == 3)
            groupID = page.entries.first?.id ?? 0
        }
        try await client.execute(uri: "/api/library/groups/\(groupID)", method: .get) { response in
            let group = try decoder.decode(VideoGroupDetail.self, from: Data(response.body.readableBytesView))
            #expect(group.videos.map(\.title) == ["1 One.mp4", "2 Two.mp4", "10 Ten.mp4"])
            #expect(group.subfolders == ["Extras"])
        }
        var flaggedID = 0
        try await client.execute(uri: "/api/library/items?tab=flagged", method: .get) { response in
            let page = try decoder.decode(LibraryPage.self, from: Data(response.body.readableBytesView))
            #expect(Set(page.entries.map(\.title)) == ["Heat", "Alien"])
            #expect(page.entries.allSatisfy { $0.fixCommand != nil })
            flaggedID = page.entries.first { $0.title == "Alien" }?.id ?? 0
        }
        try await client.execute(uri: "/api/library/items/\(flaggedID)", method: .get) { response in
            let item = try decoder.decode(ItemDetail.self, from: Data(response.body.readableBytesView))
            #expect(item.problems.map(\.code) == ["container"])
            #expect(item.providerURL == "http://fake/web/#/details?id=m2")
        }
        try await client.execute(uri: "/api/library/items/999999", method: .get) { response in
            #expect(response.status == .notFound)
        }
        try await client.execute(uri: "/api/images/items/\(flaggedID)", method: .get) { response in
            #expect(response.status == .ok)
            #expect(response.headers[.contentType] == "image/jpeg")
        }

        // Webhook: wrong secret, then a batch in the plugin's template format.
        try await client.execute(uri: "/api/hooks/jellyfin", method: .post, headers: [.init("X-PrimeTime-Secret")!: "nope"],
                                 body: ByteBuffer(string: "{}")) { response in
            #expect(response.status == .unauthorized)
        }
        try await client.execute(uri: "/api/hooks/jellyfin", method: .post, headers: [.init("X-PrimeTime-Secret")!: "hook-secret"],
                                 body: ByteBuffer(string: #"{"NotificationType":"ItemDeleted","ItemId":"VR"}"#)) { response in
            #expect(response.status == .ok)
            let accepted = try JSONDecoder().decode(WebhookAccepted.self, from: Data(response.body.readableBytesView))
            #expect(accepted.accepted == 1)
        }
    }

    let disabled = AppServices(provider: provider, db: db)
    try await Application(router: makeRouter(services: disabled)).test(.router) { client in
        try await client.execute(uri: "/api/hooks/jellyfin", method: .post, body: ByteBuffer(string: "{}")) { response in
            #expect(response.status == .notFound)
        }
    }
}

@Test func nightlyRunIsAtThreeAM() throws {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let evening = calendar.date(from: DateComponents(year: 2026, month: 10, day: 20, hour: 22))!
    #expect(secondsUntilNextNightlyRun(from: evening, calendar: calendar) == 5 * 3600)
    let early = calendar.date(from: DateComponents(year: 2026, month: 10, day: 21, hour: 2, minute: 30))!
    #expect(secondsUntilNextNightlyRun(from: early, calendar: calendar) == 30 * 60)
}

@Test func emptyFullSyncPreservesCacheAndDoesNotRefreshPlayout() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let before = try db.query("SELECT * FROM items")
    let stamp = before.first?.string("synced_at")
    for libraries in [[], [moviesLibrary]] {
        provider.set(libraries: libraries, items: [:])
        await sync.runFull(trigger: "test")
        #expect(await sync.status.state == "failed")
        #expect(try db.query("SELECT id FROM items WHERE missing = 1").isEmpty)
        #expect(try db.query("SELECT id FROM libraries WHERE missing = 1").isEmpty)
        #expect(try db.query("SELECT synced_at FROM items").allSatisfy { $0.string("synced_at") == stamp })
    }
    sampleLibrary(provider)
    await sync.runFull(trigger: "test")
    #expect(await sync.status.state == "idle")
}

@Test func userDataSyncPreservesStructureAndSkipsFileProbes() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let reads = provider.rangeReads
    var movie = video("m1", "/incorrect/metadata.mp4")
    movie.kind = .movie
    movie.title = "Must not replace metadata"
    movie.userData.played = true
    movie.userData.favorite = true
    movie.userData.positionTicks = 123
    // Empty libraries/collections would destroy the cache on the structural path.
    provider.set(libraries: [], items: ["lib-movies": [movie]])
    await sync.enqueueChanges(changed: ["m1"], removed: [], userDataOnly: true)
    await sync.flushChanges()
    #expect(await sync.status.state == "idle")
    let row = try #require(try db.query("SELECT * FROM items WHERE provider_id = 'm1'").first)
    #expect(row.string("title") == "Heat")
    #expect(row.bool("played") == true && row.bool("favorite") == true)
    #expect(row.int64("position_ticks") == 123)
    #expect(row.string("favorited_at") != nil)
    #expect(try db.query("SELECT id FROM provider_collections WHERE missing = 0").count == 1)
    #expect(provider.rangeReads == reads)
}

@Test func structuralVideoSyncLeavesUntouchedRootsAloneAndRetiresMovedRoot() async throws {
    let db = try testDatabase(), provider = FakeProvider()
    sampleLibrary(provider)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "test")
    let untouched = try #require(try db.query("SELECT video_group_id FROM items WHERE provider_id = 'vr'").first?.int64("video_group_id"))
    try db.execute("""
        CREATE TRIGGER protect_untouched_root BEFORE UPDATE ON video_groups
        WHEN OLD.id = \(untouched) BEGIN SELECT RAISE(ABORT, 'Untouched root rebuilt'); END;
        """)
    provider.set(libraries: [videosLibrary], items: [videosLibrary.id: [video("v2", "/media/Videos/Course/2 Two.mp4")]])
    await sync.enqueueChanges(changed: ["v2"], removed: [], delay: .zero)
    await sync.flushChanges()
    #expect(await sync.status.state == "idle")
    // Move every remaining Course item into another root. The old root and its child must retire.
    let moved = [video("v2", "/media/Videos/New/2 Two.mp4"), video("v1", "/media/Videos/New/1 One.mp4"), video("v10", "/media/Videos/New/10 Ten.mp4")]
    provider.set(libraries: [videosLibrary], items: [videosLibrary.id: moved])
    await sync.enqueueChanges(changed: moved.map(\.id), removed: [], delay: .zero)
    await sync.flushChanges()
    #expect(await sync.status.state == "idle")
    #expect(try db.query("SELECT name FROM video_groups WHERE name IN ('Course', 'Extras') AND missing = 0").isEmpty)
}

@Test func targetedUserDataIncludesJellyfinFolderFavoritesWithoutStructuralFetches() async throws {
    let db = try testDatabase()
    try db.run("INSERT INTO libraries (id, provider_id, name, locations) VALUES (1, 'videos', 'Videos', '[]')")
    try db.run("INSERT INTO video_groups (library_id, name, path, provider_id) VALUES (1, 'Course', '/videos/Course', 'folder')")
    let provider = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture", apiKey: "fixture", userID: "viewer"), transport: { request in
        #expect(request.url?.path == "/Items")
        let parts = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)
        #expect(parts?.queryItems?.contains { $0.name == "ids" && $0.value == "folder" } == true)
        #expect(parts?.queryItems?.contains { $0.name == "fields" && $0.value == "" } == true)
        return HTTPResult(status: 200, data: Data(#"{"Items":[{"Id":"folder","Name":"Course","Type":"Folder","UserData":{"IsFavorite":true}}],"TotalRecordCount":1}"#.utf8))
    })
    let sync = LibrarySync(db: db, provider: provider)
    await sync.enqueueChanges(changed: ["folder"], removed: [], userDataOnly: true)
    await sync.flushChanges()
    #expect(await sync.status.state == "idle")
    #expect(try db.query("SELECT favorite FROM video_groups WHERE provider_id = 'folder'").first?.bool("favorite") == true)
}

@Test func fullSyncFailureNamesTheLibraryAndReasonWithoutLeakingDetails() async throws {
    let db = try testDatabase()
    let provider = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture", apiKey: "fixture-secret", userID: "viewer"), transport: { request in
        let parts = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)
        let parent = parts?.queryItems?.first { $0.name == "parentId" }?.value
        switch (request.url!.path, parent) {
        case ("/Library/VirtualFolders", _):
            return HTTPResult(status: 200, data: Data(#"[{"ItemId":"m","Name":"Movies","CollectionType":"movies"},{"ItemId":"t","Name":"TV Shows","CollectionType":"tvshows"}]"#.utf8))
        case ("/Items", "m"):
            return HTTPResult(status: 200, data: Data(#"{"Items":[{"Id":"1","Name":"Film","Type":"Movie","Path":"/m/Film.mp4"}],"TotalRecordCount":1}"#.utf8))
        default:
            throw URLError(.timedOut, userInfo: [NSURLErrorFailingURLStringErrorKey: "http://fixture/Items?api_key=fixture-secret"])
        }
    })
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "manual")
    let status = await sync.status
    #expect(status.state == "failed")
    #expect(status.error == "Reading \u{201C}TV Shows\u{201D} failed: Jellyfin took too long to respond.")
    #expect(status.error?.contains("fixture-secret") == false)
}

@Test func decodingFailuresReportOnlyTheFieldPath() throws {
    struct Page: Decodable { var Items: [Item]; struct Item: Decodable { var Name: String } }
    let data = Data(#"{"Items":[{"Name":"ok"},{"Name":"/private/path"},{"Name":42}]}"#.utf8)
    do {
        _ = try JSONDecoder().decode(Page.self, from: data)
        Issue.record("expected a decoding error")
    } catch {
        let message = SyncStepError.describe(SyncStepError(context: "Reading \u{201C}TV\u{201D}", underlying: error))
        #expect(message == "Reading \u{201C}TV\u{201D} failed: Jellyfin sent an item PrimeTime couldn't read (at .Items[2].Name).")
    }
}

@Test func slowLibraryPagesAreRetriedSmallerInsteadOfFailingTheSync() async throws {
    let limits = LimitLog()
    let provider = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture", apiKey: "fixture", userID: "viewer"), transport: { request in
        let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
        let limit = Int(query.first { $0.name == "limit" }?.value ?? "") ?? 0
        let start = Int(query.first { $0.name == "startIndex" }?.value ?? "") ?? 0
        await limits.append(limit)
        // Jellyfin can only build up to 12 items in time.
        if limit > 12 { throw URLError(.timedOut) }
        let total = 30
        let items = (start..<min(start + limit, total)).map { #"{"Id":"m\#($0)","Name":"Film \#($0)","Type":"Movie"}"# }
        return HTTPResult(status: 200, data: Data(#"{"Items":[\#(items.joined(separator: ","))],"TotalRecordCount":\#(total)}"#.utf8))
    })
    let items = try await provider.items(in: ProviderLibrary(id: "m", name: "Movies", kind: "movies", locations: []))
    #expect(items.map(\.id) == (0..<30).map { "m\($0)" })
    #expect(await limits.values.prefix(4) == [50, 25, 12, 12])
}

private actor LimitLog {
    var values: [Int] = []
    func append(_ value: Int) { values.append(value) }
}

@Test func libraryPagesThatTimeOutAtTheSmallestSizeStillFail() async throws {
    let provider = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture", apiKey: "fixture", userID: "viewer"), transport: { _ in
        throw URLError(.timedOut)
    })
    await #expect(throws: URLError.self) {
        _ = try await provider.items(in: ProviderLibrary(id: "m", name: "Movies", kind: "movies", locations: []))
    }
}

@Test func itemsWithoutNamesGetStandInTitlesInsteadOfFailingTheSync() async throws {
    let provider = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture", apiKey: "fixture", userID: "viewer"), transport: { _ in
        HTTPResult(status: 200, data: Data(#"""
        {"Items":[
          {"Id":"s1","Name":"Show","Type":"Series","Path":"/tv/Show"},
          {"Id":"se1","Type":"Season","SeriesId":"s1","IndexNumber":1},
          {"Id":"e1","Name":null,"Type":"Episode","SeriesId":"s1","SeasonId":"se1","IndexNumber":3,"ParentIndexNumber":1,
           "Path":"/tv/Show/Season 1/Show - S01E03.mp4","People":[{"Name":null,"Type":"Actor"},{"Name":"Ann","Type":"Actor"}],
           "Studios":[{"Name":null},{"Name":"Net"}]},
          {"Id":"e2","Name":"  ","Type":"Episode","SeriesId":"s1","SeasonId":"se1","Path":"/tv/Show/Season 1/Extra Bit.mkv"},
          {"Id":"se0","Type":"Season","SeriesId":"s1","IndexNumber":0}
        ],"TotalRecordCount":5}
        """#.utf8))
    })
    let items = try await provider.items(in: ProviderLibrary(id: "tv", name: "Shows", kind: "tvshows", locations: []))
    #expect(items.map(\.title) == ["Show", "Season 1", "Episode 3", "Extra Bit", "Specials"])
    #expect(items[2].people.map(\.name) == ["Ann"])
    #expect(items[2].studios == ["Net"])
}
