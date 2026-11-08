import PrimeTimeCore
import Testing

private func episode(_ id: Int, season: Int = 1) -> OnDemandItem {
    OnDemandItem(id: id, kind: "episode", title: "Episode \(id)", seasonNumber: season)
}
private func detail(_ item: OnDemandItem, children: [OnDemandItem] = [], next: Int? = nil,
                    siblings: [OnDemandItem]? = nil, autoPlay: AppleTVSettings.AutoPlay? = nil) -> OnDemandDetail {
    OnDemandDetail(item: item, overview: nil, streamURL: nil, children: children, similar: [], channels: [], nextItemID: next, numberedCourse: false, autoPlay: autoPlay, siblings: siblings)
}

@Test func directItemsAndParentEntryPointsProduceTheSameSeasonQueue() throws {
    let items = [episode(1), episode(2), episode(3, season: 2)]
    let show = detail(.init(id: 10, kind: "series", title: "Show"), children: items, next: 1)
    for parent in [nil, show] {
        let plan = try #require(OnDemandPlaybackPlan(context: detail(items[0], siblings: items), parent: parent, settings: .init()))
        #expect(plan.first.id == 1 && plan.remaining.map(\.id) == [2])
    }
    let fromShow = try #require(OnDemandPlaybackPlan(context: show, parent: nil, settings: .init()))
    #expect(fromShow.remaining.map(\.id) == [2])
    let videos = (1...3).map { OnDemandItem(id: $0, kind: "video", title: "Video") }
    let fromVideo = try #require(OnDemandPlaybackPlan(context: detail(videos[0], siblings: videos), parent: nil, settings: .init()))
    #expect(fromVideo.remaining.map(\.id) == [2, 3])
}

@Test func shuffledContainersKeepTheEntirePermutationIncludingAcrossSeasons() throws {
    var blocked = episode(4); blocked.playable = false
    let items = [episode(1), episode(2), episode(3, season: 2), blocked]
    for kind in ["series", "videoGroup", "primeCollection"] {
        let context = detail(.init(id: 10, kind: kind, title: "Container"), children: items + [items[0]], next: 1)
        let plan = try #require(OnDemandPlaybackPlan(context: context, parent: nil, settings: .init(), shuffled: true, shuffle: { $0.reversed() }))
        #expect(plan.first.id == 3)
        #expect(plan.remaining.map(\.id) == [2, 1])
        #expect(Set(([plan.first] + plan.remaining).map(\.id)) == [1, 2, 3])
    }
}

@Test func collectionOrderAndPolicyOverrideNaturalEpisodeContinuation() throws {
    let items = [episode(1), episode(3, season: 2), episode(2)]
    let ordered = detail(.init(id: 10, kind: "primeCollection", title: "Collection"), children: items, next: 1, autoPlay: .prompt)
    let context = detail(items[0], siblings: [items[0], items[2]])
    let plan = try #require(OnDemandPlaybackPlan(context: context, parent: ordered, settings: .init()))
    #expect(plan.remaining.map(\.id) == [3, 2] && plan.autoPlay == .prompt)
    var browse = ordered; browse.nextItemID = nil; browse.autoPlay = nil
    #expect(OnDemandPlaybackPlan(context: browse, parent: nil, settings: .init()) == nil)
    let single = try #require(OnDemandPlaybackPlan(context: context, parent: browse, settings: .init()))
    #expect(single.remaining.isEmpty)
    let shuffled = try #require(OnDemandPlaybackPlan(context: browse, parent: nil, settings: .init(), shuffled: true, shuffle: { $0.reversed() }))
    #expect([shuffled.first.id] + shuffled.remaining.map(\.id) == [2, 3, 1])
    var settings = AppleTVSettings(); settings.autoPlay = .off
    #expect(OnDemandPlaybackPlan(context: context, parent: nil, settings: settings)?.autoPlay == .off)
}
