import Foundation
import Hummingbird
import HummingbirdTesting
import NIOCore
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private var utc: Calendar { var c = Calendar(identifier: .gregorian); c.timeZone = TimeZone(secondsFromGMT: 0)!; return c }
private let monday = 1_792_368_000 // 2026-10-19 00:00 UTC
private func candidate(_ id: Int, _ duration: Int = 300, show: String? = nil, episode: Int? = nil,
                       part: String? = nil, partNumber: Int? = nil) -> ProgramCandidate {
    ProgramCandidate(itemID: id, duration: duration, showKey: show ?? "item:\(id)", season: 1,
                     episode: episode ?? id, release: String(format: "%04d", id), partKey: part, partNumber: partNumber)
}
private func slot(_ id: String = "slot", amount: ProgramSlot.Amount = .one, minute: Int? = 0) -> ProgramSlot {
    var value = ProgramSlot(); value.id = id; value.amount = amount; value.startMinute = minute; return value
}
private func engine(_ slots: [ProgramSlot], programs: [ProgramCandidate], config: ChannelProgramming? = nil,
                    folders: [String: [ProgramCandidate]] = [:], fallback: ProgramCandidate? = nil,
                    calendar: Calendar = utc) -> ScheduleEngine {
    var p = config ?? ChannelProgramming(); p.mode = .programmed
    if p.templates.isEmpty { p.templates = [DayTemplate(id: "daily", slots: slots)] }
    let sources = Dictionary(p.allTemplates.flatMap { t in t.slots.map { (t.id + "/" + $0.id, programs) } }, uniquingKeysWith: { a, _ in a })
    return ScheduleEngine(channelID: 1, config: p, simpleOrder: .custom, programs: programs, sources: sources,
                          folders: folders, fallback: fallback, calendar: calendar)
}
private func programs(_ airings: [AiringDraft]) -> [AiringDraft] { airings.filter { $0.airingKind == "program" } }

@Test func programmedDefaultsValidationAndYearlyRanges() throws {
    var p = ChannelProgramming(); p.mode = .programmed
    try p.validate(entries: [], simpleOrder: .random)
    #expect(p.templates.count == 1 && p.templates[0].name == "Every day")
    #expect(p.templates[0].slots[0].startMinute == 0 && p.templates[0].slots[0].order == .shuffle)
    for (simple, expected) in [(OrderMode.show, ProgramSlot.Order.show), (.season, .season), (.miniMarathon, .miniMarathon)] {
        var seeded = ChannelProgramming(); seeded.mode = .programmed
        try seeded.validate(entries: [], simpleOrder: simple)
        #expect(seeded.templates[0].slots[0].order == expected)
    }
    var yearly = DayTemplate(); yearly.match = .yearly; yearly.dateStart = "12-20"; yearly.dateEnd = "01-05"
    #expect(yearly.matches(utc.date(from: DateComponents(year: 2027, month: 1, day: 3))!, calendar: utc))
    #expect(!yearly.matches(utc.date(from: DateComponents(year: 2027, month: 2, day: 3))!, calendar: utc))
    #expect(!ChannelProgramming.validMonthDay("02-30"))
    #expect(!ChannelProgramming.validMonthDay("2-01"))
    p.templates[0].slots[0].count = 51
    #expect(throws: ChannelValidationError.self) { try p.validate(entries: [], simpleOrder: .custom) }
    p.templates[0].slots[0].count = 1; p.templates[0].slots[0].guide = .block
    #expect(throws: ChannelValidationError.self) { try p.validate(entries: [], simpleOrder: .custom) }
}

@Test func m6MigrationPreservesExistingAiringsAndAllowsOffAir() throws {
    let db = try Database(path: ":memory:")
    try db.migrate(Array(migrations.prefix(4)))
    try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) VALUES (1, 'one', 'movie', 'One', 'one', 'now')")
    try db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (1, 101, 'Test', 'now', 'now')")
    try db.run("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) VALUES (1, 1, 0, 60, 1, 0)")
    try db.migrate()
    let row = try #require(try db.query("SELECT * FROM airings WHERE id = 1").first)
    #expect(row.int("item_id") == 1 && row.string("airing_kind") == "program")
    try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index, airing_kind) VALUES (1, 60, 120, NULL, 0, 'offAir')")
    #expect(try db.query("PRAGMA foreign_key_check").isEmpty)
    #expect(try ChannelStore(db: db).draft(id: 1)?.programming.mode == .simple)
}

@Test func simpleFillerAndMultipartStayTogetherAndResume() {
    var p = ChannelProgramming(); p.filler.folder = "/ads"; p.filler.order = .ordered
    let items = [candidate(1, part: "two", partNumber: 1), candidate(2, part: "two", partNumber: 2), candidate(3)]
    var e = engine([], programs: items, config: p, folders: ["/ads": [candidate(9, 30)]])
    e.config.mode = .simple
    let first = e.build(from: monday, until: monday + 1, resume: nil)
    #expect(first.map(\.itemID) == [1, 2, 9])
    let second = e.build(from: first.last!.end, until: first.last!.end + 1, resume: first.last)
    #expect(second.map(\.itemID) == [3, 9])
    #expect(first[0].cursor == first[1].cursor && first[1].cursor == first[2].cursor)
    var random = e; random.config.randomStart = true; random.programs = (1...100).map { candidate($0) }
    #expect(random.build(from: monday, until: monday + 1, resume: nil) == random.build(from: monday, until: monday + 1, resume: nil))
}

