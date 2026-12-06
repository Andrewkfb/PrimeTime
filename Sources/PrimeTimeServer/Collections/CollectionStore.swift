import Foundation
import Hummingbird
import PrimeTimeCore

// PrimeTime collections: one feature for shelves, play-in-order lists and rule-based sets. Entries point at
// PrimeTime's cache IDs (which keep the provider ID and path), like channel entries.

enum CollectionSort: String, Codable, Sendable, CaseIterable {
    /// `watched` (Date Watched) is retired: it still decodes so saved collections keep their captured order.
    case custom, alpha, release, added, updated, watched, favorited, rating, duration
}

struct CollectionEntry: Codable, Sendable, Equatable, Hashable {
    /// movie, series, episode, video or videoGroup
    var kind: EntryKind
    var refID: Int
}

/// The body of a collection create or save.
struct CollectionDraft: Codable, Sendable, Equatable {
    var title: String
    var sortName: String?
    var entries: [CollectionEntry] = []
    var rule: SmartRule?
    var ruleTypes: [RuleItemType] = RuleItemType.collectionDefault
    var sortBy: CollectionSort = .custom
    /// forward or reverse
    var direction: String = "forward"
    /// order (Play in order) or browse
    var playback: String = "browse"
    /// default, next, prompt or off
    var autoplay: String = "default"
    var inMovies: Bool = false
    var imageURL: String?
    /// Attached when the saved collection uses a retired filter or sort; never encoded.
    var legacy: LegacyResult?

    enum CodingKeys: String, CodingKey {
        case title, sortName, entries, rule, ruleTypes, sortBy, direction, playback, autoplay, inMovies, imageURL
    }

    init(title: String) { self.title = title }

    /// watchedFilter and/or dateWatchedSort; empty for a supported configuration.
    var retiredReasons: [String] {
        var reasons: [String] = []
        if rule.map(RuleExpression.usesRetiredTerms) == true { reasons.append(RetiredRules.watchedFilter) }
        if sortBy == .watched { reasons.append(RetiredRules.dateWatchedSort) }
        return reasons
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = try c.decode(String.self, forKey: .title)
        sortName = try c.decodeIfPresent(String.self, forKey: .sortName)
        entries = try c.decodeIfPresent([CollectionEntry].self, forKey: .entries) ?? []
        rule = try c.decodeIfPresent(SmartRule.self, forKey: .rule)
        ruleTypes = try c.decodeIfPresent([RuleItemType].self, forKey: .ruleTypes) ?? RuleItemType.collectionDefault
        sortBy = try c.decodeIfPresent(CollectionSort.self, forKey: .sortBy) ?? .custom
        direction = try c.decodeIfPresent(String.self, forKey: .direction) ?? "forward"
        playback = try c.decodeIfPresent(String.self, forKey: .playback) ?? "browse"
        autoplay = try c.decodeIfPresent(String.self, forKey: .autoplay) ?? "default"
        inMovies = try c.decodeIfPresent(Bool.self, forKey: .inMovies) ?? false
        imageURL = try c.decodeIfPresent(String.self, forKey: .imageURL)
    }
}

/// A resolved entry: something picked by hand, a rule match, or both.
struct ResolvedEntry: Sendable {
    var entry: CollectionEntry
    var hand: Bool
    var rule: Bool
}

/// What a collection plays, in order (also the order a channel follows when its switch is on).
struct CollectionPlay: Sendable {
    var itemIDs: [Int]
    var seconds: Int
    var skipped: Int
    var fromRule: Int
    /// Shows and video groups added by hand: new episodes and videos join automatically.
    var live: [String]
}

struct CollectionSummary: ResponseCodable, Sendable {
    var id: Int
    var title: String
    var sortName: String?
    /// movie, tv, video, mixed or empty
    var type: String
    var countText: String
    var smart: Bool
    var playback: String
    var imageURL: String?
    var updatedAt: String
    /// retained or needsRepair when the collection uses a removed Watched filter or Date Watched sort.
    var repair: String?
}

