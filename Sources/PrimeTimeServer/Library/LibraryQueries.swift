import Foundation
import Hummingbird

// Read side of the library cache for the admin API.

struct LibraryCounts: Codable, Sendable, Equatable {
    var movies = 0
    var series = 0
    var episodes = 0
    var videos = 0
    var playable = 0
    var videoGroups = 0
    var collections = 0
    var flagged = 0
    var slow = 0
    var missing = 0
}

struct CachedLibrary: Codable, Sendable {
    var id: Int
    var providerID: String
    var name: String
    var kind: String?
    var locations: [String]
}

struct LibraryOverview: ResponseCodable, Sendable {
    var configured: Bool
    var webhookEnabled: Bool
    var sync: SyncStatus
    var counts: LibraryCounts
    var libraries: [CachedLibrary]
    var genres: [String]
}

/// One card or table row in the library browser.
struct LibraryEntry: Codable, Sendable, Equatable {
    var id: Int
    /// movie, series, episode, video or videoGroup
    var kind: String
    var title: String
    var subtitle: String?
    var year: Int?
    var runtimeTicks: Int64?
    var officialRating: String?
    var communityRating: Double?
    var genres: [String]
    var container: String?
    var video: String?
    var audio: String?
    var dateAdded: String?
    /// ok, unchecked, slow, flagged or missing
    var status: String
    var problems: [String]
    var imageURL: String?
    var count: Int?
    // Flagged tab only.
    var path: String?
    var problemSummaries: [String]?
    var advice: String?
    var fixCommand: String?
    var usedBy: [String]?
}

struct LibraryPage: ResponseCodable, Sendable {
    var total: Int
    var offset: Int
    var entries: [LibraryEntry]
}

struct ProblemInfo: Codable, Sendable {
    var code: String
    var summary: String
}

struct EpisodeGroup: Codable, Sendable {
    var season: Int?
    var title: String
    var episodes: [LibraryEntry]
}

struct ItemDetail: ResponseCodable, Sendable {
    var entry: LibraryEntry
    var overview: String?
    var path: String?
    var providerID: String
    var providerURL: String?
    var libraryName: String?
    var premiereDate: String?
    var criticRating: Double?
    var seasonNumber: Int?
    var episodeNumber: Int?
    var seriesID: Int?
    var seriesTitle: String?
    var videoGroupID: Int?
    var videoGroupName: String?
    var relativePath: String?
    var fileSize: Int64?
    var faststart: Bool?
    var people: [ProviderPerson]
    var tags: [String]
    var streams: [ProviderStream]
    var problems: [ProblemInfo]
    var advice: String?
    var fixCommand: String?
    var played: Bool
    var favorite: Bool
    var personalDataAvailable: Bool
    /// Channels that use this item (M2).
    var usedBy: [String]
    var seasons: [EpisodeGroup]?
    var possibleSeriesFolderMismatch: Bool? = nil
}

struct VideoGroupDetail: ResponseCodable, Sendable {
    var entry: LibraryEntry
    var path: String
    var libraryName: String
    /// Merged subfolders, relative to the group folder.
    var subfolders: [String]
    var folders: [LibraryEntry] = []
    var parentID: Int? = nil
    var videos: [LibraryEntry]
    var usedBy: [String]
}

enum LibraryTab: String {
    case movies, shows, videos, flagged
}

struct LibraryQueries {
    let db: Database

    static let sorts: [String: String] = [
        "title": "sort_title ASC", "added": "date_added DESC", "year": "year DESC, sort_title ASC",
        "runtime": "runtime_ticks DESC", "rating": "community_rating DESC, sort_title ASC",
    ]

