import Foundation
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private func program(_ id: Int, show: String, season: Int? = nil, episode: Int? = nil, release: String = "~",
                     duration: Int = 1800) -> ProgramCandidate {
    ProgramCandidate(itemID: id, duration: duration, showKey: show, season: season, episode: episode, release: release)
}

// Show A: 4 episodes over two seasons, listed out of order. Show B: 2 episodes. A movie and a two-video group.
private let candidates = [
    program(1, show: "series:A", season: 1, episode: 1, release: "2001"),
    program(2, show: "series:A", season: 2, episode: 1, release: "2002"),
    program(3, show: "series:A", season: 1, episode: 2, release: "2001b"),
    program(4, show: "series:A", season: 2, episode: 2, release: "2002b"),
    program(10, show: "series:B", season: 1, episode: 1, release: "1999"),
    program(11, show: "series:B", season: 1, episode: 2, release: "1999b"),
    program(20, show: "item:20", release: "1985"),
    program(30, show: "group:G", episode: 1, release: "2020"),
    program(31, show: "group:G", episode: 2, release: "2020"),
]

private func ids(_ mode: OrderMode) -> [Int] { ProgramList.order(candidates, mode: mode).map(\.itemID) }

@Test func splitMixIsStableAcrossPlatforms() {
    var generator = SplitMix64(seed: 0)
    #expect(generator.next() == 0xE220_A839_7B1D_CDAF)
    #expect(generator.next() == 0x6E78_9E6A_A1B9_65F4)
    #expect(seededShuffle(Array(1...10), seed: 42) == seededShuffle(Array(1...10), seed: 42))
    #expect(seededShuffle(Array(1...10), seed: 42) != seededShuffle(Array(1...10), seed: 43))
    #expect(Set(seededShuffle(Array(1...10), seed: 7)) == Set(1...10))
    #expect(stableHash("primetime") == stableHash("primetime"))
    #expect(dailySeed(channelID: 1, day: "2026-10-20") != dailySeed(channelID: 1, day: "2026-10-21"))
}

@Test func orderModes() {
    #expect(ids(.custom) == [1, 2, 3, 4, 10, 11, 20, 30, 31])
    #expect(ids(.random) == ids(.custom)) // shuffled per day by the builder
    #expect(ids(.releaseDate) == [20, 10, 11, 1, 3, 2, 4, 30, 31])
    #expect(ids(.show) == [1, 3, 2, 4, 10, 11, 20, 30, 31])
    // A season 1, B season 1, the movie, the group; then A season 2.
    #expect(ids(.season) == [1, 3, 10, 11, 20, 30, 31, 2, 4])
    // Interleaved by (season, episode); the group's videos and the movie count as season 1.
    #expect(ids(.seasonEpisode) == [1, 10, 20, 30, 3, 11, 31, 2, 4])
    #expect(ids(.miniMarathon) == [1, 3, 2, 10, 11, 20, 30, 31, 4])
}

@Test func builderPlaysBackToBackAndResumes() {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let builder = PlayoutBuilder(channelID: 1, mode: .custom, programs: ProgramList.order(candidates, mode: .custom), calendar: calendar)
    let start = 1_800_000_000
    let airings = builder.build(from: start, until: start + 6 * 3600, resume: nil)
    #expect(airings.count == 12)
    #expect(airings.first?.start == start)
    #expect(zip(airings, airings.dropFirst()).allSatisfy { $0.end == $1.start })
    #expect(airings.map(\.itemID).prefix(10) == [1, 2, 3, 4, 10, 11, 20, 30, 31, 1]) // cycles
    #expect(airings.last!.end >= start + 6 * 3600)

    // Resuming continues after the same item, even if the list changed around it.
    let resumed = builder.build(from: 0, until: 3600, resume: AiringDraft(start: 0, end: 0, itemID: 11, seqIndex: 99, seqDay: nil))
    #expect(resumed.first?.itemID == 20)
    let edited = PlayoutBuilder(channelID: 1, mode: .custom, programs: [candidates[6], candidates[4], candidates[5]], calendar: calendar)
    #expect(edited.build(from: 0, until: 60, resume: AiringDraft(start: 0, end: 0, itemID: 10, seqIndex: 4, seqDay: nil)).first?.itemID == 11)
    // A removed item continues from its old position.
    #expect(edited.build(from: 0, until: 60, resume: AiringDraft(start: 0, end: 0, itemID: 999, seqIndex: 0, seqDay: nil)).first?.itemID == 10)
    #expect(PlayoutBuilder(channelID: 1, mode: .custom, programs: [], calendar: calendar).build(from: 0, until: 100, resume: nil).isEmpty)
}