struct CollectionItemInfo: Codable, Sendable {
    var kind: EntryKind
    var refID: Int
    var title: String
    var subtitle: String?
    var imageURL: String?
    var hand: Bool
    var rule: Bool
    /// A whole show or video group added by hand.
    var live: Bool
    var liveCount: Int?
    /// ok, empty or missing
    var status: String
}

struct PlayRow: Codable, Sendable {
    var itemID: Int
    var title: String
    var subtitle: String?
    var offset: Int
    var seconds: Int
}

struct CollectionDetail: ResponseCodable, Sendable {
    var id: Int
    var draft: CollectionDraft
    var summary: CollectionSummary
    var items: [CollectionItemInfo]
    var plays: [PlayRow]
    var playCount: Int
    var playSeconds: Int
    var skipped: Int
    var fromRule: Int
    var live: [String]
    var ruleMatches: Int
    var ruleSummary: String?
    var ruleError: String?
    /// Why the saved sort can't be applied (a removed Date Watched sort).
    var sortError: String?
    var usedBy: [UsedByChannel]
    var hasUploadedImage: Bool
    /// Set when the collection uses a removed Watched filter or Date Watched sort.
    var retired: RetiredSettingsStatus?
}

struct UsedByChannel: Codable, Sendable {
    var id: Int
    var number: Int
    var name: String
}

struct CollectionStore {
    let db: Database

    static let maxImageBytes = 4 * 1024 * 1024
    static let imageTypes = ["image/png": "png", "image/webp": "webp", "image/jpeg": "jpg"]

    // MARK: Reading

    func draft(id: Int) throws -> CollectionDraft? {
        guard let row = try db.query("SELECT * FROM collections WHERE id = ?", id).first else { return nil }
        var draft = CollectionDraft(title: row.string("title") ?? "")
        let decoder = JSONDecoder()
        draft.sortName = row.string("sort_name")
        draft.rule = row.string("rule").flatMap { try? decoder.decode(SmartRule.self, from: Data($0.utf8)) }
        draft.ruleTypes = row.string("rule_types").flatMap { try? decoder.decode([RuleItemType].self, from: Data($0.utf8)) } ?? []
        draft.sortBy = CollectionSort(rawValue: row.string("sort_by") ?? "") ?? .custom
        draft.direction = row.string("direction") ?? "forward"
        draft.playback = row.string("playback") ?? "browse"
        draft.autoplay = row.string("autoplay") ?? "default"
        draft.inMovies = row.bool("in_movies") ?? false
        draft.imageURL = row.string("image_url")
        draft.entries = try db.query("SELECT kind, ref_id FROM collection_entries WHERE collection_id = ? ORDER BY position", id).compactMap {
            guard let kind = EntryKind(rawValue: $0.string("kind") ?? "") else { return nil }
            return CollectionEntry(kind: kind, refID: $0.int("ref_id")!)
        }
        try attachLegacy(&draft, id: id)
        return draft
    }

    /// Gives a draft that uses retired settings the result saved for this collection, when the draft still matches it.
    func attachLegacy(_ draft: inout CollectionDraft, id: Int?) throws {
        guard !draft.retiredReasons.isEmpty else { draft.legacy = nil; return }
        guard let id, id > 0 else {
            draft.legacy = LegacyResult(reasons: draft.retiredReasons, snapshot: nil, capturedAt: nil)
            return
        }
        draft.legacy = try RetiredRules.collection(id: id, draft: draft, db: db)
    }

    func summaries(index: RuleIndex) throws -> [CollectionSummary] {
        try db.query("SELECT id FROM collections").compactMap { row in
            try summary(id: row.int("id")!, index: index)
        }.sorted { sortKey($0.sortName ?? $0.title) < sortKey($1.sortName ?? $1.title) }
    }