    func counts() throws -> LibraryCounts {
        var counts = LibraryCounts()
        for row in try db.query("""
            SELECT kind, COUNT(*) AS n,
                   SUM(\(LibrarySQL.schedulable())) AS playable
            FROM items WHERE missing = 0 GROUP BY kind
            """) {
            let n = row.int("n") ?? 0
            counts.playable += row.int("playable") ?? 0
            switch row.string("kind") {
            case "movie": counts.movies = n
            case "series": counts.series = n
            case "episode": counts.episodes = n
            case "video": counts.videos = n
            default: break
            }
        }
        counts.videoGroups = try db.query("SELECT COUNT(*) AS n FROM video_groups WHERE missing = 0").first?.int("n") ?? 0
        counts.collections = try db.query("SELECT COUNT(*) AS n FROM provider_collections WHERE missing = 0").first?.int("n") ?? 0
        for item in try db.query("SELECT problems, missing FROM items WHERE problems <> ''") {
            let problems = Self.problems(item.string("problems"))
            if item.bool("missing") == true { counts.missing += 1 }
            if problems.contains(where: \.blocksPlayback) { counts.flagged += 1 } else if problems.contains(.faststart) { counts.slow += 1 }
        }
        return counts
    }

    func libraries() throws -> [CachedLibrary] {
        try db.query("SELECT id, provider_id, name, kind, locations FROM libraries WHERE missing = 0 ORDER BY name").map {
            CachedLibrary(id: $0.int("id")!, providerID: $0.string("provider_id")!, name: $0.string("name")!,
                          kind: $0.string("kind"), locations: Self.decode([String].self, $0.string("locations")) ?? [])
        }
    }

    func genres() throws -> [String] {
        try db.query("""
            SELECT DISTINCT value AS genre FROM items, json_each(items.genres)
            WHERE missing = 0 AND kind IN ('movie', 'series', 'video') ORDER BY value COLLATE NOCASE
            """).compactMap { $0.string("genre") }
    }

    // MARK: Lists

    func page(tab: LibraryTab, search: String?, genre: String?, sort: String?, offset: Int, limit: Int) throws -> LibraryPage {
        if tab == .videos { return try videoGroups(search: search, offset: offset, limit: limit) }
        var conditions: [String] = []
        var values: [SQLBindable] = []
        switch tab {
        case .movies: conditions.append("kind = 'movie' AND missing = 0")
        case .shows: conditions.append("kind = 'series' AND missing = 0")
        case .flagged: conditions.append("kind IN ('movie', 'episode', 'video') AND problems <> ''")
        case .videos: break
        }
        if let search, !search.isEmpty {
            conditions.append("title LIKE ? ESCAPE '\\'")
            values.append("%" + Self.likeEscaped(search) + "%")
        }
        if let genre, !genre.isEmpty {
            conditions.append("EXISTS (SELECT 1 FROM json_each(items.genres) WHERE value = ?)")
            values.append(genre)
        }
        let whereClause = conditions.joined(separator: " AND ")
        let order = tab == .flagged ? "missing DESC, sort_title ASC" : (Self.sorts[sort ?? "title"] ?? Self.sorts["title"]!)
        let total = try db.query("SELECT COUNT(*) AS n FROM items WHERE \(whereClause)", values).first?.int("n") ?? 0
        let rows = try db.query("""
            SELECT items.*,
              \(LibrarySQL.seriesCounts),
              (SELECT title FROM items s WHERE s.id = items.series_id) AS series_title
            FROM items WHERE \(whereClause) ORDER BY \(order) LIMIT ? OFFSET ?
            """, values + [limit, offset])
        return LibraryPage(total: total, offset: offset, entries: rows.map { row in
            var entry = entry(row)
            if tab == .flagged { addFix(to: &entry, row: row) }
            return entry
        })
    }

    private func addFix(to entry: inout LibraryEntry, row: Row) {
        let problems = Self.problems(row.string("problems"))
        let streams = Self.decode([ProviderStream].self, row.string("streams")) ?? []
        entry.path = row.string("path")
        entry.problemSummaries = problems.map(\.summary)
        entry.advice = Eligibility.advice(for: problems)
        entry.fixCommand = entry.path.flatMap { Eligibility.fixCommand(path: $0, problems: problems, streams: streams) }
        // Channels using it directly, through its show or through its video group.
        entry.usedBy = (try? db.query("""
            SELECT DISTINCT c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
            WHERE (e.kind = ? AND e.ref_id = ?) OR (e.kind = 'series' AND e.ref_id = ?) OR (e.kind = 'videoGroup' AND e.ref_id IN (SELECT group_id FROM video_group_members WHERE item_id = ?))
            ORDER BY c.number
            """, row.string("kind"), row.int("id"), row.int("series_id"), row.int("id")))?
            .map { "\($0.int("number")!) \($0.string("name")!)" } ?? []
    }

