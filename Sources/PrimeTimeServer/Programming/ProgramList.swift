import Foundation
import PrimeTimeCore

/// What a channel entry points at in the library cache. `collection` is a Jellyfin collection,
/// `primeCollection` a PrimeTime one; a `rule` entry carries its own Smart Rule.
enum EntryKind: String, Codable, Sendable, CaseIterable {
    case movie, series, episode, video, videoGroup, collection
    case primeCollection = "pcollection"
    case rule
}

struct ChannelEntry: Codable, Sendable, Equatable {
    var kind: EntryKind
    var refID: Int
    var rule: SmartRule?
    /// The item types a rule entry looks at (all four by default).
    var ruleTypes: [RuleItemType]?

    init(kind: EntryKind, refID: Int, rule: SmartRule? = nil, ruleTypes: [RuleItemType]? = nil) {
        self.kind = kind
        self.refID = refID
        self.rule = rule
        self.ruleTypes = ruleTypes
    }
}

/// One playable item, with what the order modes sort by.
struct ProgramCandidate: Sendable, Equatable {
    var itemID: Int
    /// Seconds.
    var duration: Int
    /// Items sharing a key form one "show": a series' episodes, a video group's videos. Movies stand alone.
    var showKey: String
    var season: Int?
    /// Episode number, or the position within a video group.
    var episode: Int?
    /// Sortable release key: premiere date, else year, else date added.
    var release: String
    /// A collection followed in its own order: its items stay together as one unit (Random shuffles units).
    var block: String?
    var partKey: String?
    var partNumber: Int?

    init(itemID: Int, duration: Int, showKey: String, season: Int?, episode: Int?, release: String, block: String? = nil,
         partKey: String? = nil, partNumber: Int? = nil) {
        self.itemID = itemID
        self.duration = duration
        self.showKey = showKey
        self.season = season
        self.episode = episode
        self.release = release
        self.block = block
        self.partKey = partKey
        self.partNumber = partNumber
    }
}

/// Shared state for expanding several channels: the rule index is loaded once, when a rule or a PrimeTime
/// collection first needs it.
final class ExpansionContext {
    let db: Database
    private var cached: RuleIndex?
    private var cachedPlayable: [Row]?
    /// Entries met so far that use retired settings with no saved result. Their channel keeps its airings.
    private(set) var unrepaired = 0

    init(db: Database) { self.db = db }

    func index() throws -> RuleIndex {
        if let cached { return cached }
        let index = try RuleIndex.load(db)
        cached = index
        return index
    }

    func playableRows() throws -> [Row] {
        if let cachedPlayable { return cachedPlayable }
        let rows = try db.query("SELECT * FROM items WHERE kind IN ('video','movie','episode') AND \(ProgramList.playable) ORDER BY path COLLATE NOCASE, id")
        cachedPlayable = rows
        return rows
    }

    func markUnrepaired() { unrepaired += 1 }
}

enum ProgramList {
    /// Present, eligible media with a known runtime. Slow-to-start files stay on channels.
    static let playable = LibrarySQL.schedulable()