    func summary(id: Int, index: RuleIndex) throws -> CollectionSummary? {
        guard let draft = try draft(id: id), let row = try db.query("SELECT image_file, updated_at FROM collections WHERE id = ?", id).first else {
            return nil
        }
        let resolved = resolve(draft, index: index)
        return summary(id: id, draft: draft, resolved: resolved, index: index, imageFile: row.string("image_file"),
                       updatedAt: row.string("updated_at") ?? "")
    }

    private func summary(id: Int, draft: CollectionDraft, resolved: [ResolvedEntry], index: RuleIndex, imageFile: String?,
                         updatedAt: String) -> CollectionSummary {
        let type = Self.type(of: resolved)
        let play = self.play(draft, resolved: resolved, index: index)
        return CollectionSummary(
            id: id, title: draft.title, sortName: draft.sortName, type: type,
            countText: Self.countText(resolved, type: type, play: play), smart: draft.rule != nil, playback: draft.playback,
            imageURL: imageFile != nil ? "/api/collections/\(id)/image?v=\(stableHash(imageFile! + updatedAt) % 1_000_000)" : draft.imageURL,
            updatedAt: updatedAt, repair: draft.legacy.map { RetiredSettingsStatus($0).state })
    }

    func detail(id: Int, index: RuleIndex) throws -> CollectionDetail? {
        guard let draft = try draft(id: id), let row = try db.query("SELECT image_file, updated_at FROM collections WHERE id = ?", id).first else {
            return nil
        }
        return try detail(id: id, draft: draft, index: index, imageFile: row.string("image_file"), updatedAt: row.string("updated_at") ?? "")
    }

    /// A detail for any draft, saved or not (the editor previews unsaved changes this way).
    func detail(id: Int, draft: CollectionDraft, index: RuleIndex, imageFile: String?, updatedAt: String) throws -> CollectionDetail {
        var draft = draft
        if draft.legacy == nil { try attachLegacy(&draft, id: id) }
        let resolved = resolve(draft, index: index)
        let play = self.play(draft, resolved: resolved, index: index)
        var offset = 0
        let plays = play.itemIDs.prefix(40).map { itemID -> PlayRow in
            let item = index.item(itemID)
            let seconds = Int(((item?.runtimeMinutes ?? 0) * 60).rounded())
            defer { offset += seconds }
            return PlayRow(itemID: itemID, title: item.map(Self.displayTitle) ?? "", subtitle: item.map(Self.playSubtitle), offset: offset,
                           seconds: seconds)
        }
        var ruleError: String?
        if let rule = draft.rule {
            do { _ = try RuleExpression.node(for: rule) } catch { ruleError = error.message }
        }
        var sortError: String?
        if let legacy = draft.legacy {
            let status = RetiredSettingsStatus(legacy)
            if legacy.reasons.contains(RetiredRules.watchedFilter) { ruleError = status.message }
            if legacy.reasons.contains(RetiredRules.dateWatchedSort) { sortError = status.message }
        }
        return CollectionDetail(
            id: id, draft: draft,
            summary: summary(id: id, draft: draft, resolved: resolved, index: index, imageFile: imageFile, updatedAt: updatedAt),
            items: resolved.map { describe($0, index: index) }, plays: plays, playCount: play.itemIDs.count, playSeconds: play.seconds,
            skipped: play.skipped, fromRule: play.fromRule, live: play.live,
            ruleMatches: resolved.filter { $0.rule && !$0.hand }.count,
            ruleSummary: draft.rule.map { RuleExpression.summary(for: $0) }, ruleError: ruleError, sortError: sortError,
            usedBy: try usedBy(kind: .primeCollection, refID: id), hasUploadedImage: imageFile != nil,
            retired: draft.legacy.map(RetiredSettingsStatus.init))
    }

