import Foundation
import Hummingbird
import PrimeTimeCore

struct ChannelLineup: ResponseCodable {
    struct Row: Codable, Sendable {
        var channel: ChannelSummary
        var currentTitle: String?
        var isLive: Bool = false
        var hasScheduledMedia: Bool
        var missingEntries: Int
        var horizonSeconds: Int
    }

    var channels: [Row]
    var groups: [ChannelGroupInfo]
}

struct NextChannelNumber: ResponseCodable {
    var number: Int?
}

func addChannelLineupRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db
    let store = ChannelStore(db: db)
    api.get("channels/next-number") { _, _ -> NextChannelNumber in
        do { return NextChannelNumber(number: try store.nextFreeNumber()) }
        catch is ChannelValidationError { return NextChannelNumber(number: nil) }
    }
    api.get("channels/lineup") { _, _ -> ChannelLineup in
        let now = Int(Date().timeIntervalSince1970)
        var snapshot = try db.withLock {
            try readLineup(db: db, store: store, now: now)
        }
        if let live = services.live {
            let creators = Dictionary(uniqueKeysWithValues: snapshot.creators)
            for index in snapshot.lineup.channels.indices {
                let id = snapshot.lineup.channels[index].channel.id
                guard let creator = creators[id] else { continue }
                let status = await live.status(channelID: id, creator: creator)
                if status.state == "live" {
                    snapshot.lineup.channels[index].currentTitle = "Live · \(status.title ?? "Live now")"
                    snapshot.lineup.channels[index].isLive = true
                }
            }
        }
        return snapshot.lineup
    }
}

private func readLineup(db: Database, store: ChannelStore, now: Int) throws
    -> (lineup: ChannelLineup, creators: [(Int, LiveCreator)]) {
    let channels = try store.summaries()
    let missing = try db.query("""
        SELECT e.channel_id, COUNT(*) AS count FROM channel_entries e
        LEFT JOIN items i ON e.kind IN ('movie', 'series', 'episode', 'video') AND i.id = e.ref_id AND i.kind = e.kind
        LEFT JOIN video_groups v ON e.kind = 'videoGroup' AND v.id = e.ref_id
        LEFT JOIN provider_collections j ON e.kind = 'collection' AND j.id = e.ref_id
        LEFT JOIN collections p ON e.kind = 'pcollection' AND p.id = e.ref_id
        WHERE CASE e.kind
            WHEN 'videoGroup' THEN COALESCE(v.missing, 1)
            WHEN 'collection' THEN COALESCE(j.missing, 1)
            WHEN 'pcollection' THEN p.id IS NULL
            WHEN 'rule' THEN 0
            ELSE COALESCE(i.missing, 1)
        END
        GROUP BY e.channel_id
        """)
    let missingCounts = Dictionary(uniqueKeysWithValues: missing.compactMap { row in
        row.int("channel_id").map { ($0, row.int("count") ?? 0) }
    })

    // Index-backed current and final airing lookups per channel. Only one row per channel is returned.
    let schedule = try db.query("""
        SELECT c.id, a.airing_kind, i.title, s.title AS series_title,
            (SELECT tail.end FROM airings tail
             WHERE tail.channel_id = c.id ORDER BY tail.start DESC LIMIT 1) AS horizon,
            (a.item_id IS NOT NULL OR EXISTS (
                SELECT 1 FROM airings ahead
                WHERE ahead.channel_id = c.id AND ahead.start > ? AND ahead.item_id IS NOT NULL
            )) AS has_media
        FROM channels c
        LEFT JOIN airings a ON a.id = (
            SELECT cur.id FROM airings cur WHERE cur.channel_id = c.id AND cur.start <= ?
            ORDER BY cur.start DESC LIMIT 1
        ) AND a.end > ?
        LEFT JOIN items i ON i.id = a.item_id
        LEFT JOIN items s ON s.id = i.series_id
        """, now, now, now)
    let schedules = Dictionary(uniqueKeysWithValues: schedule.compactMap { row in row.int("id").map { ($0, row) } })
    let lineup = ChannelLineup(channels: channels.map { channel in
        let row = schedules[channel.id]
        let title = currentLineupTitle(row)
        return .init(channel: channel, currentTitle: title, hasScheduledMedia: row?.bool("has_media") ?? false,
                     missingEntries: missingCounts[channel.id] ?? 0,
                     horizonSeconds: max(0, (row?.int("horizon") ?? now) - now))
    }, groups: try store.groups())
    return (lineup, try store.liveChannels())
}

private func currentLineupTitle(_ row: Row?) -> String? {
    guard let kind = row?.string("airing_kind") else { return nil }
    if kind == "offAir" { return "Off air" }
    guard let title = row?.string("title") else { return "Media unavailable" }
    switch kind {
    case "filler": return "Filler · \(title)"
    case "fallback": return "Fallback · \(title)"
    default:
        guard let series = row?.string("series_title") else { return title }
        return "\(series) · \(title)"
    }
}