@Test func slotSeasonAndNestedFolderSourcesResolveFromTheCache() async throws {
    let (db, _, _, _) = try await playoutFixture()
    let series = try itemID(db, "s1")
    let entry = ChannelEntry(kind: .series, refID: series)
    var s = slot(); s.entry = entry; s.season = 1
    var p = ChannelProgramming(); p.mode = .programmed; p.templates = [DayTemplate(id: "daily", slots: [s])]
    p.filler.folder = "/media/Videos/Course"
    let draft = ChannelDraft(name: "Season", entries: [entry], programming: p)
    let e = try ScheduleEngine.load(channelID: 1, draft: draft, db: db, calendar: utc)
    #expect(e.sources["daily/slot"]?.allSatisfy { $0.season == 1 } == true)
    #expect(e.sources["daily/slot"]?.isEmpty == false)
    #expect(Set(e.folders["/media/Videos/Course", default: []].map(\.itemID)) == Set(try ["v1", "v2", "v10"].map { try itemID(db, $0) }))
    var invalid = p; invalid.templates[0].slots[0].entry = .init(kind: .movie, refID: 999)
    #expect(throws: ChannelValidationError.self) { try invalid.validate(entries: [entry], simpleOrder: .custom) }
}

@Test func dayTemplatePriorityChosenDaysAndNoMatch() {
    let date = utc.date(from: DateComponents(year: 2026, month: 10, day: 19))!
    let start = Int(date.timeIntervalSince1970)
    var weekend = DayTemplate(id: "weekend", name: "Weekend", match: .weekends, slots: [slot("weekend")])
    let weekday = DayTemplate(id: "weekday", name: "Weekday", match: .weekdays, slots: [slot("weekday")])
    var p = ChannelProgramming(); p.templates = [weekend, weekday, DayTemplate(id: "all", slots: [slot("all")])]
    var e = engine([], programs: [candidate(1)], config: p)
    e.sources["weekday/weekday"] = [candidate(2)]
    #expect(programs(e.build(from: start, until: start + 1, resume: nil)).first?.itemID == 2)
    weekend.match = .chosen; weekend.days = [2]; p.templates = [weekend, weekday]
    e = engine([], programs: [candidate(1)], config: p); e.sources["weekend/weekend"] = [candidate(3)]
    #expect(programs(e.build(from: start, until: start + 1, resume: nil)).first?.itemID == 3)
    p.templates = [DayTemplate(id: "none", match: .weekends, slots: [slot()])]
    let noMatch = engine([], programs: [candidate(1)], config: p).build(from: start, until: start + 1, resume: nil)
    #expect(noMatch.count == 1 && noMatch[0].airingKind == "offAir" && noMatch[0].itemID == 0)
}

@Test func timedSlotsStartLateOrSkipAndFollowImmediately() {
    var first = slot("first"); first.entry = ChannelEntry(kind: .movie, refID: 1)
    var second = slot("second", minute: 60); second.skipIfLate = true
    var e = engine([first, second], programs: [candidate(1, 7200)])
    e.sources["daily/second"] = [candidate(2)]
    #expect(programs(e.build(from: monday, until: monday + 1, resume: nil)).map(\.itemID) == [1])
    e.config.templates[0].slots[1].skipIfLate = false
    let late = programs(e.build(from: monday, until: monday + 1, resume: nil))
    #expect(late.map(\.itemID) == [1, 2] && late[1].start == monday + 7200)
    e.config.templates[0].slots[1].startMinute = nil
    #expect(programs(e.build(from: monday, until: monday + 1, resume: nil))[1].start == monday + 7200)
}

@Test func slotAmountsAndMultipartEpisodes() {
    let items = [candidate(1), candidate(2), candidate(3)]
    for (amount, count) in [(ProgramSlot.Amount.one, 1), (.count, 2), (.all, 3), (.duration, 3)] {
        var s = slot(amount: amount); s.count = 2; s.minutes = 15
        let airings = programs(engine([s], programs: items).build(from: monday, until: monday + 1, resume: nil))
        #expect(airings.count == count)
    }
    var s = slot(amount: .episodeParts)
    var p = ChannelProgramming(); p.keepPartsTogether = false
    let parts = [candidate(1, part: "showdown", partNumber: 1), candidate(2, part: "showdown", partNumber: 2), candidate(3)]
    #expect(programs(engine([s], programs: parts, config: p).build(from: monday, until: monday + 1, resume: nil)).map(\.itemID) == [1, 2])
    s.amount = .untilNext
    let next = slot("next", minute: 15)
    let flood = programs(engine([s, next], programs: items).build(from: monday, until: monday + 1, resume: nil))
    #expect(flood.prefix(3).map(\.itemID) == [1, 2, 3] && flood[3].start == monday + 900)
    #expect(ProgramList.multipart("Showdown (Part 2)")?.1 == 2)
    #expect(ProgramList.multipart("A Part of Life") == nil)
}