    private func videoGroups(search: String?, offset: Int, limit: Int) throws -> LibraryPage {
        var condition = "g.missing = 0"
        var values: [SQLBindable] = []
        if let search, !search.isEmpty {
            condition += " AND (g.name LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM items v WHERE v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0 AND v.title LIKE ? ESCAPE '\\'))"
            let pattern = "%" + Self.likeEscaped(search) + "%"
            values += [pattern, pattern]
        }
        let total = try db.query("SELECT COUNT(*) AS n FROM video_groups g WHERE \(condition)", values).first?.int("n") ?? 0
        let rows = try db.query("""
            SELECT g.id, g.name, l.name AS library_name,
              COUNT(v.id) AS videos, SUM(v.runtime_ticks) AS runtime, MAX(v.date_added) AS added,
              SUM(CASE WHEN v.problems NOT IN ('', 'faststart') THEN 1 ELSE 0 END) AS flagged,
              SUM(CASE WHEN v.problems = 'faststart' THEN 1 ELSE 0 END) AS slow,
              \(LibrarySQL.firstVideo)
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            LEFT JOIN items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0
            WHERE \(condition) GROUP BY g.id ORDER BY g.name COLLATE NOCASE LIMIT ? OFFSET ?
            """, values + [limit, offset])
        return LibraryPage(total: total, offset: offset, entries: rows.map(groupEntry))
    }

    private func groupEntry(_ row: Row) -> LibraryEntry {
        let videos = row.int("videos") ?? 0
        let flagged = row.int("flagged") ?? 0
        return LibraryEntry(
            id: row.int("id")!, kind: "videoGroup", title: row.string("name") ?? "", subtitle: row.string("library_name"),
            runtimeTicks: row.int64("runtime"), genres: [], dateAdded: row.string("added"),
            status: flagged > 0 ? "flagged" : (row.int("slow") ?? 0) > 0 ? "slow" : "ok", problems: [],
            imageURL: row.int("first_video").map { "/api/images/items/\($0)" }, count: videos)
    }

    func entry(_ row: Row) -> LibraryEntry {
        let kind = row.string("kind") ?? "movie"
        let problems = Self.problems(row.string("problems"))
        var subtitle: String?
        var runtime = row.int64("runtime_ticks")
        var count: Int?
        var status = Self.status(problems: problems, faststart: row.bool("faststart"), kind: kind, path: row.string("path"))
        switch kind {
        case "series":
            count = row.int("episode_count")
            runtime = row.int64("series_runtime")
            subtitle = count.map { $0 == 1 ? "1 episode" : "\($0) episodes" }
            if (row.int("flagged_episodes") ?? 0) > 0 {
                status = "flagged"
            } else if (row.int("slow_episodes") ?? 0) > 0 {
                status = "slow"
            }
        case "episode":
            let code = [row.int("season_number").map { "S\($0)" }, row.int("episode_number").map { "E\($0)" }]
                .compactMap { $0 }.joined()
            subtitle = [row.string("series_title"), code.isEmpty ? nil : code].compactMap { $0 }.joined(separator: " · ")
        case "video":
            subtitle = row.string("relative_path")
        default: break
        }
        let hasImage = row.string("image_tag") != nil
        return LibraryEntry(
            id: row.int("id")!, kind: kind, title: row.string("title") ?? "", subtitle: subtitle, year: row.int("year"),
            runtimeTicks: runtime, officialRating: row.string("official_rating"),
            communityRating: row.double("community_rating"),
            genres: Self.decode([String].self, row.string("genres")) ?? [], container: row.string("container"),
            video: Self.videoLabel(codec: row.string("video_codec"), height: row.int("height")),
            audio: Self.audioLabel(codec: row.string("audio_codec"), channels: row.int("audio_channels")),
            dateAdded: row.string("date_added"), status: status, problems: problems.map(\.rawValue),
            imageURL: hasImage || kind == "episode" ? "/api/images/items/\(row.int("id")!)" : nil, count: count)
    }

    // MARK: Details

