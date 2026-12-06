import Foundation
import Hummingbird
import PrimeTimeCore

extension GuideResponse: ResponseEncodable {}
extension NowResponse: ResponseEncodable {}
extension AppleTVSettings: ResponseEncodable {}
extension ChannelSummary: ResponseEncodable {}
extension ChannelGroupInfo: ResponseEncodable {}
extension ChannelList: ResponseEncodable {}

struct GuideQueries {
    let db: Database
    let provider: (any LibraryProvider)?

    private static let select = """
        SELECT a.id AS airing_id, a.channel_id, a.start, a.end, a.item_id, i.kind, i.title, i.provider_id, i.year,
          i.official_rating, i.overview, i.season_number, i.episode_number, s.title AS series_title, g.name AS group_name,
          a.airing_kind, a.in_point, a.out_point, a.guide_group, a.guide_title, a.guide_hidden, a.loop
        FROM airings a LEFT JOIN items i ON i.id = a.item_id
        LEFT JOIN items s ON s.id = i.series_id
        LEFT JOIN video_groups g ON g.id = i.video_group_id
        """

    func airing(_ row: Row) -> Airing {
        let kind = row.string("kind") ?? "movie"
        var title = row.string("title") ?? "Off Air"
        var subtitle: String?
        let season = row.int("season_number"), episode = row.int("episode_number")
        switch kind {
        case "episode":
            let code = [season.map { "S\($0)" }, episode.map { "E\($0)" }].compactMap { $0 }.joined(separator: " ")
            subtitle = [code.isEmpty ? nil : code, title].compactMap { $0 }.joined(separator: " · ")
            title = row.string("series_title") ?? title
        case "video":
            subtitle = row.string("group_name")
        default:
            break
        }
        return Airing(
            id: row.int("airing_id")!, channelID: row.int("channel_id")!,
            start: Date(timeIntervalSince1970: TimeInterval(row.int("start")!)),
            end: Date(timeIntervalSince1970: TimeInterval(row.int("end")!)), itemID: row.int("item_id") ?? 0, kind: kind,
            title: title, subtitle: subtitle, seriesTitle: row.string("series_title"), seasonNumber: season,
            episodeNumber: episode, year: row.int("year"), officialRating: row.string("official_rating"),
            overview: row.string("overview"), imageURL: row.int("item_id").map { "/api/images/items/\($0)" },
            streamURL: row.string("provider_id").flatMap { provider?.streamURL(itemID: $0)?.absoluteString },
            airingKind: row.string("airing_kind") ?? "program", inPoint: row.double("in_point") ?? 0,
            outPoint: row.double("out_point"), loop: row.bool("loop") ?? false, guideGroup: row.string("guide_group"),
            guideTitle: row.string("guide_title"), guideHidden: row.bool("guide_hidden") ?? false)
    }

    /// Airings overlapping `from..<to` for the channels, keyed by channel ID.
    func airings(channelIDs: [Int], from: Int, to: Int, merged: Bool = false) throws -> [Int: [Airing]] {
        guard !channelIDs.isEmpty else { return [:] }
        let placeholders = channelIDs.map { _ in "?" }.joined(separator: ",")
        let rows: [Row]
        if merged {
            // Include the preceding visible program and following hidden rows, even when the
            // requested window lies entirely inside filler. Expand custom blocks in full.
            rows = try db.query("""
                WITH windows AS (
                  SELECT c.id,
                    COALESCE((SELECT start FROM airings WHERE channel_id = c.id AND guide_hidden = 0 AND start <= ? ORDER BY start DESC LIMIT 1), ?) AS lo,
                    COALESCE((SELECT start FROM airings WHERE channel_id = c.id AND guide_hidden = 0 AND start >= ? ORDER BY start LIMIT 1), ?) AS hi
                  FROM channels c WHERE c.id IN (\(placeholders))
                ), context AS (
                  SELECT a.id, a.channel_id, a.guide_group FROM airings a JOIN windows w ON w.id = a.channel_id
                  WHERE a.end > w.lo AND a.start < w.hi
                )
                \(Self.select) WHERE a.id IN (SELECT id FROM context)
                  OR (a.guide_group IS NOT NULL AND EXISTS (SELECT 1 FROM context w WHERE w.channel_id = a.channel_id AND w.guide_group = a.guide_group))
                ORDER BY a.channel_id, a.start
                """, [from, from, to, to] + channelIDs.map { $0 as SQLBindable })
        } else {
            rows = try db.query("\(Self.select) WHERE a.channel_id IN (\(placeholders)) AND a.end > ? AND a.start < ? ORDER BY a.channel_id, a.start",
                                channelIDs.map { $0 as SQLBindable } + [from, to])
        }
        var result: [Int: [Airing]] = [:]
        for row in rows { result[row.int("channel_id")!, default: []].append(airing(row)) }
        return merged ? result.mapValues { Self.mergeGuide($0).filter { $0.end.timeIntervalSince1970 > Double(from) && $0.start.timeIntervalSince1970 < Double(to) } } : result
    }