@Test func durationTrimmingTailModesAndFitAttempts() {
    var s = slot(amount: .duration); s.minutes = 15; s.tail = .offAir
    var result = engine([s], programs: [candidate(1, 600)]).build(from: monday, until: monday + 1, resume: nil)
    #expect(programs(result).count == 1)
    #expect(result[1].airingKind == "offAir" && result[1].end == monday + 900)
    s.trim = true
    result = engine([s], programs: [candidate(1, 600)]).build(from: monday, until: monday + 1, resume: nil)
    #expect(programs(result).count == 2 && programs(result)[1].outPoint == 300)
    s.trim = false; s.discardAttempts = 1
    result = engine([s], programs: [candidate(1, 1200), candidate(2, 600)]).build(from: monday, until: monday + 1, resume: nil)
    #expect(programs(result).map(\.itemID) == [2])
    s.discardAttempts = 0; s.tail = .filler
    result = engine([s], programs: [candidate(1, 600)], fallback: candidate(9, 20)).build(from: monday, until: monday + 1, resume: nil)
    #expect(result[1].airingKind == "fallback" && result[1].loop && result[1].outPoint == 20 && result[1].end == monday + 900)
    s.tail = .next
    let following = slot("after", minute: nil)
    result = engine([s, following], programs: [candidate(1, 600)]).build(from: monday, until: monday + 1, resume: nil)
    #expect(programs(result)[1].start == monday + 600)
}