    func item(id: Int, provider: (any LibraryProvider)?) throws -> ItemDetail? {
        guard let row = try db.query("""
            SELECT items.*, l.name AS library_name, s.title AS series_title, g.name AS group_name,
              \(LibrarySQL.seriesCounts)
            FROM items
            LEFT JOIN libraries l ON l.id = items.library_id
            LEFT JOIN items s ON s.id = items.series_id
            LEFT JOIN video_groups g ON g.id = items.video_group_id
            WHERE items.id = ? AND items.kind <> 'season'
            """, id).first else { return nil }
        let problems = Self.problems(row.string("problems"))
        let streams = Self.decode([ProviderStream].self, row.string("streams")) ?? []
        let providerID = row.string("provider_id")!
        let path = row.string("path")
        var seasons: [EpisodeGroup]?
        var possibleSeriesFolderMismatch: Bool?
        if row.string("kind") == "series" {
            let episodes = try db.query("""
                SELECT items.*, NULL AS series_title FROM items
                WHERE series_id = ? AND kind = 'episode'
                ORDER BY missing, COALESCE(season_number, 9999), COALESCE(episode_number, 9999), sort_title
                """, id)
            var groups: [EpisodeGroup] = []
            for episode in episodes {
                let season = episode.int("season_number")
                if groups.last?.season != season || groups.isEmpty {
                    groups.append(EpisodeGroup(season: season, title: season.map { $0 == 0 ? "Specials" : "Season \($0)" } ?? "Episodes", episodes: []))
                }
                groups[groups.count - 1].episodes.append(entry(episode))
            }
            seasons = groups
            if let path, Self.hasSeparateSeasonTrees(seriesPath: path, episodes: episodes) {
                possibleSeriesFolderMismatch = true
            }
        }
        return ItemDetail(
            entry: entry(row), overview: row.string("overview"), path: path, providerID: providerID,
            providerURL: provider?.webURL(itemID: providerID).absoluteString, libraryName: row.string("library_name"),
            premiereDate: row.string("premiere_date"), criticRating: row.double("critic_rating"),
            seasonNumber: row.int("season_number"), episodeNumber: row.int("episode_number"),
            seriesID: row.int("series_id"), seriesTitle: row.string("series_title"),
            videoGroupID: row.int("video_group_id"), videoGroupName: row.string("group_name"),
            relativePath: row.string("relative_path"), fileSize: row.int64("file_size"), faststart: row.bool("faststart"),
            people: Self.decode([ProviderPerson].self, row.string("people")) ?? [],
            tags: Self.decode([String].self, row.string("tags")) ?? [], streams: streams,
            problems: problems.map { ProblemInfo(code: $0.rawValue, summary: $0.summary) },
            advice: problems.isEmpty ? nil : Eligibility.advice(for: problems),
            fixCommand: path.flatMap { Eligibility.fixCommand(path: $0, problems: problems, streams: streams) },
            played: row.bool("played") ?? false, favorite: row.bool("favorite") ?? false,
            personalDataAvailable: try PersonalDataCache(db: db).state() == .ready, usedBy: [], seasons: seasons,
            possibleSeriesFolderMismatch: possibleSeriesFolderMismatch)
    }

    /// Two distinct subfolders with season directories suggest that a series record is a category.
    private static func hasSeparateSeasonTrees(seriesPath: String, episodes: [Row]) -> Bool {
        func components(_ path: String) -> [Substring] { path.split { $0 == "/" || $0 == "\\" } }
        func isSeason(_ component: Substring) -> Bool {
            let name = component.lowercased()
            if name.hasPrefix("season ") { return Int(name.dropFirst(7)) != nil }
            return name.hasPrefix("s") && Int(name.dropFirst()) != nil
        }

        let root = components(seriesPath)
        guard !root.isEmpty else { return false }
        var branches: Set<Substring> = []
        for episode in episodes where episode.bool("missing") != true {
            guard let path = episode.string("path") else { continue }
            let parts = components(path)
            guard parts.starts(with: root) else { continue }
            let folders = parts.dropFirst(root.count).dropLast()
            guard let branch = folders.first, !isSeason(branch),
                  folders.dropFirst().contains(where: isSeason) else { continue }
            branches.insert(branch)
            if branches.count > 1 { return true }
        }
        return false
    }

