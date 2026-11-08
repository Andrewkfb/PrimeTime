import Foundation
import PrimeTimeCore
import Testing

private let start = Date(timeIntervalSince1970: 1_800_000_000)

private func program(_ id: Int = 1, from: Double = 0, to: Double = 120) -> Airing {
    Airing(id: id, channelID: 1, start: start.addingTimeInterval(from), end: start.addingTimeInterval(to),
           itemID: id, kind: "movie", title: "Program \(id)", streamURL: "https://media.invalid/\(id).mp4")
}

@Test func delayedQueueExhaustionKeepsTheBoundaryInsteadOfJumpingToLive() {
    let airing = program()
    let now = airing.end.addingTimeInterval(300)
    #expect(LivePlaybackRules.boundaryTarget(after: airing, position: airing.end, paused: false, now: now) == airing.end)
    #expect(LivePlaybackRules.boundaryTarget(after: airing, position: airing.end, paused: true, now: airing.end) == airing.end)
    #expect(LivePlaybackRules.boundaryTarget(after: airing, position: airing.end, paused: false, now: airing.end) == nil)
    // An unexpectedly short media file must not put the viewer ahead of live.
    #expect(LivePlaybackRules.boundaryTarget(after: airing, position: airing.start, paused: true, now: airing.start.addingTimeInterval(20)) == airing.start.addingTimeInterval(20))
    // The gap uses the same pausable schedule clock as looping filler.
    var gap = LoopPlaybackClock(position: airing.end, now: now)
    gap.pause(at: now.addingTimeInterval(5))
    #expect(gap.position(at: now.addingTimeInterval(600)) == airing.end.addingTimeInterval(5))
    gap.resume(at: now.addingTimeInterval(600))
    #expect(gap.position(at: now.addingTimeInterval(625)) == airing.end.addingTimeInterval(30))
    #expect(LivePlaybackRules.availabilityRetrySeconds <= 10)
}

@Test func tuneInMeasuresTheOffsetAfterLoadingAndRejectsExpiredAirings() {
    let airing = program()
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start.addingTimeInterval(25)) == 25)
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start.addingTimeInterval(119.5)) == 119.5)
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: airing.end) == nil)
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: airing.start.addingTimeInterval(-1)) == nil)
    let timeline = ChannelTimeline([airing, program(2, from: 120, to: 240)])
    let afterLoad = start.addingTimeInterval(125)
    #expect(timeline.airing(at: afterLoad)?.id == 2)
    #expect(LivePlaybackRules.tuneInOffset(for: timeline.airing(at: afterLoad)!, at: afterLoad) == 5)
}

@Test func trimmedAndLoopingTuneInUseSourceCoordinates() {
    var airing = program()
    airing.inPoint = 10; airing.outPoint = 40
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start.addingTimeInterval(25)) == 35)
    #expect(LivePlaybackRules.position(for: airing, mediaSeconds: 35) == start.addingTimeInterval(25))
    airing.loop = true; airing.airingKind = "fallback"
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start.addingTimeInterval(65)) == 15)
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: airing.end) == nil)
    airing.airingKind = "live"
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start) == nil)
    airing.airingKind = "offAir"
    #expect(LivePlaybackRules.tuneInOffset(for: airing, at: start) == nil)
}

@Test func returnToLiveUsesTheCurrentClockAndClampsRewind() {
    let now = start.addingTimeInterval(90)
    let earliest = start.addingTimeInterval(10)
    let rewind = LivePlaybackRules.seekTarget(requested: start, earliest: earliest, now: now)
    #expect(rewind.date == earliest && !rewind.isLive)
    let behind = LivePlaybackRules.seekTarget(requested: now.addingTimeInterval(-3.01), earliest: earliest, now: now)
    #expect(!behind.isLive)
    for requested in [now.addingTimeInterval(-3), now, now.addingTimeInterval(100)] {
        let target = LivePlaybackRules.seekTarget(requested: requested, earliest: earliest, now: now)
        #expect(target.date == now && target.isLive)
        #expect(LivePlaybackRules.tuneInOffset(for: program(), at: target.date) == 90)
    }
}

@Test func invalidMediaTimesDoNotReplaceTheSchedulePosition() {
    #expect(LivePlaybackRules.position(for: program(), mediaSeconds: .nan) == nil)
    #expect(LivePlaybackRules.position(for: program(), mediaSeconds: .infinity) == nil)
    #expect(LivePlaybackRules.position(for: program(), mediaSeconds: -.infinity) == nil)
}