@Test func slotOrdersAreDeterministicAndShuffleDoesNotRepeat() {
    let items = [candidate(3), candidate(1), candidate(2)]
    for order in [ProgramSlot.Order.custom, .inOrder, .seasonEpisode, .shuffle, .random, .shuffleShows] {
        var s = slot(amount: .count); s.count = 6; s.order = order
        let e = engine([s], programs: items)
        let result = e.build(from: monday, until: monday + 1, resume: nil)
        #expect(result == e.build(from: monday, until: monday + 1, resume: nil))
        let ids = programs(result).map(\.itemID)
        if order == .custom { #expect(Array(ids.prefix(3)) == [3, 1, 2]) }
        if order == .inOrder { #expect(Array(ids.prefix(3)) == [1, 2, 3]) }
        if order == .shuffle { #expect(Set(ids.prefix(3)).count == 3 && Set(ids.suffix(3)).count == 3) }
    }
    var s = slot(amount: .all); s.order = .shuffleShows
    let shows = [candidate(2, show: "series:a", episode: 2), candidate(1, show: "series:a", episode: 1), candidate(4, show: "series:b", episode: 2), candidate(3, show: "series:b", episode: 1)]
    let ids = programs(engine([s], programs: shows).build(from: monday, until: monday + 1, resume: nil)).map(\.itemID)
    #expect(ids == [1, 2, 3, 4] || ids == [3, 4, 1, 2])
}

@Test func showRotationKeepsItsPlaceAcrossDaysAndExtensions() {
    let items = [candidate(1, show: "series:a"), candidate(2, show: "series:a"), candidate(3, show: "series:b"), candidate(4, show: "series:b")]
    for rotation in [ProgramSlot.Rotation.ordered, .shuffled] {
        var s = slot(); s.rotation = rotation
        let e = engine([s], programs: items)
        let first = e.build(from: monday, until: monday + 2 * 86400, resume: nil)
        let next = e.build(from: first.last!.end, until: monday + 4 * 86400, resume: first.last)
        let full = e.build(from: monday, until: monday + 4 * 86400, resume: nil)
        #expect(first + next == full)
        let ids = programs(full).map(\.itemID)
        #expect(Set(ids.prefix(2)) == Set([1, 3]))
        #expect(Set(ids.suffix(2)) == Set([2, 4]))
    }
}

@Test func fillerPlacementPaddingAndOverrides() {
    for placement in [FillerSettings.Placement.before, .after, .both] {
        var p = ChannelProgramming(); p.filler.folder = "/ads"; p.filler.order = .ordered; p.filler.clips = 2; p.filler.placement = placement
        let result = engine([slot()], programs: [candidate(1)], config: p, folders: ["/ads": [candidate(9, 30)]]).build(from: monday, until: monday + 1, resume: nil)
        #expect(result.filter { $0.airingKind == "filler" }.count == (placement == .both ? 4 : 2))
        #expect(programs(result).first?.start == monday + (placement == .after ? 0 : 60))
    }
    for (padding, boundary) in [(FillerSettings.Padding.quarterHour, 900), (.halfHour, 1800), (.hour, 3600)] {
        var p = ChannelProgramming(); p.filler.folder = "/ads"; p.filler.order = .ordered; p.filler.padding = padding; p.filler.clips = 1
        let result = engine([slot()], programs: [candidate(1, 600)], config: p, folders: ["/ads": [candidate(9, 127)]]).build(from: monday, until: monday + 1, resume: nil)
        #expect(result.last(where: { $0.airingKind == "filler" })?.end == monday + boundary)
        #expect(result.contains { $0.outPoint != nil && $0.airingKind == "filler" })
    }
    var p = ChannelProgramming(); p.filler.folder = "/ads"; p.filler.amount = .minutes; p.filler.minutes = 1
    var s = slot(); s.filler = .folder; s.fillerFolder = "/other"
    var result = engine([s], programs: [candidate(1)], config: p, folders: ["/ads": [candidate(9, 20)], "/other": [candidate(10, 40)]]).build(from: monday, until: monday + 1, resume: nil)
    #expect(result.filter { $0.airingKind == "filler" }.map(\.itemID) == [10, 10])
    #expect(result[2].outPoint == 20)
    s.filler = .none
    result = engine([s], programs: [candidate(1)], config: p, folders: ["/ads": [candidate(9, 20)]]).build(from: monday, until: monday + 1, resume: nil)
    #expect(!result.contains { $0.airingKind == "filler" })
}

@Test func guideBlocksAndHiddenFillerCoverTheWholeWindow() throws {
    let db = try testDatabase()
    var s = slot(amount: .count); s.count = 2; s.guide = .block; s.title = "Saturday cartoons"
    var p = ChannelProgramming(); p.filler.folder = "/ads"
    let drafts = engine([s], programs: [candidate(1)], config: p, folders: ["/ads": [candidate(9, 30)]]).build(from: monday, until: monday + 1, resume: nil)
    // The pure merger accepts the same metadata emitted by the engine.
    let airings = drafts.enumerated().map { i, d in Airing(id: i, channelID: 1, start: Date(timeIntervalSince1970: Double(d.start)), end: Date(timeIntervalSince1970: Double(d.end)), itemID: d.itemID, kind: "video", title: "Video", airingKind: d.airingKind, guideGroup: d.guideGroup, guideTitle: d.guideTitle, guideHidden: d.guideHidden) }
    let merged = GuideQueries.mergeGuide(airings)
    #expect(merged.count == 2 && merged[0].title == "Saturday cartoons")
    #expect(merged[0].end.timeIntervalSince1970 == Double(monday + 660))
    #expect(try db.query("PRAGMA foreign_key_check").isEmpty)
}

@Test func mergedGuideExpandsFullGroupsWithinEachChannel() throws {
    let db = try testDatabase()
    let store = ChannelStore(db: db)
    let first = try store.create(ChannelDraft(name: "First"), now: isoNow())
    let second = try store.create(ChannelDraft(name: "Second"), now: isoNow())

    func insert(channel: Int, start: Int, end: Int, group: String, hidden: Bool) throws {
        try db.run("""
            INSERT INTO airings (channel_id, start, end, seq_index, airing_kind, guide_group, guide_title, guide_hidden)
            VALUES (?, ?, ?, 0, ?, ?, ?, ?)
            """, channel, start, end, hidden ? "filler" : "program", group, "Block", hidden)
    }

    try insert(channel: first, start: 0, end: 20, group: "daily:slot", hidden: false)
    try insert(channel: first, start: 20, end: 40, group: "daily:slot", hidden: true)
    try insert(channel: first, start: 40, end: 50, group: "daily:slot", hidden: false)
    try insert(channel: first, start: 50, end: 60, group: "daily:slot", hidden: true)
    try insert(channel: first, start: 60, end: 70, group: "next", hidden: false)
    try insert(channel: second, start: 0, end: 100, group: "daily:slot", hidden: false)

    let guide = try GuideQueries(db: db).airings(channelIDs: [first], from: 25, to: 30, merged: true)
    let block = try #require(guide[first]?.first)
    #expect(guide.count == 1)
    #expect(guide[first]?.count == 1)
    #expect(block.title == "Block")
    #expect(block.start.timeIntervalSince1970 == 0)
    #expect(block.end.timeIntervalSince1970 == 60)
}

@Test func daylightSavingTemplatesUseLocalCalendarDays() {
    var calendar = utc; calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let start = Int(calendar.date(from: DateComponents(year: 2026, month: 11, day: 1))!.timeIntervalSince1970)
    let result = engine([slot(minute: 360)], programs: [candidate(1)], calendar: calendar).build(from: start, until: start + 1, resume: nil)
    #expect(programs(result)[0].start == start + 7 * 3600) // fall-back day: 6 AM is seven elapsed hours after midnight
    #expect(result.last!.end == start + 25 * 3600)
}

@Test func programmedRoutesPersistPreviewAndKeepCurrentProgram() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let heat = try itemID(db, "m1")
    var p = ChannelProgramming(); p.mode = .programmed
    var s = slot(amount: .count); s.count = 2; s.startMinute = nil
    p.templates = [DayTemplate(id: "daily", slots: [s])]
    let body = ChannelDraft(name: "Programmed", entries: [.init(kind: .movie, refID: heat)], programming: p)
    let encoder = JSONEncoder(), decoder = JSONDecoder(); decoder.dateDecodingStrategy = .iso8601
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        var channelID = 0
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(data: try encoder.encode(body))) { response in
            #expect(response.status == .ok)
            let detail = try decoder.decode(ChannelDetail.self, from: Data(response.body.readableBytesView))
            channelID = detail.channel.id
            #expect(detail.programming.templates[0].slots[0].count == 2)
        }
        let before = try db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? ORDER BY start LIMIT 1", channelID, Int(clock.now.timeIntervalSince1970)).first!
        try await services.playout.rebuild(channelID: channelID)
        #expect(try db.query("SELECT id FROM airings WHERE id = ?", before.int("id")!).count == 1)
        var preview = PreviewRequest(orderMode: .custom, entries: body.entries)
        preview.programming = body.programming; preview.date = "2026-10-24"
        try await client.execute(uri: "/api/channels/preview", method: .post, body: ByteBuffer(data: try encoder.encode(preview))) { response in
            #expect(response.status == .ok)
            let result = try decoder.decode(AiringList.self, from: Data(response.body.readableBytesView))
            #expect(result.airings.filter { $0.airingKind == "program" }.count == 2)
        }
        try await client.execute(uri: "/api/library/filler-folders", method: .get) { response in
            #expect(response.status == .ok)
            let folders = try decoder.decode(FillerFolderList.self, from: Data(response.body.readableBytesView)).folders
            #expect(folders.contains("/media/Videos/Course/Extras"))
        }
        try await client.execute(uri: "/api/library/filler-clips?q=Ten", method: .get) { response in
            #expect(response.status == .ok)
            let clips = try decoder.decode(FillerClipList.self, from: Data(response.body.readableBytesView)).clips
            #expect(clips.count == 1 && clips[0].title.contains("Ten"))
        }
        try await client.execute(uri: "/api/guide?raw=1", method: .get) { response in #expect(response.status == .ok) }
    }
}

@Test func shuffleCyclesContinueAcrossMidnightAndSlotShuffleIgnoresTimes() {
    let items = (1...10).map { candidate($0, show: $0 < 6 ? "series:a" : "series:b", episode: $0) }
    for order in [ProgramSlot.Order.shuffle, .shuffleShows] {
        var s = slot(); s.order = order
        let result = programs(engine([s], programs: items).build(from: monday, until: monday + 10 * 86400, resume: nil))
        #expect(Set(result.map(\.itemID)).count == 10)
        if order == .shuffleShows {
            #expect(result.filter { $0.itemID < 6 }.map(\.itemID) == [1, 2, 3, 4, 5])
            #expect(result.filter { $0.itemID >= 6 }.map(\.itemID) == [6, 7, 8, 9, 10])
        }
    }
    var p = ChannelProgramming(); p.shuffleSlots = true
    var a = slot("a", minute: 600); a.skipIfLate = true
    let b = slot("b", minute: 900)
    let e = engine([a, b], programs: [candidate(1)], config: p)
    let result = programs(e.build(from: monday, until: monday + 1, resume: nil))
    #expect(result.map(\.start) == [monday, monday + 300])
    #expect(e.build(from: monday, until: monday + 1, resume: nil) == e.build(from: monday, until: monday + 1, resume: nil))
}

@Test func guideWindowInsideHiddenSlotKeepsPrecedingProgram() throws {
    let db = try testDatabase()
    try db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (1, 101, 'Test', 'now', 'now')")
    try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) VALUES (1, 'one', 'movie', 'Main program', 'main', 'now')")
    for (start, end, hidden, group) in [(0, 300, false, "main"), (300, 400, true, "main"), (400, 500, true, "hidden"), (500, 600, true, "hidden-2"), (600, 900, false, "next")] {
        try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index, guide_group, guide_hidden) VALUES (1, ?, ?, 1, 0, ?, ?)", start, end, group, hidden)
    }
    let query = GuideQueries(db: db)
    let merged = try query.airings(channelIDs: [1], from: 450, to: 460, merged: true)[1]!
    #expect(merged.count == 1 && merged[0].title == "Main program")
    #expect(merged[0].start.timeIntervalSince1970 == 0 && merged[0].end.timeIntervalSince1970 == 600)
    let raw = try query.airings(channelIDs: [1], from: 450, to: 460)[1]!
    #expect(raw.count == 1 && raw[0].start.timeIntervalSince1970 == 400)
}