    func usedBy(kind: EntryKind, refID: Int) throws -> [UsedByChannel] {
        try db.query("""
            SELECT DISTINCT c.id, c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
            WHERE e.kind = ? AND e.ref_id = ? ORDER BY c.number
            """, kind.rawValue, refID).map { UsedByChannel(id: $0.int("id")!, number: $0.int("number")!, name: $0.string("name")!) }
    }

    // MARK: Resolution

    /// Hand-picked entries first, then rule matches not already covered (a hand-picked show covers its
    /// episodes, a hand-picked group its videos), in shelf order.
    func resolve(_ draft: CollectionDraft, index: RuleIndex, forward: Bool = false) -> [ResolvedEntry] {
        if !draft.retiredReasons.isEmpty {
            // Retired settings are never re-evaluated: the captured shelf, or nothing until repaired.
            let entries = (draft.legacy?.snapshot?.entries ?? []).map {
                ResolvedEntry(entry: CollectionEntry(kind: $0.kind, refID: $0.refID), hand: $0.hand, rule: $0.rule)
            }
            return forward && draft.direction == "reverse" ? entries.reversed() : entries
        }
        return evaluate(draft, index: index, forward: forward, allowRetired: false)
    }

    private func evaluate(_ draft: CollectionDraft, index: RuleIndex, forward: Bool, allowRetired: Bool) -> [ResolvedEntry] {
        var seen: [CollectionEntry: Int] = [:]
        var list: [ResolvedEntry] = []
        var wholeShows: Set<Int> = [], wholeGroups: Set<Int> = []
        for entry in draft.entries where seen[entry] == nil {
            seen[entry] = list.count
            list.append(ResolvedEntry(entry: entry, hand: true, rule: false))
            if entry.kind == .series { wholeShows.insert(entry.refID) }
            if entry.kind == .videoGroup { wholeGroups.insert(entry.refID) }
        }
        let handCount = list.count
        if let rule = draft.rule, let node = try? RuleExpression.node(for: rule, allowRetired: allowRetired) {
            for item in index.evaluate(node, types: draft.ruleTypes) {
                let entry = CollectionEntry(kind: Self.entryKind(item), refID: item.id)
                if let position = seen[entry] {
                    list[position].rule = true
                    continue
                }
                if item.kind == "episode", let series = item.seriesID, wholeShows.contains(series) { continue }
                if item.kind == "video", wholeGroups.contains(where: { (index.allVideosByGroup[$0] ?? []).contains(item.id) }) { continue }
                seen[entry] = list.count
                list.append(ResolvedEntry(entry: entry, hand: false, rule: true))
            }
        }
        if draft.sortBy == .custom {
            let extra = list[handCount...].sorted { compare($0.entry, $1.entry, by: .alpha, index: index) }
            list = Array(list[..<handCount]) + extra
        } else {
            list = stableSorted(list) { compare($0.entry, $1.entry, by: draft.sortBy, index: index) }
        }
        if draft.direction == "reverse", !forward { list.reverse() }
        return list
    }

    /// The play order: each entry's playable items (live shows and groups expand), deduplicated. Sorts other than
    /// Custom go item by item.
    func play(_ draft: CollectionDraft, resolved: [ResolvedEntry]? = nil, index: RuleIndex) -> CollectionPlay {
        if !draft.retiredReasons.isEmpty {
            // The captured play order; items gone from the library or no longer playable are skipped.
            let snapshot = draft.legacy?.snapshot
            var ids: [Int] = [], skipped = 0
            for id in snapshot?.itemIDs ?? [] {
                if index.item(id)?.playable == true { ids.append(id) } else { skipped += 1 }
            }
            let seconds = ids.reduce(0) { $0 + Int(((index.item($1)?.runtimeMinutes ?? 0) * 60).rounded()) }
            return CollectionPlay(itemIDs: ids, seconds: seconds, skipped: skipped, fromRule: snapshot?.fromRule ?? 0, live: snapshot?.live ?? [])
        }
        return evaluatePlay(draft, resolved: resolved, index: index, allowRetired: false)
    }