@Test func randomReshufflesEachLocalDayDeterministically() {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let many = (1...40).map { program($0, show: "item:\($0)", duration: 3600) }
    let builder = PlayoutBuilder(channelID: 7, mode: .random, programs: many, calendar: calendar)
    let midnight = Int(calendar.date(from: DateComponents(year: 2026, month: 10, day: 21))!.timeIntervalSince1970)
    let first = builder.build(from: midnight, until: midnight + 2 * 86_400, resume: nil)
    #expect(first == builder.build(from: midnight, until: midnight + 2 * 86_400, resume: nil))
    let day1 = first.filter { $0.seqDay == "2026-10-21" }.map(\.itemID)
    let day2 = first.filter { $0.seqDay == "2026-10-22" }.map(\.itemID)
    #expect(day1.count == 24 && day2.count == 24)
    #expect(day1 != day2)
    #expect(Set(day1).count == 24) // no repeats within a day while the list lasts
    // Rebuilding mid-day continues that day's shuffle.
    let resumed = builder.build(from: first[5].end, until: first[5].end + 3600, resume: first[5])
    #expect(resumed.first?.itemID == first[6].itemID)
}

/// A clock tests can move.
final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var current: Date
    init(_ date: Date) { current = date }
    var now: Date { lock.withLock { current } }
    func advance(_ seconds: TimeInterval) { lock.withLock { current += seconds } }
}

func playoutFixture() async throws -> (Database, FakeProvider, AppServices, TestClock) {
    let db = try testDatabase()
    let provider = FakeProvider()
    sampleLibrary(provider)
    let clock = TestClock(Date(timeIntervalSince1970: 1_800_000_000 + 600))
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let playout = PlayoutService(db: db, calendar: calendar, now: { clock.now })
    let services = AppServices(provider: provider, db: db, playout: playout)
    await services.sync.runFull(trigger: "test")
    return (db, provider, services, clock)
}

func itemID(_ db: Database, _ providerID: String) throws -> Int {
    try #require(try db.query("SELECT id FROM items WHERE provider_id = ?", providerID).first?.int("id"))
}