@Test func editsPreserveTheCurrentProgramAndItsWholeFillerBreak() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let store = ChannelStore(db: db)
    var p = ChannelProgramming(); p.filler.folder = "/media/Videos/Course"; p.filler.clips = 2
    let id = try store.create(ChannelDraft(name: "Break", entries: [.init(kind: .movie, refID: try itemID(db, "m1"))], programming: p), now: isoNow())
    try await services.playout.rebuild(channelID: id)
    let future = try #require(try db.query("SELECT * FROM airings WHERE channel_id = ? AND start > ? AND airing_kind = 'program' ORDER BY start LIMIT 1", id, Int(clock.now.timeIntervalSince1970)).first)
    clock.advance(Double(future.int("start")! + 1) - clock.now.timeIntervalSince1970)
    let group = try db.query("SELECT * FROM airings WHERE channel_id = ? AND guide_group = ? ORDER BY start", id, future.string("guide_group")!)
    #expect(group.count == 3 && group[1].string("airing_kind") == "filler")
    p.filler.clips = 1
    try db.run("UPDATE channels SET programming = ? WHERE id = ?", String(decoding: try JSONEncoder().encode(p), as: UTF8.self), id)
    try await services.playout.rebuild(channelID: id)
    let preserved = try db.query("SELECT * FROM airings WHERE channel_id = ? AND guide_group = ? ORDER BY start", id, future.string("guide_group")!)
    #expect(preserved.map { $0.int("id")! } == group.map { $0.int("id")! })
    let next = try db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? ORDER BY start LIMIT 3", id, group.last!.int("end")!)
    #expect(next.map { $0.string("airing_kind")! } == ["program", "filler", "program"])
}

