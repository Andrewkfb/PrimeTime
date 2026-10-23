import Foundation
import PrimeTimeCore
import Testing

private let t0 = Date(timeIntervalSince1970: 1_800_000_000) // a half hour: 1_800_000_000 % 1800 == 0

private func airing(_ id: Int, _ startMinutes: Double, _ endMinutes: Double, channel: Int = 1) -> Airing {
    Airing(id: id, channelID: channel, start: t0.addingTimeInterval(startMinutes * 60),
           end: t0.addingTimeInterval(endMinutes * 60), itemID: id, kind: "movie", title: "Item \(id)")
}

private func channel(_ number: Int, _ name: String = "") -> ChannelSummary {
    ChannelSummary(id: number, number: number, name: name.isEmpty ? "Ch \(number)" : name, logoURL: "", favorite: false,
                   groupIDs: [], orderMode: .custom, entryCount: 1)
}

@Test func airingCutsAndLoopsMapScheduleTimeToMediaTime() throws {
    var item = airing(10, 0, 10)
    item.inPoint = 12; item.outPoint = 42
    #expect(item.mediaOffset(at: t0.addingTimeInterval(5)) == 17)
    item.loop = true; item.airingKind = "fallback"
    #expect(item.mediaOffset(at: t0.addingTimeInterval(65)) == 17)
    var tracker = WatchedTracker()
    tracker.began(item, at: t0); tracker.startedOver(item)
    let fallbackWatched = tracker.finished(item)
    #expect(!fallbackWatched)
    item.loop = false; item.airingKind = "program"
    tracker.began(item, at: t0)
    let trimmedWatched = tracker.finished(item)
    #expect(!trimmedWatched) // a trimmed program must not mark the full movie watched
    item.inPoint = 0; item.outPoint = nil
    tracker.began(item, at: t0)
    let fullWatched = tracker.finished(item)
    #expect(fullWatched)
    let data = try JSONEncoder().encode(item)
    #expect(try JSONDecoder().decode(Airing.self, from: data) == item)
}

@Test func channelUpAndDownWrapWithinTheFilter() {
    let numbers = [105, 101, 120]
    #expect(ChannelNavigation.step(from: 101, direction: 1, in: numbers) == 105)
    #expect(ChannelNavigation.step(from: 120, direction: 1, in: numbers) == 101)
    #expect(ChannelNavigation.step(from: 101, direction: -1, in: numbers) == 120)
    // Outside the filter: the nearest number in that direction, wrapping past the ends.
    #expect(ChannelNavigation.step(from: 110, direction: 1, in: numbers) == 120)
    #expect(ChannelNavigation.step(from: 110, direction: -1, in: numbers) == 105)
    #expect(ChannelNavigation.step(from: 130, direction: 1, in: numbers) == 101)
    #expect(ChannelNavigation.step(from: 100, direction: -1, in: numbers) == 120)
    #expect(ChannelNavigation.step(from: 101, direction: 1, in: []) == nil)
}

@Test func numberEntryMatchesChannelsAndStopsAtThreeDigits() {
    let channels = [channel(7, "Seven"), channel(101, "Movies"), channel(110, "Sitcoms")]
    var entry = ChannelNumberEntry()
    #expect(entry.match(in: channels) == .empty)
    var complete = entry.type(1)
    #expect(!complete)
    #expect(entry.match(in: channels) == .partial)
    complete = entry.type(0)
    #expect(!complete)
    #expect(entry.match(in: channels) == .partial)
    complete = entry.type(1)
    #expect(complete)
    #expect(entry.match(in: channels) == .channel(channels[1]))
    complete = entry.type(5) // full: ignored
    #expect(complete)
    #expect(entry.digits == "101")
    entry.deleteLast()
    entry.deleteLast()
    entry.type(9)
    #expect(entry.match(in: channels) == .none)
    entry.clear()
    entry.type(0)
    entry.type(7)
    #expect(entry.number == nil) // "07" isn't channel 7
    #expect(entry.match(in: channels) == .none)
}