@Test func playoutRebuildsKeepTheCurrentAiring() async throws {
    let (db, provider, services, clock) = try await playoutFixture()
    let store = ChannelStore(db: db)
    let groupID = try #require(try db.query("SELECT id FROM video_groups WHERE name = 'Course'").first?.int("id"))
    let id = try store.create(ChannelDraft(name: "Course", entries: [.init(kind: .videoGroup, refID: groupID)]), now: isoNow())
    try await services.playout.rebuild(channelID: id)

    let airings = try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", id)
    let first = try #require(airings.first)
    #expect(first.int("start") == 1_800_000_000 - 1_800_000_000 % 1800) // the current half hour
    #expect(airings.last!.int("end")! >= Int(clock.now.timeIntervalSince1970) + 7 * 86_400)
    #expect(zip(airings, airings.dropFirst()).allSatisfy { $0.int("end") == $1.int("start") })
    #expect(airings.prefix(3).compactMap { $0.int("item_id") } == [try itemID(db, "v1"), try itemID(db, "v2"), try itemID(db, "v10")])

    // Mid-airing edit: add a movie. What's on now keeps playing; the rest is rebuilt after it.
    clock.advance(60)
    let now = Int(clock.now.timeIntervalSince1970)
    let current = try #require(try db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ?", id, now, now).first)
    let heat = try itemID(db, "m1")
    try store.update(id: id, ChannelDraft(name: "Course", entries: [.init(kind: .videoGroup, refID: groupID), .init(kind: .movie, refID: heat)]),
                     now: isoNow())
    try await services.playout.rebuild(channelID: id)
    let after = try db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? ORDER BY start LIMIT 5", id, now)
    #expect(after.first?.int("id") == current.int("id"))
    #expect(after.compactMap { $0.int("item_id") }.contains(heat))

    // A refresh with nothing changed only extends; a sync that drops an item rebuilds without it.
    let count = try db.query("SELECT COUNT(*) AS n FROM airings").first?.int("n")
    try await services.playout.refreshAll()
    #expect(try db.query("SELECT COUNT(*) AS n FROM airings").first?.int("n") == count)
    var movie = video("m1", "/media/Movies/Heat (1995).mp4", size: Int64(slowFile.count))
    movie.kind = .movie
    movie.container = "mkv" // now can't direct-play
    provider.set(libraries: [moviesLibrary, videosLibrary],
                 items: ["lib-movies": [movie], "lib-videos": try await provider.items(in: videosLibrary)])
    await services.sync.runFull(trigger: "test")
    let future = try db.query("SELECT item_id FROM airings WHERE channel_id = ? AND start > ?", id, now).compactMap { $0.int("item_id") }
    #expect(!future.isEmpty && !future.contains(heat))
}

