import Foundation
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private func timelineCalendar(_ zone: String = "UTC") -> Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: zone)!
    return calendar
}

@Test func timelineSlotProvenanceDoesNotChangePlayoutAndIncludesFillerAndCuts() {
    let calendar = timelineCalendar()
    let start = Int(calendar.date(from: DateComponents(year: 2026, month: 11, day: 17))!.timeIntervalSince1970)
    var slot = ProgramSlot(); slot.id = "slot"; slot.startMinute = 60; slot.amount = .duration
    slot.minutes = 15; slot.trim = true; slot.filler = .none
    var programming = ChannelProgramming(); programming.mode = .programmed
    programming.templates = [DayTemplate(id: "day", slots: [slot])]
    let item = ProgramCandidate(itemID: 1, duration: 1800, showKey: "one", season: nil, episode: nil, release: "2000")
    let engine = ScheduleEngine(channelID: 1, config: programming, simpleOrder: .custom,
        programs: [item], sources: ["day/slot": [item]], folders: [:], calendar: calendar)
    let rows = engine.build(from: start, until: start + 86400, resume: nil)
    #expect(rows.map(\.airingKind) == ["offAir", "program", "offAir"])
    #expect(rows[0].sourceSlotID == nil && rows[2].sourceSlotID == nil)
    #expect(rows[1].sourceSlotID == "slot" && rows[1].sourceTemplateID == "day")
    #expect(rows[1].start == start + 3600 && rows[1].end == start + 4500 && rows[1].outPoint == 900)
    #expect(zip(rows, rows.dropFirst()).allSatisfy { $0.end == $1.start })
    // Provenance never enters the persisted scheduling cursor.
    #expect(rows.allSatisfy { !($0.cursor ?? "").contains("sourceSlotID") })
}

@Test func timelineUsesLocalDayAcrossDSTAndIncludesMoreThanThirtyBlocks() async throws {
    let (db, _, _, _) = try await playoutFixture()
    let calendar = timelineCalendar("America/New_York")
    let clock = calendar.date(from: DateComponents(year: 2026, month: 10, day: 30, hour: 12))!
    let playout = PlayoutService(db: db, calendar: calendar, now: { clock })
    let id = try itemID(db, "m1")
    // Tiny fixtures exercise the day preview cap; real files are never requested.
    try db.run("UPDATE items SET runtime_ticks = ? WHERE id = ?", 60 * 10_000_000, id)
    let request = PreviewRequest(orderMode: .custom, entries: [.init(kind: .movie, refID: id)], date: "2026-11-01")
    let result = try await playout.timeline(request)
    #expect(result.dayEnd.timeIntervalSince(result.dayStart) == 25 * 3600)
    #expect(result.blocks.count == 1500)
    #expect(!result.truncated && !result.historical)
    #expect(result.coveredFrom == result.dayStart && result.coveredThrough == result.dayEnd)
    #expect(result.blocks.allSatisfy { $0.slotID == nil && !$0.preserved })
    #expect(try db.query("SELECT COUNT(*) AS n FROM airings").first?.int("n") == 0)
    let springClock = calendar.date(from: DateComponents(year: 2026, month: 3, day: 1))!
    let spring = PlayoutService(db: db, calendar: calendar, now: { springClock })
    var springRequest = request; springRequest.date = "2026-03-08"
    let springDay = try await spring.timeline(springRequest)
    #expect(springDay.dayEnd.timeIntervalSince(springDay.dayStart) == 23 * 3600)
    #expect(springDay.blocks.count == 1380)
}

@Test func timelineMarksTruncationAndPreservesCurrentAiringAndRejectsInvalidDates() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let item = try itemID(db, "m1")
    let id = try ChannelStore(db: db).create(ChannelDraft(name: "Timeline", entries: [.init(kind: .movie, refID: item)]), now: "test")
    try await services.playout.rebuild(channelID: id)
    let before = try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", id)
    let request = PreviewRequest(id: id, orderMode: .custom, entries: [.init(kind: .movie, refID: item)])
    let current = try await services.playout.timeline(request)
    #expect(current.blocks.first?.preserved == true)
    #expect(current.coveredFrom > current.dayStart)
    #expect(try db.query("SELECT COUNT(*) AS n FROM airings WHERE channel_id = ?", id).first?.int("n") == before.count)
    try db.run("UPDATE items SET runtime_ticks = ? WHERE id = ?", 10 * 10_000_000, item)
    var dense = request; dense.id = nil; dense.date = "2027-01-16"
    let result = try await services.playout.timeline(dense)
    #expect(result.truncated && result.blocks.count == 2000 && result.coveredThrough < result.dayEnd)
    var bad = request; bad.date = "2026-02-30"
    await #expect(throws: ChannelValidationError.self) { try await services.playout.timeline(bad) }
    var far = request; far.date = "2035-01-01"
    await #expect(throws: ChannelValidationError.self) { try await services.playout.timeline(far) }
}

@Test func timelineRouteReturnsOnlyAdminForecastFieldsAndValidatesInput() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let item = try itemID(db, "m1")
    let timeZone = await services.playout.calendar.timeZone.identifier
    let decoder = JSONDecoder(); decoder.dateDecodingStrategy = .iso8601
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/channels/timeline", method: .post,
            body: ByteBuffer(string: #"{"orderMode":"custom","entries":[{"kind":"movie","refID":\#(item)}]}"#)) { response in
            #expect(response.status == .ok)
            let result = try decoder.decode(ScheduleTimeline.self, from: Data(response.body.readableBytesView))
            #expect(!result.blocks.isEmpty)
            #expect(result.blocks.first?.itemID == item && result.blocks.first?.mediaKind == "movie")
            #expect(result.timeZone == timeZone)
            let json = String(buffer: response.body)
            #expect(!json.contains("streamURL") && !json.contains("cursor") && !json.contains("token"))
        }
        try await client.execute(uri: "/api/guide?includeTimeZone=1", method: .get) { response in
            #expect(response.status == .ok)
            let guide = try decoder.decode(GuideResponse.self, from: Data(response.body.readableBytesView))
            #expect(guide.timeZone == timeZone)
        }
        try await client.execute(uri: "/api/channels/timeline", method: .post,
            body: ByteBuffer(string: #"{"orderMode":"custom","entries":[],"date":"bad"}"#)) { response in
            #expect(response.status == .badRequest)
        }
    }
}