@Test func outPointCompletionRepeatsFallbackOnlyUntilItsScheduledCut() {
    var airing = program()
    airing.inPoint = 10; airing.outPoint = 40; airing.loop = true; airing.airingKind = "fallback"
    for seconds in [30.0, 60, 90, 119.9] {
        #expect(LivePlaybackRules.endAction(for: airing, at: start.addingTimeInterval(seconds)) == .repeatFrom(10))
    }
    #expect(LivePlaybackRules.endAction(for: airing, at: airing.end) == .advance)
    #expect(LivePlaybackRules.endAction(for: airing, at: airing.end.addingTimeInterval(1)) == .advance)
    airing.loop = false; airing.airingKind = "program"
    #expect(LivePlaybackRules.endAction(for: airing, at: start.addingTimeInterval(30)) == .advance)
}

@Test func fallbackClockSpansMultipleLoopsAndFreezesDuringPause() {
    var clock = LoopPlaybackClock(position: start.addingTimeInterval(65), now: start)
    #expect(clock.position(at: start.addingTimeInterval(5)) == start.addingTimeInterval(70))
    clock.pause(at: start.addingTimeInterval(5))
    #expect(clock.position(at: start.addingTimeInterval(100)) == start.addingTimeInterval(70))
    clock.pause(at: start.addingTimeInterval(100)) // repeated pause doesn't advance it
    clock.resume(at: start.addingTimeInterval(105))
    clock.resume(at: start.addingTimeInterval(106)) // repeated resume doesn't reset the anchor
    #expect(clock.position(at: start.addingTimeInterval(155)) == start.addingTimeInterval(120))
    // The schedule end, rather than a media-file wrap, triggers the final cut.
    #expect(clock.position(at: start.addingTimeInterval(155)) >= program().end)
}

@Test func queueKeepsExactlyOneContiguousSuccessorPrepared() {
    let first = program(), next = program(2, from: 120, to: 240)
    let timeline = ChannelTimeline([first, next])
    #expect(LivePlaybackRules.queueAction(timeline: timeline, after: first, queuedCount: 1, preparingNext: false) == .append(next))
    #expect(LivePlaybackRules.queueAction(timeline: timeline, after: first, queuedCount: 2, preparingNext: false) == .wait)
    #expect(LivePlaybackRules.queueAction(timeline: timeline, after: first, queuedCount: 1, preparingNext: true) == .wait)
    #expect(LivePlaybackRules.queueAction(timeline: timeline, after: first, queuedCount: 0, preparingNext: false) == .wait)
    #expect(LivePlaybackRules.queueAction(timeline: timeline, after: next, queuedCount: 1, preparingNext: false) == .extendTimeline)
}

@Test func queueWaitsForGapsSlatesAndFreshLiveURLs() {
    let first = program()
    var next = program(2, from: 120, to: 240)
    for kind in ["offAir", "live"] {
        next.airingKind = kind
        #expect(LivePlaybackRules.queueAction(timeline: ChannelTimeline([first, next]), after: first,
                                              queuedCount: 1, preparingNext: false) == .wait)
        #expect(LivePlaybackRules.queueAction(timeline: ChannelTimeline([next]), after: next,
                                              queuedCount: 1, preparingNext: false) == .wait)
    }
    next.airingKind = "program"; next.start = start.addingTimeInterval(130)
    #expect(LivePlaybackRules.queueAction(timeline: ChannelTimeline([first, next]), after: first,
                                          queuedCount: 1, preparingNext: false) == .wait)
    next.start = first.end; next.streamURL = nil
    #expect(LivePlaybackRules.queueAction(timeline: ChannelTimeline([first, next]), after: first,
                                          queuedCount: 1, preparingNext: false) == .wait)
}

@Test func watchedWindowIncludesSixtySecondsAndStartOverButExcludesCutsAndFiller() {
    var tracker = WatchedTracker()
    let full = program()
    tracker.began(full, at: start.addingTimeInterval(60))
    let fromWindow = tracker.finished(full)
    #expect(fromWindow)
    tracker.began(full, at: start.addingTimeInterval(60.01))
    let late = tracker.finished(full)
    #expect(!late)
    tracker.startedOver(full)
    let restarted = tracker.finished(full), duplicate = tracker.finished(full)
    #expect(restarted && !duplicate)
    var cut = program(2)
    cut.outPoint = 60
    var filler = program(3)
    filler.airingKind = "filler"
    for airing in [cut, filler] {
        tracker.began(airing, at: start)
        tracker.startedOver(airing)
        let excluded = tracker.finished(airing)
        #expect(!excluded)
    }
    tracker.began(full, at: start)
    tracker.reset()
    let afterReset = tracker.finished(full)
    #expect(!afterReset)
}
