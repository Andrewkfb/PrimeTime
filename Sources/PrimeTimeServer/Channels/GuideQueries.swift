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
          i.official_rating, i.overview, i.season_number, i.episode_number, s.title AS series_title, g.name AS group_name
        FROM airings a JOIN items i ON i.id = a.item_id
        LEFT JOIN items s ON s.id = i.series_id
        LEFT JOIN video_groups g ON g.id = i.video_group_id
        """

    func airing(_ row: Row) -> Airing {
        let kind = row.string("kind") ?? "movie"
        var title = row.string("title") ?? ""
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
            end: Date(timeIntervalSince1970: TimeInterval(row.int("end")!)), itemID: row.int("item_id")!, kind: kind,
            title: title, subtitle: subtitle, seriesTitle: row.string("series_title"), seasonNumber: season,
            episodeNumber: episode, year: row.int("year"), officialRating: row.string("official_rating"),
            overview: row.string("overview"), imageURL: "/api/images/items/\(row.int("item_id")!)",
            streamURL: row.string("provider_id").flatMap { provider?.streamURL(itemID: $0).absoluteString })
    }

    /// Airings overlapping `from..<to` for the channels, keyed by channel ID.
    func airings(channelIDs: [Int], from: Int, to: Int) throws -> [Int: [Airing]] {
        guard !channelIDs.isEmpty else { return [:] }
        let placeholders = channelIDs.map { _ in "?" }.joined(separator: ",")
        let rows = try db.query("\(Self.select) WHERE a.channel_id IN (\(placeholders)) AND a.end > ? AND a.start < ? ORDER BY a.channel_id, a.start",
                                channelIDs.map { $0 as SQLBindable } + [from, to])
        var result: [Int: [Airing]] = [:]
        for row in rows { result[row.int("channel_id")!, default: []].append(airing(row)) }
        return result
    }

    func upcoming(channelID: Int, after time: Int, count: Int) throws -> [Airing] {
        try db.query("\(Self.select) WHERE a.channel_id = ? AND a.end > ? ORDER BY a.start LIMIT ?", channelID, time, count).map(airing)
    }

    /// Item details for preview airings that aren't stored yet.
    func previewAirings(_ drafts: [AiringDraft], channelID: Int) throws -> [Airing] {
        try drafts.enumerated().compactMap { index, draft in
            guard let row = try db.query("""
                SELECT i.id AS item_id, i.kind, i.title, i.provider_id, i.year, i.official_rating, i.overview, i.season_number,
                  i.episode_number, s.title AS series_title, g.name AS group_name
                FROM items i LEFT JOIN items s ON s.id = i.series_id LEFT JOIN video_groups g ON g.id = i.video_group_id
                WHERE i.id = ?
                """, draft.itemID).first else { return nil }
            var airing = airing(row.merging(["airing_id": .integer(Int64(-index - 1)), "channel_id": .integer(Int64(channelID)),
                                             "start": .integer(Int64(draft.start)), "end": .integer(Int64(draft.end))]))
            airing.streamURL = nil
            return airing
        }
    }
}

struct SettingsStore {
    let db: Database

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