    /// The upgrade capture: the collection's shelf and play order with the old meaning of its retired settings.
    func captureLegacy(_ draft: CollectionDraft, index: RuleIndex) -> LegacySnapshot {
        let shelf = evaluate(draft, index: index, forward: false, allowRetired: true)
        let play = evaluatePlay(draft, resolved: shelf, index: index, allowRetired: true)
        return LegacySnapshot(entries: shelf.map { .init(kind: $0.entry.kind, refID: $0.entry.refID, hand: $0.hand, rule: $0.rule) },
                              itemIDs: play.itemIDs, fromRule: play.fromRule, live: play.live)
    }

    private func evaluatePlay(_ draft: CollectionDraft, resolved: [ResolvedEntry]?, index: RuleIndex, allowRetired: Bool) -> CollectionPlay {
        let entries = resolved.map { draft.direction == "reverse" ? $0.reversed() : $0 }
            ?? evaluate(draft, index: index, forward: true, allowRetired: allowRetired)
        var seen: Set<Int> = []
        var ids: [Int] = []
        var skipped = 0, fromRule = 0
        var live: [String] = []
        for resolved in entries {
            if resolved.hand, [.series, .videoGroup].contains(resolved.entry.kind), let name = title(of: resolved.entry, index: index) {
                live.append(name)
            }
            for leaf in candidates(of: resolved.entry, index: index) where seen.insert(leaf.id).inserted {
                guard leaf.playable else { skipped += 1; continue }
                if !resolved.hand { fromRule += 1 }
                ids.append(leaf.id)
            }
        }
        if draft.sortBy != .custom {
            let order = Dictionary(uniqueKeysWithValues: ids.enumerated().map { ($1, $0) })
            ids.sort { a, b in
                let ka = Self.key(index.item(a), by: draft.sortBy), kb = Self.key(index.item(b), by: draft.sortBy)
                return ka != kb ? ka < kb : order[a]! < order[b]!
            }
        }
        if draft.direction == "reverse" { ids.reverse() }
        let seconds = ids.reduce(0) { $0 + Int(((index.item($1)?.runtimeMinutes ?? 0) * 60).rounded()) }
        return CollectionPlay(itemIDs: ids, seconds: seconds, skipped: skipped, fromRule: fromRule, live: live)
    }

    /// Every item an entry stands for, playable or not (so skipped files can be counted).
    private func candidates(of entry: CollectionEntry, index: RuleIndex) -> [RuleItem] {
        switch entry.kind {
        case .series:
            return (index.allEpisodesBySeries[entry.refID] ?? []).compactMap(index.item)
        case .videoGroup:
            return (index.allVideosByGroup[entry.refID] ?? []).compactMap(index.item)
        default:
            return index.item(entry.refID).map { [$0] } ?? []
        }
    }

    static func entryKind(_ item: RuleItem) -> EntryKind {
        switch item.kind {
        case "series": .series
        case "episode": .episode
        case "video": .video
        default: .movie
        }
    }

    private func title(of entry: CollectionEntry, index: RuleIndex) -> String? {
        if entry.kind == .videoGroup {
            return try? db.query("SELECT name FROM video_groups WHERE id = ?", entry.refID).first?.string("name")
        }
        return index.item(entry.refID)?.title
    }

    /// Movies, TV, videos or mixed, from what the collection holds.
    static func type(of resolved: [ResolvedEntry]) -> String {
        let groups = Set(resolved.map { entry -> String in
            switch entry.entry.kind {
            case .movie: "movie"
            case .series, .episode: "tv"
            default: "video"
            }
        })
        if groups.isEmpty { return "empty" }
        return groups.count > 1 ? "mixed" : groups.first!
    }