@Test func channelAndGuideRoutes() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let decoder = JSONDecoder()
    decoder.dateDecodingStrategy = .iso8601
    let heat = try itemID(db, "m1"), series = try itemID(db, "s1")

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        var groupID = 0
        try await client.execute(uri: "/api/channel-groups", method: .post, body: ByteBuffer(string: #"{"name":"Movies"}"#)) { response in
            groupID = try decoder.decode(ChannelGroupInfo.self, from: Data(response.body.readableBytesView)).id
        }
        var channelID = 0
        try await client.execute(uri: "/api/channels", method: .post,
                                 body: ByteBuffer(string: #"{"name":"Heat & Lost","favorite":true,"groupIDs":[\#(groupID)],"entries":[{"kind":"movie","refID":\#(heat)},{"kind":"series","refID":\#(series)}]}"#)) { response in
            let detail = try decoder.decode(ChannelDetail.self, from: Data(response.body.readableBytesView))
            #expect(detail.channel.number == 101)
            #expect(detail.channel.logoURL == "/api/channels/\(detail.channel.id)/logo")
            #expect(detail.entries.map(\.status) == ["ok", "ok"])
            channelID = detail.channel.id
        }
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(string: #"{"name":"Clash","number":101}"#)) { response in
            #expect(response.status == .badRequest)
            #expect(String(buffer: response.body).contains("already Heat & Lost"))
        }
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(string: #"{"name":"  ","number":5}"#)) { response in
            #expect(response.status == .badRequest)
        }
        var copyID = 0
        try await client.execute(uri: "/api/channels/\(channelID)/duplicate", method: .post) { response in
            let detail = try decoder.decode(ChannelDetail.self, from: Data(response.body.readableBytesView))
            #expect(detail.channel.name == "Heat & Lost (copy)" && detail.channel.number == 102)
            copyID = detail.channel.id
        }
        try await client.execute(uri: "/api/guide?favorites=1&from=1800000000&to=1800010800", method: .get) { response in
            let guide = try decoder.decode(GuideResponse.self, from: Data(response.body.readableBytesView))
            #expect(guide.channels.map(\.channel.id) == [channelID, copyID]) // a duplicate keeps the favorite star
            let airings = guide.channels[0].airings
            #expect(airings.first?.title == "Heat")
            #expect(airings.first?.streamURL == "http://fake/Videos/m1")
            #expect(airings.dropFirst().first?.title == "Lost")
            #expect(airings.dropFirst().first?.subtitle == "S1 E1 · Pilot")
        }
        try await client.execute(uri: "/api/guide.xml?favorites=1&from=1800000000&days=1", method: .get,
                                 headers: [.init("Host")!: "nas:8080"]) { response in
            #expect(response.status == .ok)
            #expect(response.headers[.contentType] == "application/xml; charset=utf-8")
            let xml = String(buffer: response.body)
            #expect(xml.contains(#"<channel id="primetime.\#(channelID)">"#) && xml.contains(#"<channel id="primetime.\#(copyID)">"#))
            #expect(xml.contains("<title>Heat</title>") && xml.contains("<title>Lost</title>"))
            #expect(xml.contains("<sub-title>S1 E1 · Pilot</sub-title>"))
            #expect(xml.contains("Heat &amp; Lost"))
            #expect(!xml.contains("http://fake/")) // direct-play URLs never leave through the export
        }
        try await client.execute(uri: "/api/guide.xml?days=8", method: .get) { response in #expect(response.status == .badRequest) }
        try await client.execute(uri: "/api/guide?group=\(groupID)&offset=1&limit=1", method: .get) { response in
            let guide = try decoder.decode(GuideResponse.self, from: Data(response.body.readableBytesView))
            #expect(guide.totalChannels == 2 && guide.channels.map(\.channel.id) == [copyID])
        }
        try await client.execute(uri: "/api/now?channel=101", method: .get) { response in
            #expect(response.status == .ok) // the fixture's clock is in 2027; the live clock may show nothing on now
        }
        try await client.execute(uri: "/api/channels/renumber", method: .post, body: ByteBuffer(string: #"{"groupID":\#(groupID),"start":102,"step":1,"apply":true}"#)) { response in
            let result = try decoder.decode(RenumberResponse.self, from: Data(response.body.readableBytesView))
            // Both channels are in the group, so 101→102 and 102→103 don't conflict with each other.
            #expect(result.applied && result.changes.map(\.to) == [102, 103])
        }
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(string: #"{"name":"Other","number":104}"#)) { _ in }
        try await client.execute(uri: "/api/channels/renumber", method: .post, body: ByteBuffer(string: #"{"groupID":\#(groupID),"start":103,"step":1,"apply":true}"#)) { response in
            let result = try decoder.decode(RenumberResponse.self, from: Data(response.body.readableBytesView))
            #expect(!result.applied && result.changes.last?.conflict == "104 Other")
        }
        try await client.execute(uri: "/api/channel-groups/\(groupID)", method: .delete) { response in
            #expect(response.status == .noContent)
        }
        try await client.execute(uri: "/api/channels/\(channelID)", method: .get) { response in
            let detail = try decoder.decode(ChannelDetail.self, from: Data(response.body.readableBytesView))
            #expect(detail.channel.groupIDs.isEmpty) // the channel stays
        }

        // Logos: generated by default, uploads limited by type and size.
        try await client.execute(uri: "/api/channels/\(channelID)/logo", method: .get) { response in
            #expect(response.headers[.contentType] == "image/svg+xml")
            #expect(String(buffer: response.body).contains(">HL<"))
        }
        try await client.execute(uri: "/api/channels/\(channelID)/logo", method: .put, headers: [.contentType: "text/html"],
                                 body: ByteBuffer(string: "<html>")) { response in
            #expect(response.status == .unsupportedMediaType)
        }
        try await client.execute(uri: "/api/channels/\(channelID)/logo", method: .put, headers: [.contentType: "image/png"],
                                 body: ByteBuffer(bytes: [0x89, 0x50, 0x4E, 0x47])) { response in
            let summary = try decoder.decode(ChannelSummary.self, from: Data(response.body.readableBytesView))
            #expect(summary.logoURL.hasPrefix("/api/channels/\(channelID)/logo?v="))
        }
        try await client.execute(uri: "/api/channels/\(channelID)/logo", method: .get) { response in
            #expect(response.headers[.contentType] == "image/png")
            #expect(Array(response.body.readableBytesView) == [0x89, 0x50, 0x4E, 0x47])
        }
        try await client.execute(uri: "/api/channels/\(channelID)/logo", method: .delete) { response in
            #expect(response.status == .ok)
        }

        // Settings: partial updates keep defaults; invalid choices are refused.
        try await client.execute(uri: "/api/settings/appletv", method: .put, body: ByteBuffer(string: #"{"bannerSeconds":8}"#)) { response in
            let settings = try decoder.decode(AppleTVSettings.self, from: Data(response.body.readableBytesView))
            #expect(settings.bannerSeconds == 8 && settings.guideWindowMinutes == 150)
        }
        try await client.execute(uri: "/api/settings/appletv", method: .put, body: ByteBuffer(string: #"{"bannerSeconds":4}"#)) { response in
            #expect(response.status == .badRequest)
        }
        try await client.execute(uri: "/api/settings/appletv", method: .get) { response in
            let settings = try decoder.decode(AppleTVSettings.self, from: Data(response.body.readableBytesView))
            #expect(settings.bannerSeconds == 8)
        }

        // Preview of an unsaved draft, and the library's "used by".
        try await client.execute(uri: "/api/channels/preview", method: .post,
                                 body: ByteBuffer(string: #"{"orderMode":"custom","entries":[{"kind":"series","refID":\#(series)}]}"#)) { response in
            let list = try decoder.decode(AiringList.self, from: Data(response.body.readableBytesView))
            #expect(list.airings.count == 10 && list.airings.allSatisfy { $0.title == "Lost" })
        }
        try await client.execute(uri: "/api/library/items/\(try itemID(db, "e1"))", method: .get) { response in
            let item = try decoder.decode(ItemDetail.self, from: Data(response.body.readableBytesView))
            #expect(item.usedBy == ["102 Heat & Lost", "103 Heat & Lost (copy)"])
        }
        try await client.execute(uri: "/api/library/search?kind=episode&q=P", method: .get) { response in
            let page = try decoder.decode(PickerPage.self, from: Data(response.body.readableBytesView))
            #expect(page.results.isEmpty)
        }
        try await client.execute(uri: "/api/library/search?kind=episode&q=Pi", method: .get) { response in
            let page = try decoder.decode(PickerPage.self, from: Data(response.body.readableBytesView))
            #expect(page.results.map(\.title) == ["Pilot"])
        }
        try await client.execute(uri: "/api/channels/\(channelID)", method: .delete) { response in
            #expect(response.status == .noContent)
        }
        #expect(try db.query("SELECT COUNT(*) AS n FROM airings WHERE channel_id = ?", channelID).first?.int("n") == 0)
    }
}

@Test func playbackReports() async throws {
    let (db, provider, services, _) = try await playoutFixture()
    let decoder = JSONDecoder()
    let heat = try itemID(db, "m1")

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/items/\(heat)/played", method: .post) { response in
            #expect(response.status == .noContent)
        }
        #expect(provider.played == ["m1"])
        let played = try db.query("SELECT played FROM items WHERE id = ?", heat).first?.int("played")
        #expect(played == 1)
        try await client.execute(uri: "/api/items/999999/played", method: .post) { response in
            #expect(response.status == .notFound)
        }

        let report = #"{"itemID":\#(heat),"channelID":1,"message":"HTTP 404"}"#
        try await client.execute(uri: "/api/playback/problems", method: .post, body: ByteBuffer(string: report)) { response in
            let result = try decoder.decode(PlaybackProblemResult.self, from: Data(response.body.readableBytesView))
            #expect(result.action == "rechecked")
        }
        await services.sync.flushChanges()
        let kept = try db.query("SELECT missing FROM items WHERE id = ?", heat).first?.int("missing")
        #expect(kept == 0)

        provider.remove("m1")
        try await client.execute(uri: "/api/playback/problems", method: .post, body: ByteBuffer(string: report)) { response in
            let result = try decoder.decode(PlaybackProblemResult.self, from: Data(response.body.readableBytesView))
            #expect(result.action == "removed")
        }
        await services.sync.flushChanges()
        let missing = try db.query("SELECT missing FROM items WHERE id = ?", heat).first?.int("missing")
        #expect(missing == 1)
    }
}