@Test func cosmeticChannelSavesPreserveRandomStartPlayout() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let store = ChannelStore(db: db)
    let group = try store.createGroup(name: "Favorite movies")
    var programming = ChannelProgramming()
    programming.randomStart = true
    programming.filler.folder = "/media/Videos/Course"
    programming.filler.clips = 2
    let movie = try itemID(db, "m1")
    let episode = try itemID(db, "e1")
    let video = try itemID(db, "vr")
    let draft = ChannelDraft(name: "Film night", number: 101, entries: [
        .init(kind: .movie, refID: movie), .init(kind: .episode, refID: episode), .init(kind: .video, refID: video),
    ], programming: programming)
    let id = try store.create(draft, now: "test")
    try await services.playout.rebuild(channelID: id)
    let before = try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", id)
    let current = try #require(before.first { $0.string("airing_kind") == "program" && ($0.int("start") ?? 0) > Int(clock.now.timeIntervalSince1970) })
    let currentStart = try #require(current.int("start"))
    clock.advance(Double(currentStart + 1) - clock.now.timeIntervalSince1970)
    let committed = before.filter { $0.string("guide_group") == current.string("guide_group") }
    #expect(committed.map { $0.string("airing_kind") } == ["program", "filler", "filler"])
    let nextStart = try #require(committed.last?.int("end"))

    let encoder = JSONEncoder()
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        var edited = draft
        edited.name = "Weekend films"
        edited.number = 201
        edited.logoURL = "https://example.com/logo.png"
        edited.favorite = true
        edited.groupIDs = [group.id]
        try await client.execute(uri: "/api/channels/\(id)", method: .put, body: ByteBuffer(data: try encoder.encode(edited))) { response in
            #expect(response.status == .ok)
        }
        #expect(try store.draft(id: id) == edited)
        let after = try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", id)
        let sameRows = after.map { $0.int("id") } == before.map { $0.int("id") }
        let sameSchedule = after.map(PlayoutService.draft) == before.map(PlayoutService.draft)
        #expect(sameRows)
        #expect(sameSchedule)

        edited.entries = [.init(kind: .movie, refID: movie)]
        edited.programming.filler.clips = 1
        try await client.execute(uri: "/api/channels/\(id)", method: .put, body: ByteBuffer(data: try encoder.encode(edited))) { response in
            #expect(response.status == .ok)
        }
        let kept = try db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? AND start < ? ORDER BY start", id, currentStart, nextStart)
        #expect(kept.map { $0.int("id") } == committed.map { $0.int("id") })
        #expect(kept.map(PlayoutService.draft) == committed.map(PlayoutService.draft))
        let rebuilt = try db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? ORDER BY start LIMIT 3", id, nextStart)
        #expect(rebuilt.map { $0.string("airing_kind") } == ["program", "filler", "program"])
        #expect(rebuilt.first?.int("start") == nextStart)
        #expect(rebuilt.first?.int("item_id") == movie)
    }
}

