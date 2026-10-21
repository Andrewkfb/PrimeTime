import Foundation
import PrimeTimeCore

/// What a channel entry points at in the library cache.
enum EntryKind: String, Codable, Sendable, CaseIterable {
    case movie, series, episode, video, videoGroup, collection
}

struct ChannelEntry: Codable, Sendable, Equatable {
    var kind: EntryKind
    var refID: Int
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
}

enum ProgramList {
    /// Present, direct-playable items with a known runtime. Slow-to-start files stay on channels.
    static let playable = "missing = 0 AND problems IN ('', 'faststart') AND COALESCE(runtime_ticks, 0) >= 10000000"

    /// Expands entries into candidates in their natural order, dropping duplicates (first one wins).
    static func expand(_ entries: [ChannelEntry], db: Database) throws -> [ProgramCandidate] {
        var result: [ProgramCandidate] = []
        var seen: Set<Int> = []
        func add(_ rows: [Row]) {
            for row in rows {
                guard let candidate = candidate(row), seen.insert(candidate.itemID).inserted else { continue }
                result.append(candidate)
            }
        }
        for entry in entries {
            switch entry.kind {
            case .movie, .episode, .video:
                add(try db.query("SELECT * FROM items WHERE id = ? AND kind = ? AND \(playable)", entry.refID, entry.kind.rawValue))
            case .series:
                add(try episodes(series: entry.refID, db: db))
            case .videoGroup:
                add(try db.query("SELECT * FROM items WHERE video_group_id = ? AND kind = 'video' AND \(playable) ORDER BY group_order",
                                 entry.refID))
            case .collection:
                let members = try db.query("""
                    SELECT i.id, i.kind FROM provider_collection_items c JOIN items i ON i.id = c.item_id
                    WHERE c.collection_id = ? ORDER BY c.position
                    """, entry.refID)
                for member in members {
                    if member.string("kind") == "series" {
                        add(try episodes(series: member.int("id")!, db: db))
                    } else {
                        add(try db.query("SELECT * FROM items WHERE id = ? AND \(playable)", member.int("id")!))
                    }
                }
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

    private static func candidate(_ row: Row) -> ProgramCandidate? {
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
        return ProgramCandidate(itemID: id, duration: Int((ticks + 5_000_000) / 10_000_000), showKey: showKey,
                                season: kind == "episode" ? row.int("season_number") : nil, episode: episode, release: release)
    }

    /// Orders candidates for a mode. Random returns the natural order; the builder shuffles it per day.
    static func order(_ candidates: [ProgramCandidate], mode: OrderMode) -> [ProgramCandidate] {
        let indexed = Array(candidates.enumerated())
        switch mode {
        case .custom, .random:
            return candidates
        case .releaseDate:
            return indexed.sorted { ($0.element.release, $0.offset) < ($1.element.release, $1.offset) }.map(\.element)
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