    /// Expands entries into candidates in their natural order, dropping duplicates (first one wins). With
    /// `followCollectionOrder`, each collection plays in its own order as one block.
    static func expand(_ entries: [ChannelEntry], db: Database, followCollectionOrder: Bool = true,
                       context: ExpansionContext? = nil) throws -> [ProgramCandidate] {
        let context = context ?? ExpansionContext(db: db)
        var result: [ProgramCandidate] = []
        var seen: Set<Int> = []
        func add(_ rows: [Row], block: String? = nil) {
            var position = 0
            for row in rows {
                guard var candidate = candidate(row), seen.insert(candidate.itemID).inserted else { continue }
                if let block {
                    position += 1
                    candidate.showKey = block
                    candidate.block = block
                    candidate.season = nil
                    candidate.episode = position
                }
                result.append(candidate)
            }
        }
        func rows(_ ids: [Int]) throws -> [Row] {
            guard !ids.isEmpty else { return [] }
            var byID: [Int: Row] = [:]
            for start in stride(from: 0, to: ids.count, by: 500) {
                let slice = Array(ids[start..<min(start + 500, ids.count)])
                let placeholders = slice.map { _ in "?" }.joined(separator: ",")
                for row in try db.query("SELECT * FROM items WHERE id IN (\(placeholders)) AND \(playable)", slice.map { $0 as SQLBindable }) {
                    byID[row.int("id")!] = row
                }
            }
            return ids.compactMap { byID[$0] }
        }
        for entry in entries {
            switch entry.kind {
            case .movie, .episode, .video:
                add(try db.query("SELECT * FROM items WHERE id = ? AND kind = ? AND \(playable)", entry.refID, entry.kind.rawValue))
            case .series:
                add(try episodes(series: entry.refID, db: db))
            case .videoGroup:
                add(try db.query("SELECT * FROM items WHERE id IN (SELECT item_id FROM video_group_members WHERE group_id = ?) AND kind = 'video' AND \(playable) ORDER BY group_order",
                                 entry.refID))
            case .collection:
                let members = try db.query("""
                    SELECT i.id, i.kind FROM provider_collection_items c JOIN items i ON i.id = c.item_id
                    WHERE c.collection_id = ? ORDER BY c.position
                    """, entry.refID)
                var memberRows: [Row] = []
                for member in members {
                    if member.string("kind") == "series" {
                        memberRows += try episodes(series: member.int("id")!, db: db)
                    } else {
                        memberRows += try db.query("SELECT * FROM items WHERE id = ? AND \(playable)", member.int("id")!)
                    }
                }
                add(memberRows, block: followCollectionOrder ? "jcollection:\(entry.refID)" : nil)
            case .primeCollection:
                let store = CollectionStore(db: db)
                guard let draft = try store.draft(id: entry.refID) else { continue }
                if let legacy = draft.legacy, legacy.snapshot == nil { context.markUnrepaired() }
                let play = store.play(draft, index: try context.index())
                add(try rows(play.itemIDs), block: followCollectionOrder ? "collection:\(entry.refID)" : nil)
            case .rule:
                if let rule = entry.rule, RuleExpression.usesRetiredTerms(rule) {
                    // The captured result in its captured order; a retired rule is never evaluated, even in part.
                    if let snapshot = try RetiredRules.ruleEntry(entry, db: db).snapshot {
                        add(try rows(snapshot.itemIDs))
                    } else {
                        context.markUnrepaired()
                    }
                    continue
                }
                guard let rule = entry.rule, let node = try? RuleExpression.node(for: rule) else { continue }
                let index = try context.index()
                let matches = index.evaluate(node, types: entry.ruleTypes ?? RuleItemType.channelDefault)
                add(try rows(matches.flatMap { index.leaves(of: $0) }))
            }
        }
        return result
    }

    private static func episodes(series: Int, db: Database) throws -> [Row] {
        try db.query("""
            SELECT * FROM items WHERE series_id = ? AND kind = 'episode' AND \(playable)
            ORDER BY COALESCE(season_number, 9999), COALESCE(episode_number, 9999), premiere_date, sort_title
            """, series)
    }

    static func candidate(_ row: Row) -> ProgramCandidate? {
        guard let id = row.int("id"), let ticks = row.int64("runtime_ticks"), ticks > 0 else { return nil }
        let kind = row.string("kind")
        let showKey: String
        var episode = row.int("episode_number")
        if kind == "episode", let series = row.int("series_id") {
            showKey = "series:\(series)"
        } else if kind == "video", let group = row.int("video_group_id") {
            showKey = "group:\(group)"
            episode = row.int("group_order").map { $0 + 1 }
        } else {
            showKey = "item:\(id)"
        }
        let release = row.string("premiere_date") ?? row.int("year").map { String(format: "%04d-01-01", $0) }
            ?? row.string("date_added") ?? "~"
        let part = kind == "episode" ? multipart(row.string("title") ?? "") : nil
        return ProgramCandidate(itemID: id, duration: Int((ticks + 5_000_000) / 10_000_000), showKey: showKey,
                                season: kind == "episode" ? row.int("season_number") : nil, episode: episode, release: release,
                                partKey: part.map { "\(showKey):\(row.int("season_number") ?? 0):\($0.0)" }, partNumber: part?.1)
    }

    static func multipart(_ title: String) -> (String, Int)? {
        let pattern = #"(?i)\s*[\(\[\-:]?\s*part\s+(\d+)\s*[\)\]]?\s*$"#
        guard let regex = try? NSRegularExpression(pattern: pattern),
              let match = regex.firstMatch(in: title, range: NSRange(title.startIndex..., in: title)),
              let numberRange = Range(match.range(at: 1), in: title), let number = Int(title[numberRange]),
              let suffix = Range(match.range, in: title) else { return nil }
        let base = title[..<suffix.lowerBound].trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return base.isEmpty ? nil : (base, number)
    }