    static func countText(_ resolved: [ResolvedEntry], type: String, play: CollectionPlay) -> String {
        func plural(_ n: Int, _ word: String) -> String { n == 1 ? "1 \(word)" : "\(n) \(word)s" }
        switch type {
        case "movie": return plural(resolved.count, "movie")
        case "video": return plural(play.itemIDs.count, "video")
        case "tv":
            return resolved.allSatisfy { $0.entry.kind == .series } ? plural(resolved.count, "show") : plural(play.itemIDs.count, "episode")
        default: return plural(resolved.count, "item")
        }
    }

    // MARK: Sorting

    /// Sort keys where ascending is the forward order (newest, highest and most recent sorts are negated).
    private enum Key: Comparable {
        case text(String)
        case number(Double)
    }

    private static func key(_ item: RuleItem?, by sort: CollectionSort) -> Key {
        guard let item else { return .number(.infinity) }
        func time(_ date: Date?) -> Double { date?.timeIntervalSince1970 ?? 0 }
        switch sort {
        case .custom, .alpha: return .text(alphaKey(item))
        case .release: return .number(time(item.released) == 0 ? Double(item.year ?? 9999) * 31_557_600 - 62_135_596_800 : time(item.released))
        case .added: return .number(-time(item.dateAdded))
        case .updated: return .number(-time(item.released ?? item.dateAdded))
        case .watched: return .number(-time(item.lastPlayed))
        case .favorited: return .number(-time(item.favoritedAt))
        case .rating: return .number(-(item.score ?? 0))
        case .duration: return .number(item.runtimeMinutes ?? 0)
        }
    }

    private static func alphaKey(_ item: RuleItem) -> String {
        if item.kind == "episode" {
            return (item.seriesSortTitle ?? "") + String(format: " %03d%03d", item.season ?? 0, item.episode ?? 0)
        }
        return item.sortTitle
    }

    /// Entry-level comparison; shows and groups sort by their episodes or videos (earliest release, newest
    /// addition, total length).
    private func compare(_ a: CollectionEntry, _ b: CollectionEntry, by sort: CollectionSort, index: RuleIndex) -> Bool {
        let ka = entryKey(a, by: sort, index: index), kb = entryKey(b, by: sort, index: index)
        if ka != kb { return ka < kb }
        return entryKey(a, by: .alpha, index: index) < entryKey(b, by: .alpha, index: index)
    }

    private func entryKey(_ entry: CollectionEntry, by sort: CollectionSort, index: RuleIndex) -> Key {
        switch entry.kind {
        case .series, .videoGroup:
            let leaves = candidates(of: entry, index: index)
            if sort == .alpha || sort == .custom {
                if entry.kind == .series, let show = index.item(entry.refID) { return .text(show.sortTitle) }
                return .text((title(of: entry, index: index) ?? "").lowercased())
            }
            if sort == .duration { return .number(leaves.reduce(0) { $0 + ($1.runtimeMinutes ?? 0) }) }
            if entry.kind == .series, sort == .rating || sort == .watched || sort == .favorited, let show = index.item(entry.refID) {
                return Self.key(show, by: sort)
            }
            let keys = leaves.map { Self.key($0, by: sort) }
            return keys.min() ?? .number(.infinity)
        default:
            return Self.key(index.item(entry.refID), by: sort)
        }
    }

    private func stableSorted(_ list: [ResolvedEntry], by less: (ResolvedEntry, ResolvedEntry) -> Bool) -> [ResolvedEntry] {
        list.enumerated().sorted { less($0.element, $1.element) || (!less($1.element, $0.element) && $0.offset < $1.offset) }.map(\.element)
    }

    private func sortKey(_ text: String) -> String {
        var lower = text.lowercased()
        for article in ["the ", "a ", "an "] where lower.hasPrefix(article) { lower.removeFirst(article.count); break }
        return lower
    }

    // MARK: Describing

    static func displayTitle(_ item: RuleItem) -> String {
        item.kind == "episode" ? (item.seriesTitle ?? item.title) : item.title
    }

