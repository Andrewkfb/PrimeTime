import Foundation

/// Resolves the same queue regardless of which Library screen launched playback.
public struct OnDemandPlaybackPlan: Sendable {
    public var first: OnDemandItem
    public var remaining: [OnDemandItem]
    public var autoPlay: AppleTVSettings.AutoPlay

    public init?(context: OnDemandDetail, parent: OnDemandDetail?, settings: AppleTVSettings,
                 shuffled: Bool = false, shuffle: ([OnDemandItem]) -> [OnDemandItem] = { $0.shuffled() }) {
        let selected = context.item
        let container = !Self.isMedia(selected)
        let parent = parent.flatMap { detail in
            detail.children.contains { $0.id == selected.id && $0.kind == selected.kind } ? detail : nil
        }
        let owner = container ? context : parent
        let collection = owner.map { ["primeCollection", "jellyfinCollection"].contains($0.item.kind) } ?? false
        let browseOnly = collection && owner?.nextItemID == nil
        // Browsing a collection must not silently adopt the episode's natural sequence.
        var items = container ? context.children : (parent?.children ?? context.siblings ?? [selected])
        items = items.filter { $0.playable && Self.isMedia($0) }
        if browseOnly && !shuffled {
            guard !container else { return nil }
            items = [selected].filter(\.playable)
        } else if !shuffled && !collection && ["series", "episode"].contains(selected.kind) {
            let season = container ? items.first(where: { $0.id == context.nextItemID })?.seasonNumber ?? items.first?.seasonNumber : selected.seasonNumber
            items = items.filter { $0.seasonNumber == season }
        }
        var seen = Set<String>()
        items = items.filter { seen.insert("\($0.kind):\($0.id)").inserted }
        if shuffled { items = shuffle(items) }
        let first: OnDemandItem?
        if shuffled { first = items.first }
        else if container { first = items.first(where: { $0.id == context.nextItemID }) ?? items.first }
        else { first = selected.playable ? selected : nil }
        guard let first else { return nil }
        self.first = first
        remaining = Array(items.drop(while: { $0.id != first.id || $0.kind != first.kind }).dropFirst())
        autoPlay = owner?.autoPlay ?? context.autoPlay ?? settings.autoPlay
    }

    private static func isMedia(_ item: OnDemandItem) -> Bool {
        ["movie", "episode", "video"].contains(item.kind)
    }
}