    /// Collections remain units; related episode parts form units even when the source is shuffled.
    static func playUnits(_ candidates: [ProgramCandidate], keepParts: Bool) -> [[ProgramCandidate]] {
        guard keepParts else { return units(candidates) }
        var result: [[ProgramCandidate]] = []
        var seen = Set<Int>()
        for unit in units(candidates) {
            guard let first = unit.first, !seen.contains(first.itemID) else { continue }
            let group: [ProgramCandidate]
            if first.block == nil, let key = first.partKey {
                group = candidates.filter { $0.block == nil && $0.partKey == key }
                    .sorted { ($0.partNumber ?? 0, $0.itemID) < ($1.partNumber ?? 0, $1.itemID) }
            } else { group = unit }
            result.append(group)
            seen.formUnion(group.map(\.itemID))
        }
        return result
    }

    /// Orders candidates for a mode. Random returns the natural order; the builder shuffles it per day.
    static func order(_ candidates: [ProgramCandidate], mode: OrderMode) -> [ProgramCandidate] {
        switch mode {
        case .custom, .random:
            return candidates
        case .releaseDate:
            // A followed collection sorts as one unit, by its earliest release.
            let units = self.units(candidates)
            return units.enumerated().sorted { lhs, rhs in
                let a = lhs.element.map(\.release).min() ?? "~", b = rhs.element.map(\.release).min() ?? "~"
                return (a, lhs.offset) < (b, rhs.offset)
            }.flatMap(\.element)
        case .show:
            return showGroups(candidates).flatMap { $0 }
        case .season:
            // Chunk each show by season; non-episodes (a video group, a movie) are one chunk.
            return roundRobin(showGroups(candidates).map { group in
                var chunks: [[ProgramCandidate]] = []
                for item in group {
                    if let last = chunks.last?.last, last.season == item.season { chunks[chunks.count - 1].append(item) } else { chunks.append([item]) }
                }
                return chunks
            })
        case .miniMarathon:
            return roundRobin(showGroups(candidates).map { group in
                stride(from: 0, to: group.count, by: 3).map { Array(group[$0..<min($0 + 3, group.count)]) }
            })
        case .seasonEpisode:
            // Interleave shows by (season, episode); a video group's videos count as season 1, a movie as 1x1.
            let showOrder = Dictionary(showGroups(candidates).enumerated().map { ($0.element[0].showKey, $0.offset) },
                                       uniquingKeysWith: { a, _ in a })
            var positions: [String: Int] = [:]
            let keyed = candidates.map { item -> ((Int, Int, Int), ProgramCandidate) in
                positions[item.showKey, default: 0] += 1
                return ((item.season ?? 1, item.episode ?? positions[item.showKey]!, showOrder[item.showKey] ?? 0), item)
            }
            return keyed.sorted { $0.0 < $1.0 }.map(\.1)
        }
    }

    /// Consecutive candidates of one block form a unit; everything else is a unit of one.
    static func units(_ candidates: [ProgramCandidate]) -> [[ProgramCandidate]] {
        var units: [[ProgramCandidate]] = []
        for item in candidates {
            if let block = item.block, let last = units.last?.last, last.block == block {
                units[units.count - 1].append(item)
            } else {
                units.append([item])
            }
        }
        return units
    }

    /// Candidates grouped by show in first-appearance order; episodes sorted by season and episode.
    static func showGroups(_ candidates: [ProgramCandidate]) -> [[ProgramCandidate]] {
        var order: [String] = []
        var groups: [String: [(Int, ProgramCandidate)]] = [:]
        for (index, item) in candidates.enumerated() {
            if groups[item.showKey] == nil { order.append(item.showKey) }
            groups[item.showKey, default: []].append((index, item))
        }
        return order.map { key in
            groups[key]!.sorted { lhs, rhs in
                guard lhs.1.showKey.hasPrefix("series:") else { return lhs.0 < rhs.0 }
                return (lhs.1.season ?? 9999, lhs.1.episode ?? 9999, lhs.0) < (rhs.1.season ?? 9999, rhs.1.episode ?? 9999, rhs.0)
            }.map(\.1)
        }
    }

    private static func roundRobin(_ queues: [[[ProgramCandidate]]]) -> [ProgramCandidate] {
        var result: [ProgramCandidate] = []
        var round = 0
        while queues.contains(where: { round < $0.count }) {
            for queue in queues where round < queue.count { result += queue[round] }
            round += 1
        }
        return result
    }
}