    static func playSubtitle(_ item: RuleItem) -> String {
        switch item.kind {
        case "episode":
            let code = [item.season.map { "S\($0)" }, item.episode.map { "E\($0)" }].compactMap { $0 }.joined()
            return [code.isEmpty ? nil : code, item.title].compactMap { $0 }.joined(separator: " · ")
        case "video": return item.folders.first ?? "Video"
        default: return [item.year.map(String.init), item.genres.prefix(2).joined(separator: ", ")].compactMap { $0 }
            .filter { !$0.isEmpty }.joined(separator: " · ")
        }
    }

    private func describe(_ resolved: ResolvedEntry, index: RuleIndex) -> CollectionItemInfo {
        let entry = resolved.entry
        let live = resolved.hand && (entry.kind == .series || entry.kind == .videoGroup)
        if entry.kind == .videoGroup {
            let row = try? db.query("SELECT name, missing FROM video_groups WHERE id = ?", entry.refID).first
            let videos = index.videosByGroup[entry.refID] ?? []
            return CollectionItemInfo(kind: entry.kind, refID: entry.refID, title: row?.string("name") ?? "Removed group",
                                      subtitle: "Video group", imageURL: videos.first.map { "/api/images/items/\($0)" }, hand: resolved.hand,
                                      rule: resolved.rule, live: live, liveCount: videos.count,
                                      status: row == nil || row?.bool("missing") == true ? "missing" : videos.isEmpty ? "empty" : "ok")
        }
        guard let item = index.item(entry.refID) else {
            return CollectionItemInfo(kind: entry.kind, refID: entry.refID, title: "Removed item", subtitle: nil, imageURL: nil,
                                      hand: resolved.hand, rule: resolved.rule, live: false, liveCount: nil, status: "missing")
        }
        let episodes = item.kind == "series" ? index.episodesBySeries[item.id]?.count ?? 0 : nil
        let subtitle: String? = switch item.kind {
        case "episode": Self.playSubtitle(item).isEmpty ? item.seriesTitle : (item.seriesTitle ?? "") + " · " + Self.playSubtitle(item)
        case "series": episodes == 1 ? "1 episode" : "\(episodes ?? 0) episodes"
        case "video": item.folders.first
        default: item.year.map(String.init)
        }
        let playable = item.kind == "series" ? (episodes ?? 0) > 0 : item.playable
        return CollectionItemInfo(kind: entry.kind, refID: entry.refID, title: item.title, subtitle: subtitle,
                                  imageURL: "/api/images/items/\(item.id)", hand: resolved.hand, rule: resolved.rule, live: live,
                                  liveCount: episodes, status: playable ? "ok" : "empty")
    }

    // MARK: Writing

    /// `keepRetired` accepts retired settings that match the saved collection unchanged (a rename, new artwork).
    func validate(_ draft: CollectionDraft, keepRetired: Bool = false) throws -> CollectionDraft {
        var draft = draft
        draft.title = draft.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !draft.title.isEmpty, draft.title.count <= 80 else {
            throw ChannelValidationError(description: "A collection needs a name of up to 80 characters.")
        }
        draft.sortName = draft.sortName?.trimmingCharacters(in: .whitespacesAndNewlines)
        if draft.sortName?.isEmpty == true { draft.sortName = nil }
        guard ["forward", "reverse"].contains(draft.direction), ["order", "browse"].contains(draft.playback),
              ["default", "next", "prompt", "off"].contains(draft.autoplay) else {
            throw ChannelValidationError(description: "Unknown order, playback or Auto Play choice.")
        }
        guard draft.entries.allSatisfy({ [.movie, .series, .episode, .video, .videoGroup].contains($0.kind) }) else {
            throw ChannelValidationError(description: "Collections hold movies, shows, episodes, videos and video groups.")
        }
        guard draft.entries.count <= 5000 else { throw ChannelValidationError(description: "Too many items.") }
        if let rule = draft.rule {
            do { _ = try RuleExpression.node(for: rule, allowRetired: keepRetired) } catch {
                throw ChannelValidationError(description: "Smart Rule: \(error.message)")
            }
        }
        if !keepRetired, !draft.retiredReasons.isEmpty {
            throw ChannelValidationError(description: RetiredRules.saveMessage)
        }
        if let url = draft.imageURL?.trimmingCharacters(in: .whitespaces), !url.isEmpty {
            guard let components = URLComponents(string: url), ["http", "https"].contains(components.scheme?.lowercased() ?? ""),
                  components.host != nil else {
                throw ChannelValidationError(description: "The image URL must be an http or https address.")
            }
            draft.imageURL = url
        } else {
            draft.imageURL = nil
        }
        return draft
    }