    func videoGroup(id: Int) throws -> VideoGroupDetail? {
        guard let group = try db.query("""
            SELECT g.id, g.name, g.path, g.parent_id, l.name AS library_name,
              COUNT(v.id) AS videos, SUM(v.runtime_ticks) AS runtime, MAX(v.date_added) AS added,
              SUM(CASE WHEN v.problems NOT IN ('', 'faststart') THEN 1 ELSE 0 END) AS flagged,
              SUM(CASE WHEN v.problems = 'faststart' THEN 1 ELSE 0 END) AS slow,
              \(LibrarySQL.firstVideo)
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            LEFT JOIN items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0
            WHERE g.id = ? GROUP BY g.id
            """, id).first, group.int("id") != nil else { return nil }
        let videos = try db.query("""
            SELECT items.*, NULL AS series_title FROM items WHERE id IN (SELECT item_id FROM video_group_members WHERE group_id = ?)
            ORDER BY missing, group_order, relative_path
            """, id).map(entry)
        let subfolders = Set(videos.compactMap { video -> String? in
            guard let path = video.subtitle, path.contains("/") else { return nil }
            return (path as NSString).deletingLastPathComponent
        }).sorted(by: naturalLess)
        return VideoGroupDetail(entry: groupEntry(group), path: group.string("path") ?? "",
                                libraryName: group.string("library_name") ?? "", subfolders: subfolders,
                                folders: try db.query("SELECT id, name FROM video_groups WHERE parent_id = ? AND missing = 0 ORDER BY name", id).map(groupEntry),
                                parentID: group.int("parent_id"), videos: videos, usedBy: [])
    }

    func imageSource(itemID: Int) throws -> (providerID: String, tag: String?)? {
        guard let row = try db.query("""
            SELECT items.provider_id, items.image_tag, items.kind, s.provider_id AS series_provider_id, s.image_tag AS series_tag
            FROM items LEFT JOIN items s ON s.id = items.series_id WHERE items.id = ?
            """, itemID).first else { return nil }
        if row.string("image_tag") == nil, let series = row.string("series_provider_id") {
            return (series, row.string("series_tag"))
        }
        return (row.string("provider_id")!, row.string("image_tag"))
    }

    // MARK: Helpers

    static func status(problems: [MediaProblem], faststart: Bool?, kind: String, path: String? = nil) -> String {
        if problems.contains(.missing) { return "missing" }
        if problems.contains(where: \.blocksPlayback) { return "flagged" }
        if problems.contains(.faststart) { return "slow" }
        if faststart == nil && LibraryWriter.playableKinds.map(\.rawValue).contains(kind)
            && (path == nil || Eligibility.mp4Path(path)) { return "unchecked" }
        return "ok"
    }

    static func problems(_ text: String?) -> [MediaProblem] {
        (text ?? "").split(separator: ",").compactMap { MediaProblem(rawValue: String($0)) }
    }

    static func decode<T: Decodable>(_ type: T.Type, _ text: String?) -> T? {
        guard let text else { return nil }
        return try? JSONDecoder().decode(T.self, from: Data(text.utf8))
    }

    static func likeEscaped(_ text: String) -> String {
        text.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "%", with: "\\%")
            .replacingOccurrences(of: "_", with: "\\_")
    }

    static func videoLabel(codec: String?, height: Int?) -> String? {
        guard let codec else { return nil }
        let name = ["h264": "H.264", "hevc": "HEVC", "av1": "AV1", "vp9": "VP9", "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2"][codec.lowercased()]
            ?? codec.uppercased()
        guard let height else { return name }
        let resolution = height >= 2000 ? "4K" : height >= 1000 ? "1080p" : height >= 700 ? "720p" : "\(height)p"
        return "\(name) \(resolution)"
    }

    static func audioLabel(codec: String?, channels: Int?) -> String? {
        guard let codec else { return nil }
        let name = ["aac": "AAC", "ac3": "AC3", "eac3": "EAC3", "dts": "DTS", "truehd": "TrueHD", "flac": "FLAC",
                    "mp3": "MP3", "opus": "Opus"][codec.lowercased()] ?? codec.uppercased()
        guard let channels else { return name }
        let layout = channels == 1 ? "Mono" : channels == 2 ? "2.0" : channels == 6 ? "5.1" : channels == 8 ? "7.1" : "\(channels)ch"
        return "\(name) \(layout)"
    }
}