@Test func datedOverridesValidateAndOldProgrammingStillDecodes() throws {
    #expect(try JSONDecoder().decode(ChannelProgramming.self, from: Data("{}".utf8)).overrides.isEmpty)
    for good in ["2026-10-25", "2028-02-29", "2026-11-01"] { #expect(ChannelProgramming.validDate(good)) }
    for bad in ["2026-2-01", "2026-02-29", "2026-11-31", "2026-00-01", "0000-01-01", "2026-10-25T00:00:00Z"] { #expect(!ChannelProgramming.validDate(bad)) }
    var p = ChannelProgramming(); p.mode = .programmed
    p.overrides = [DatedOverride(date: "2026-10-25", template: DayTemplate(id: "copy", slots: [slot()]))]
    try p.validate(entries: [], simpleOrder: .custom)
    #expect(try JSONDecoder().decode(ChannelProgramming.self, from: JSONEncoder().encode(p)) == p)
    p.overrides.append(p.overrides[0])
    #expect(throws: ChannelValidationError.self) { try p.validate(entries: [], simpleOrder: .custom) }
    p.overrides.removeLast(); p.overrides[0].template.slots[0].count = 51
    #expect(throws: ChannelValidationError.self) { try p.validate(entries: [], simpleOrder: .custom) }
    p.overrides[0].template.slots[0].count = 1
    p.overrides[0].template.slots[0].entry = ChannelEntry(kind: .movie, refID: 999)
    #expect(throws: ChannelValidationError.self) { try p.validate(entries: [], simpleOrder: .custom) }
}

@Test func datedOverrideWinsOnceAndRecurringCursorContinuesAfterward() {
    let regular = DayTemplate(id: "daily", slots: [slot()])
    var copy = regular; copy.match = .weekends // Copied recurrence conditions are ignored.
    var p = ChannelProgramming(); p.templates = [regular]
    p.overrides = [DatedOverride(date: "2026-10-20", template: copy)]
    var e = engine([], programs: [candidate(1), candidate(2), candidate(3)], config: p)
    e.sources["@date/2026-10-20/slot"] = [candidate(99)]
    let full = e.build(from: monday, until: monday + 3 * 86400, resume: nil)
    #expect(programs(full).map(\.itemID) == [1, 99, 2])
    let firstDay = e.build(from: monday, until: monday + 86400, resume: nil)
    let resumed = e.build(from: firstDay.last!.end, until: monday + 3 * 86400, resume: firstDay.last)
    #expect(firstDay + resumed == full)
    let cursor = try? JSONDecoder().decode(ScheduleEngine.State.self, from: Data(full.last!.cursor!.utf8))
    #expect(cursor?.positions["daily/slot"] == 2)
    #expect(cursor?.positions["@date/2026-10-20/slot"] == 1)
    e.config.overrides = []
    #expect(programs(e.build(from: monday, until: monday + 3 * 86400, resume: nil)).map(\.itemID) == [1, 2, 3])
}

@Test func overrideDateUsesServerCalendarAndExpiresAcrossDST() {
    var ny = utc; ny.timeZone = TimeZone(identifier: "America/New_York")!
    var s = slot(amount: .untilNext); s.trim = true
    for (month, day, hours) in [(3, 8, 23), (11, 1, 25)] {
        let date = ny.date(from: DateComponents(year: 2026, month: month, day: day))!
        let tomorrow = ny.date(byAdding: .day, value: 1, to: date)!
        let key = ChannelProgramming.dateKey(date, calendar: ny)
        var p = ChannelProgramming(); p.templates = [DayTemplate(id: "daily", slots: [s])]
        p.overrides = [DatedOverride(date: key, template: p.templates[0])]
        var e = engine([], programs: [candidate(1, 3600)], config: p, calendar: ny)
        e.sources["@date/\(key)/slot"] = [candidate(99, 3600)]
        let start = Int(date.timeIntervalSince1970), end = Int(tomorrow.timeIntervalSince1970)
        let built = e.build(from: start, until: end + 1, resume: nil)
        #expect(end - start == hours * 3600)
        #expect(built.filter { $0.start < end }.allSatisfy { $0.itemID == 99 })
        #expect(built.first(where: { $0.start >= end })?.itemID == 1)
        #expect(built.first?.start == start && built.contains { $0.end == end })
        // At 00:30 UTC, New York is still on the previous local calendar day.
        let nearUTC = utc.date(from: DateComponents(year: 2026, month: month, day: day + 1, minute: 30))!
        #expect(p.template(on: nearUTC, calendar: ny)?.id == "@date/" + key)
        #expect(p.template(on: tomorrow, calendar: ny)?.id == "daily")
    }
}

@Test func datedOverrideSourcesResolveAndRebuildPreservesCurrentAiring() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let movie = try itemID(db, "m1"), series = try itemID(db, "s1")
    let calendar = await services.playout.calendar
    let entries = [ChannelEntry(kind: .movie, refID: movie), ChannelEntry(kind: .series, refID: series)]
    var s = slot(amount: .untilNext); s.trim = true; s.entry = entries[0]
    var p = ChannelProgramming(); p.mode = .programmed; p.templates = [DayTemplate(id: "daily", slots: [s])]
    let store = ChannelStore(db: db)
    let id = try store.create(ChannelDraft(name: "Special day", entries: entries, programming: p), now: isoNow())
    try await services.playout.rebuild(channelID: id)
    let now = Int(clock.now.timeIntervalSince1970)
    let current = try #require(try db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ?", id, now, now).first)
    let key = ChannelProgramming.dateKey(clock.now, calendar: calendar)
    var special = s; special.entry = entries[1]; special.filler = .folder; special.fillerFolder = "/media/Videos/Course"
    p.overrides = [DatedOverride(date: key, template: DayTemplate(id: "same-id", name: "Special", slots: [special]))]
    let draft = ChannelDraft(name: "Special day", entries: entries, programming: p)
    try store.update(id: id, draft, now: isoNow())
    let e = try ScheduleEngine.load(channelID: id, draft: draft, db: db, calendar: calendar)
    #expect(e.sources["@date/\(key)/slot"]?.isEmpty == false)
    #expect(e.sources["@date/\(key)/slot"]?.allSatisfy { $0.itemID != movie } == true)
    #expect(e.folders["/media/Videos/Course"]?.isEmpty == false)
    try await services.playout.rebuild(channelID: id, resetStart: false)
    let preserved = try #require(try db.query("SELECT * FROM airings WHERE id = ?", current.int("id")!).first)
    #expect(preserved.int("start") == current.int("start") && preserved.int("end") == current.int("end"))
    #expect(preserved.int("item_id") == movie)
    let endOfDay = Int(calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: clock.now))!.timeIntervalSince1970)
    let future = try db.query("SELECT item_id FROM airings WHERE channel_id = ? AND start >= ? AND start < ? AND airing_kind = 'program'", id, current.int("end")!, endOfDay)
    #expect(!future.isEmpty && future.allSatisfy { $0.int("item_id") != movie })
    var removed = draft; removed.programming.overrides = []
    try store.update(id: id, removed, now: isoNow())
    try await services.playout.rebuild(channelID: id, resetStart: false)
    #expect(try db.query("SELECT item_id FROM airings WHERE channel_id = ? AND start >= ? AND airing_kind = 'program'", id, current.int("end")!).allSatisfy { $0.int("item_id") == movie })
}