@Test func watchedNeedsTheStartAndTheEnd() {
    var tracker = WatchedTracker()
    let early = airing(1, 0, 30), late = airing(2, 30, 60), restarted = airing(3, 60, 90)
    tracker.began(early, at: early.start.addingTimeInterval(59))
    tracker.began(late, at: late.start.addingTimeInterval(61))
    #expect(tracker.isWatchingFromStart(early))
    #expect(!tracker.isWatchingFromStart(late))
    let first = tracker.finished(early), second = tracker.finished(early), partial = tracker.finished(late)
    #expect(first && !second && !partial) // reported once; partial viewing reports nothing
    tracker.began(restarted, at: restarted.start.addingTimeInterval(600))
    tracker.startedOver(restarted)
    tracker.reset() // tuned away
    let afterReset = tracker.finished(restarted)
    #expect(!afterReset)
}

@Test func timelineFindsAiringsAndMergesFetches() {
    var timeline = ChannelTimeline([airing(2, 30, 60), airing(1, 0, 30)])
    timeline.merge([airing(3, 60, 90), airing(2, 30, 60)])
    #expect(timeline.airings.map(\.id) == [1, 2, 3])
    #expect(timeline.airing(at: t0.addingTimeInterval(30 * 60))?.id == 2) // the end is exclusive
    #expect(timeline.airing(at: t0.addingTimeInterval(-1)) == nil)
    #expect(timeline.next(after: airing(1, 0, 30))?.id == 2)
    #expect(timeline.previous(before: airing(2, 30, 60))?.id == 1)
    #expect(timeline.upcoming(from: t0.addingTimeInterval(-600))?.id == 1)
}

@Test func guideCursorPagesAndKeepsTheFocusTime() {
    // Now is 10 minutes past the half hour. Row 0: a 20-minute show then a 2-hour movie, then shorts.
    let now = t0.addingTimeInterval(10 * 60)
    let row0 = [airing(1, -15, 20), airing(2, 20, 140), airing(3, 140, 170), airing(4, 170, 200)]
    let row1 = [airing(11, -30, 45), airing(12, 45, 75), airing(13, 75, 105)]
    var cursor = GuideCursor(now: now, windowMinutes: 150)
    #expect(cursor.windowStart == t0)
    #expect(cursor.focused(in: row0)?.id == 1)

    // Left from the program on now goes to the channel column, and right comes back.
    cursor.moveLeft(in: row0, now: now)
    #expect(cursor.zone == .channels)
    cursor.moveRight(in: row0)
    #expect(cursor.zone == .programs && cursor.focused(in: row0)?.id == 1)

    // Right to the movie, then down: the focus time (the movie's start, +20 min) picks row 1's program.
    cursor.moveRight(in: row0)
    #expect(cursor.focused(in: row0)?.id == 2 && cursor.windowStart == t0)
    var moved = cursor.moveRow(by: 1, rowCount: 2)
    #expect(moved)
    #expect(cursor.focused(in: row1)?.id == 11)
    moved = cursor.moveRow(by: -1, rowCount: 2)
    #expect(moved)
    #expect(cursor.focused(in: row0)?.id == 2)

    // Right to 140 min: it starts in the window's last half hour (120–150), so the window pages forward.
    cursor.moveRight(in: row0)
    #expect(cursor.focused(in: row0)?.id == 3)
    #expect(cursor.windowStart == t0.addingTimeInterval(30 * 60))
    // Left back to the movie, which started before the window: page back, but never before now's half hour.
    cursor.moveLeft(in: row0, now: now)
    #expect(cursor.focused(in: row0)?.id == 2 && cursor.windowStart == t0)

    // The horizon stops paging.
    cursor.moveRight(in: row0)
    cursor.moveRight(in: row0, horizon: t0.addingTimeInterval(170 * 60))
    #expect(cursor.focused(in: row0)?.id == 3)

    // Up from the top row leaves the grid.
    moved = cursor.moveRow(by: -1, rowCount: 2)
    #expect(!moved)
}

@Test func guideCellsAreClippedToTheWindow() {
    let now = t0.addingTimeInterval(15 * 60)
    let cursor = GuideCursor(now: now, windowMinutes: 120)
    let cells = cursor.cells(for: [airing(1, -60, 30), airing(2, 30, 150), airing(3, 150, 180)], now: now)
    #expect(cells.map(\.airing.id) == [1, 2])
    #expect(cells[0].continues && cells[0].x == 0 && cells[0].width == 0.25)
    #expect(cells[0].isOnNow && abs(cells[0].progress - 75.0 / 90.0) < 0.0001)
    #expect(cells[1].x == 0.25 && cells[1].width == 0.75 && !cells[1].continues)
    #expect(cursor.rulerMarks.count == 4)
}