    func create(_ draft: CollectionDraft, now: String) throws -> Int {
        let draft = try validate(draft)
        try db.run("INSERT INTO collections (title, created_at, updated_at) VALUES (?, ?, ?)", draft.title, now, now)
        let id = Int(db.lastInsertRowID)
        try write(id: id, draft, now: now)
        return id
    }

    func update(id: Int, _ draft: CollectionDraft, now: String) throws {
        guard let saved = try self.draft(id: id) else { throw HTTPError(.notFound) }
        // Retired settings may stay only exactly as saved; the captured result belongs to that configuration.
        let unchanged = !draft.retiredReasons.isEmpty && !saved.retiredReasons.isEmpty
            && RetiredRules.fingerprint(collection: draft) == RetiredRules.fingerprint(collection: saved)
        if !draft.retiredReasons.isEmpty, !unchanged {
            throw ChannelValidationError(description: RetiredRules.saveMessage
                + " Until then this collection keeps its items and order; only its name, artwork and playback settings can change.")
        }
        try write(id: id, try validate(draft, keepRetired: unchanged), now: now)
        if !unchanged { try RetiredRules.removeCollection(id: id, db: db) }
    }

    private func write(id: Int, _ draft: CollectionDraft, now: String) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let rule = try draft.rule.map { String(decoding: try encoder.encode($0), as: UTF8.self) }
        let types = String(decoding: try encoder.encode(draft.ruleTypes), as: UTF8.self)
        try db.run("""
            UPDATE collections SET title = ?, sort_name = ?, rule = ?, rule_types = ?, sort_by = ?, direction = ?, playback = ?,
              autoplay = ?, in_movies = ?, image_url = ?, updated_at = ? WHERE id = ?
            """, draft.title, draft.sortName, rule, types, draft.sortBy.rawValue, draft.direction, draft.playback, draft.autoplay,
            draft.inMovies, draft.imageURL, now, id)
        try db.run("DELETE FROM collection_entries WHERE collection_id = ?", id)
        for (position, entry) in draft.entries.enumerated() {
            try db.run("INSERT INTO collection_entries (collection_id, position, kind, ref_id) VALUES (?, ?, ?, ?)",
                       id, position, entry.kind.rawValue, entry.refID)
        }
    }

    /// Deletes the collection and takes it off any channel that used it; returns those channels' IDs.
    func delete(id: Int) throws -> [Int] {
        let channels = try usedBy(kind: .primeCollection, refID: id).map(\.id)
        try db.run("DELETE FROM collections WHERE id = ?", id)
        try RetiredRules.removeCollection(id: id, db: db)
        for channel in channels {
            let entries = try ChannelStore(db: db).entries(channelID: channel).filter { !($0.kind == .primeCollection && $0.refID == id) }
            try ChannelStore(db: db).replaceEntries(channelID: channel, entries)
        }
        return channels
    }

    func imageFile(id: Int) throws -> String? {
        try db.query("SELECT image_file FROM collections WHERE id = ?", id).first?.string("image_file")
    }

    func setImageFile(id: Int, _ file: String?, now: String) throws {
        try db.run("UPDATE collections SET image_file = ?, updated_at = ? WHERE id = ?", file, now, id)
    }
}