@Test func futureOverridePreviewMatchesSavedGuideIncludingRecurringCursor() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let series = try itemID(db, "s1")
    let entries = [ChannelEntry(kind: .series, refID: series)]
    var s = slot(amount: .one); s.entry = entries[0]
    var p = ChannelProgramming(); p.mode = .programmed; p.randomStart = true
    p.templates = [DayTemplate(id: "daily", slots: [s])]
    let store = ChannelStore(db: db)
    let id = try store.create(ChannelDraft(name: "Preview dates", entries: entries, programming: p), now: isoNow())
    try await services.playout.rebuild(channelID: id)
    let calendar = await services.playout.calendar
    let date = calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: clock.now))!
    let after = calendar.date(byAdding: .day, value: 1, to: date)!
    p.overrides = [DatedOverride(date: ChannelProgramming.dateKey(date, calendar: calendar), template: DayTemplate(id: "copy", slots: [s]))]
    let preview = try await services.playout.preview(channelID: id, mode: .custom, entries: entries, programming: p, date: date, count: 100)
    let nextDayPreview = try await services.playout.preview(channelID: id, mode: .custom, entries: entries, programming: p, date: after, count: 100)
    try store.update(id: id, ChannelDraft(name: "Preview dates", entries: entries, programming: p), now: isoNow())
    try await services.playout.rebuild(channelID: id, resetStart: false)
    for (day, expected) in [(date, preview), (after, nextDayPreview)] {
        let from = Int(day.timeIntervalSince1970), to = Int(calendar.date(byAdding: .day, value: 1, to: day)!.timeIntervalSince1970)
        let actual = try db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start", id, from, to).map(PlayoutService.draft)
        #expect(actual == expected)
    }
}

@Test func datedOverrideRoutesPersistValidateAndRemoveWithoutResettingProgress() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let calendar = await services.playout.calendar
    let entries = [ChannelEntry(kind: .series, refID: try itemID(db, "s1"))]
    var s = slot(amount: .one); s.entry = entries[0]
    var p = ChannelProgramming(); p.mode = .programmed; p.randomStart = true
    p.templates = [DayTemplate(id: "daily", slots: [s])]
    let store = ChannelStore(db: db)
    var draft = ChannelDraft(name: "Route overrides", entries: entries, programming: p)
    let id = try store.create(draft, now: isoNow())
    try await services.playout.rebuild(channelID: id)
    let tomorrow = calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: clock.now))!
    let after = calendar.date(byAdding: .day, value: 1, to: tomorrow)!
    draft.programming.overrides = [DatedOverride(date: ChannelProgramming.dateKey(tomorrow, calendar: calendar), template: p.templates[0])]
    let expected = try await services.playout.preview(channelID: id, mode: .custom, entries: entries, programming: draft.programming, date: after, count: 100)
    try await Application(router: makeRouter(services: services)).test(.router) { [draft] client in
        let body = try JSONEncoder().encode(draft)
        try await client.execute(uri: "/api/channels/\(id)", method: .put, body: ByteBuffer(bytes: body)) { response in
            #expect(response.status == .ok)
        }
        #expect(try store.draft(id: id)?.programming.overrides == draft.programming.overrides)
        let from = Int(after.timeIntervalSince1970), to = Int(calendar.date(byAdding: .day, value: 1, to: after)!.timeIntervalSince1970)
        let actual = try db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start", id, from, to).map(PlayoutService.draft)
        #expect(actual == expected)
        var duplicate = draft; duplicate.programming.overrides += duplicate.programming.overrides
        try await client.execute(uri: "/api/channels/\(id)", method: .put, body: ByteBuffer(bytes: try JSONEncoder().encode(duplicate))) { response in
            #expect(response.status == .badRequest)
        }
        #expect(try store.draft(id: id)?.programming.overrides.count == 1)
        try await client.execute(uri: "/api/channels/preview", method: .post,
                                 body: ByteBuffer(string: #"{"id":\#(id),"orderMode":"custom","entries":[],"date":"2026-02-30"}"#)) { response in
            #expect(response.status == .badRequest)
        }
        var removed = draft; removed.programming.overrides = []
        try await client.execute(uri: "/api/channels/\(id)", method: .put, body: ByteBuffer(bytes: try JSONEncoder().encode(removed))) { response in
            #expect(response.status == .ok)
        }
        #expect(try store.draft(id: id)?.programming.overrides.isEmpty == true)
    }
}

@Test func randomStartOverrideForecastIsIndependentOfDayChunking() {
    var p = ChannelProgramming(); p.randomStart = true
    p.templates = [DayTemplate(id: "daily", slots: [slot()])]
    p.overrides = [DatedOverride(date: "2026-10-20", template: p.templates[0])]
    var e = engine([], programs: (1...50).map { candidate($0) }, config: p)
    e.sources["@date/2026-10-20/slot"] = (101...150).map { candidate($0) }
    let whole = e.build(from: monday, until: monday + 3 * 86400, resume: nil)
    var chunks: [AiringDraft] = []
    for day in 0..<3 {
        chunks += e.build(from: chunks.last?.end ?? monday, until: monday + (day + 1) * 86400, resume: chunks.last)
    }
    #expect(chunks == whole)
}

@Test func sixAMDayPlanLeavesMidnightOffAir() {
    let s = slot(amount: .untilNext, minute: 360)
    let airings = engine([s], programs: [candidate(1)]).build(from: monday, until: monday + 7 * 3600, resume: nil)
    #expect(airings.first?.airingKind == "offAir")
    #expect(airings.first?.start == monday && airings.first?.end == monday + 6 * 3600)
}