    static func mergeGuide(_ airings: [Airing]) -> [Airing] {
        var groups: [[Airing]] = []
        for airing in airings {
            if let key = airing.guideGroup, groups.last?.last?.guideGroup == key {
                groups[groups.count - 1].append(airing)
            } else { groups.append([airing]) }
        }
        var result: [Airing] = []
        for group in groups {
            let start = group.first!.start, end = group.last!.end
            if var visible = group.first(where: { $0.guideHidden != true }) {
                visible.start = start; visible.end = end
                if let title = visible.guideTitle { visible.title = title; visible.subtitle = nil }
                result.append(visible)
            } else if !result.isEmpty, result.last!.end == start {
                result[result.count - 1].end = end
            } else {
                var placeholder = group[0]
                placeholder.end = end; placeholder.title = "Programming"; placeholder.subtitle = nil
                placeholder.itemID = 0; placeholder.imageURL = nil; placeholder.streamURL = nil
                result.append(placeholder)
            }
        }
        return result
    }

    func upcoming(channelID: Int, after time: Int, count: Int) throws -> [Airing] {
        try db.query("\(Self.select) WHERE a.channel_id = ? AND a.end > ? ORDER BY a.start LIMIT ?", channelID, time, count).map(airing)
    }

    func now(channel: ChannelSummary, at now: Date, live: LiveMonitor?) async throws -> NowResponse {
        if let creator = try ChannelStore(db: db).liveCreator(channelID: channel.id),
           let status = await live?.status(channelID: channel.id, creator: creator), status.state == "live" {
            let airing = LiveOverlay.apply([], channelID: channel.id, status: status,
                                          from: now, to: now.addingTimeInterval(14_400), now: now).first
            return NowResponse(channel: channel, current: airing, next: nil)
        }
        let next = try upcoming(channelID: channel.id, after: Int(now.timeIntervalSince1970), count: 2)
        let current = next.first.flatMap { $0.start <= now ? $0 : nil }
        return NowResponse(channel: channel, current: current, next: current == nil ? next.first : next.dropFirst().first)
    }

    /// Item details for preview airings that aren't stored yet.
    func previewAirings(_ drafts: [AiringDraft], channelID: Int) throws -> [Airing] {
        try drafts.enumerated().compactMap { index, draft in
            let row = try db.query("""
                SELECT i.id AS item_id, i.kind, i.title, i.provider_id, i.year, i.official_rating, i.overview, i.season_number,
                  i.episode_number, s.title AS series_title, g.name AS group_name
                FROM items i LEFT JOIN items s ON s.id = i.series_id LEFT JOIN video_groups g ON g.id = i.video_group_id
                WHERE i.id = ?
                """, draft.itemID).first ?? db.query("SELECT NULL AS item_id").first!
            var airing = airing(row.merging(["airing_id": .integer(Int64(-index - 1)), "channel_id": .integer(Int64(channelID)),
                "start": .integer(Int64(draft.start)), "end": .integer(Int64(draft.end)),
                "airing_kind": .text(draft.airingKind), "in_point": .real(draft.inPoint), "out_point": draft.outPoint.sqlValue,
                "guide_group": draft.guideGroup.sqlValue, "guide_title": draft.guideTitle.sqlValue,
                "guide_hidden": draft.guideHidden.sqlValue, "loop": draft.loop.sqlValue]))
            airing.streamURL = nil
            return airing
        }
    }
}

struct SettingsStore {
    let db: Database

    func liveEnabled() throws -> Bool {
        try db.query("SELECT value FROM settings WHERE key = 'liveEnabled'").first?.string("value") == "true"
    }

    func setLiveEnabled(_ enabled: Bool) throws {
        try db.run("INSERT INTO settings (key, value) VALUES ('liveEnabled', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", enabled ? "true" : "false")
    }

    func appleTV() throws -> AppleTVSettings {
        guard let text = try db.query("SELECT value FROM settings WHERE key = 'appletv'").first?.string("value"),
              let settings = try? JSONDecoder().decode(AppleTVSettings.self, from: Data(text.utf8)) else {
            return AppleTVSettings()
        }
        return settings
    }

    func setAppleTV(_ settings: AppleTVSettings) throws {
        let text = String(decoding: try JSONEncoder().encode(settings), as: UTF8.self)
        try db.run("INSERT INTO settings (key, value) VALUES ('appletv', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", text)
    }
}
