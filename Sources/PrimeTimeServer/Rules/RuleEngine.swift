import Foundation

/// One library item with everything a rule can ask about, episodes filled in from their series.
struct RuleItem: Sendable {
    var id: Int
    /// movie, series, episode or video
    var kind: String
    var title: String
    var sortTitle: String
    var seriesID: Int?
    var seriesTitle: String?
    var seriesSortTitle: String?
    var videoGroupID: Int?
    var groupOrder: Int?
    var season: Int?
    var episode: Int?
    var year: Int?
    var runtimeMinutes: Double?
    var genres: [String]
    var labels: [String]
    var techTags: [String]
    var studios: [String]
    var contentRating: String?
    var score: Double?
    var criticScore: Double?
    var overview: String
    var cast: [String]
    var directors: [String]
    var writers: [String]
    var producers: [String]
    var folders: [String]
    var library: String?
    var resolution: String?
    var audioChannels: Double?
    var audioCodec: String?
    var audioLanguages: [String]
    var subtitleLanguages: [String]
    var filename: String?
    var favorite: Bool
    var played: Bool
    var dateAdded: Date?
    var released: Date?
    var lastPlayed: Date?
    var favoritedAt: Date?
    /// Can go on a channel (present, direct-playable, has a runtime).
    var playable: Bool

    var category: String {
        switch kind {
        case "movie": "Movie"
        case "series": "Show"
        case "episode": "Episode"
        default: "Video"
        }
    }
}

/// A shared immutable snapshot, invalidated by database writes; evaluating is in memory.
struct RuleIndex: Sendable {
    var items: [RuleItem]
    var byID: [Int: Int]
    var personalDataAvailable = true
    /// Playable episodes of each series in season/episode order.
    var episodesBySeries: [Int: [Int]]
    /// Playable videos of each group in filename order.
    var videosByGroup: [Int: [Int]]
    /// Every present episode and video, playable or not (for counting skipped files).
    var allEpisodesBySeries: [Int: [Int]] = [:]
    var allVideosByGroup: [Int: [Int]] = [:]

    func item(_ id: Int) -> RuleItem? { byID[id].map { items[$0] } }

    static func load(_ db: Database) throws -> RuleIndex {
        try db.withLock {
            if let cached = db.cachedRuleIndex { return cached }
            let index = try loadUncached(db)
            db.cachedRuleIndex = index
            return index
        }
    }

    /// A fresh index that bypasses and leaves alone the shared cache (the upgrade capture reads mid-migration).
    static func loadFresh(_ db: Database) throws -> RuleIndex { try loadUncached(db) }

    private static func loadUncached(_ db: Database) throws -> RuleIndex {
        let rows = try db.query("""
            SELECT i.*, s.title AS s_title, s.sort_title AS s_sort, s.genres AS s_genres, s.tags AS s_tags, s.studios AS s_studios,
              s.official_rating AS s_rating, s.community_rating AS s_score, s.critic_rating AS s_critic, s.people AS s_people,
              s.overview AS s_overview, g.name AS group_name, l.name AS library_name,
              (\(LibrarySQL.schedulable("i"))) AS is_playable
            FROM items i LEFT JOIN items s ON s.id = i.series_id LEFT JOIN video_groups g ON g.id = i.video_group_id
            LEFT JOIN libraries l ON l.id = i.library_id
            WHERE i.missing = 0 AND i.kind IN ('movie', 'series', 'episode', 'video')
            """)
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        func parseDate(_ text: String) -> Date? {
            let trimmed = text.count > 19 ? String(text.prefix(19)) + "Z" : text
            return formatter.date(from: trimmed) ?? formatter.date(from: text)
        }
        let decoder = JSONDecoder()
        func strings(_ text: String?) -> [String] {
            guard let text, let list = try? decoder.decode([String].self, from: Data(text.utf8)) else { return [] }
            return list
        }
        func people(_ text: String?) -> [ProviderPerson] {
            guard let text, let list = try? decoder.decode([ProviderPerson].self, from: Data(text.utf8)) else { return [] }
            return list
        }
        func streams(_ text: String?) -> [ProviderStream] {
            guard let text, let list = try? decoder.decode([ProviderStream].self, from: Data(text.utf8)) else { return [] }
            return list
        }
        var items: [RuleItem] = []
        items.reserveCapacity(rows.count)
        for row in rows {
            let kind = row.string("kind") ?? "movie"
            let isEpisode = kind == "episode"
            let ownPeople = people(row.string("people"))
            let allPeople = ownPeople + (isEpisode ? people(row.string("s_people")) : [])
            func named(_ types: Set<String>) -> [String] {
                var seen: Set<String> = []
                return allPeople.filter { types.contains($0.type) && seen.insert($0.name).inserted }.map(\.name)
            }
            let streamList = streams(row.string("streams"))
            let height = row.int("height")
            var resolution: String?
            if let height {
                resolution = height >= 2000 ? "4K" : height >= 1300 ? "1440p" : height >= 1000 ? "1080p" : height >= 700 ? "720p" : "SD"
            }
            var tech: [String] = []
            if let height { tech.append(height >= 2000 ? "4K" : height >= 700 ? "HD" : "SD") }
            if let codec = row.string("video_codec")?.lowercased(), codec == "hevc" || codec == "h265" { tech.append("HEVC") }
            if let channels = row.int("audio_channels") { tech.append(channels >= 8 ? "7.1" : channels >= 6 ? "5.1" : "Stereo") }
            let ownGenres = strings(row.string("genres")), ownTags = strings(row.string("tags")), ownStudios = strings(row.string("studios"))
            var folders: [String] = []
            if let group = row.string("group_name") {
                folders.append(group)
                if let relative = row.string("relative_path") {
                    let directories = relative.split(separator: "/").dropLast()
                    if !directories.isEmpty {
                        let sub = directories.joined(separator: "/")
                        folders += [group + "/" + sub, sub]
                    }
                }
            }
            func languages(_ type: String) -> [String] {
                var out: [String] = []
                for stream in streamList where stream.type == type {
                    guard let code = stream.language, code != "und" else { continue }
                    out.append(code)
                    if let name = Locale(identifier: "en").localizedString(forLanguageCode: code) { out.append(name) }
                }
                return out
            }
            let runtime = row.int64("runtime_ticks").map { Double($0) / 600_000_000 }
            items.append(RuleItem(
                id: row.int("id")!, kind: kind, title: row.string("title") ?? "", sortTitle: row.string("sort_title") ?? "",
                seriesID: row.int("series_id"), seriesTitle: kind == "series" ? row.string("title") : row.string("s_title"),
                seriesSortTitle: kind == "series" ? row.string("sort_title") : row.string("s_sort"),
                videoGroupID: row.int("video_group_id"), groupOrder: row.int("group_order"),
                season: isEpisode ? row.int("season_number") : nil, episode: isEpisode ? row.int("episode_number") : nil,
                year: row.int("year") ?? row.string("premiere_date").flatMap { Int($0.prefix(4)) },
                runtimeMinutes: kind == "series" ? nil : runtime,
                genres: ownGenres.isEmpty && isEpisode ? strings(row.string("s_genres")) : ownGenres,
                labels: ownTags + (isEpisode ? strings(row.string("s_tags")) : []),
                techTags: tech,
                studios: ownStudios.isEmpty && isEpisode ? strings(row.string("s_studios")) : ownStudios,
                contentRating: row.string("official_rating") ?? (isEpisode ? row.string("s_rating") : nil),
                score: row.double("community_rating") ?? (isEpisode ? row.double("s_score") : nil),
                criticScore: row.double("critic_rating") ?? (isEpisode ? row.double("s_critic") : nil),
                overview: row.string("overview") ?? (isEpisode ? row.string("s_overview") ?? "" : ""),
                cast: named(["Actor", "GuestStar"]), directors: named(["Director"]), writers: named(["Writer"]),
                producers: named(["Producer"]), folders: folders, library: row.string("library_name"), resolution: resolution,
                audioChannels: row.int("audio_channels").map(Double.init), audioCodec: row.string("audio_codec"),
                audioLanguages: languages("Audio"), subtitleLanguages: languages("Subtitle"),
                filename: row.string("path").map { ($0 as NSString).lastPathComponent },
                favorite: row.bool("favorite") ?? false, played: row.bool("played") ?? false,
                dateAdded: row.string("date_added").flatMap(parseDate), released: row.string("premiere_date").flatMap(parseDate),
                lastPlayed: row.string("last_played").flatMap(parseDate), favoritedAt: row.string("favorited_at").flatMap(parseDate),
                playable: row.bool("is_playable") ?? false))
        }
        var byID: [Int: Int] = [:]
        for (index, item) in items.enumerated() { byID[item.id] = index }
        var episodes: [Int: [RuleItem]] = [:], videos: [Int: [RuleItem]] = [:]
        for item in items {
            if item.kind == "episode", let series = item.seriesID { episodes[series, default: []].append(item) }
            if item.kind == "video", let group = item.videoGroupID { videos[group, default: []].append(item) }
        }
        for member in try db.query("SELECT group_id, item_id FROM video_group_members") {
            if let id = member.int("item_id"), let offset = byID[id], let group = member.int("group_id"),
               !(videos[group] ?? []).contains(where: { $0.id == id }) {
                videos[group, default: []].append(items[offset])
            }
        }
        let allEpisodes = episodes.mapValues { list in
            list.sorted { ($0.season ?? 9999, $0.episode ?? 9999, $0.sortTitle) < ($1.season ?? 9999, $1.episode ?? 9999, $1.sortTitle) }
        }
        let allVideos = videos.mapValues { list in list.sorted { ($0.groupOrder ?? .max, $0.id) < ($1.groupOrder ?? .max, $1.id) } }
        return RuleIndex(
            items: items, byID: byID, personalDataAvailable: try PersonalDataCache(db: db).state() == .ready,
            episodesBySeries: allEpisodes.mapValues { $0.filter(\.playable).map(\.id) },
            videosByGroup: allVideos.mapValues { $0.filter(\.playable).map(\.id) },
            allEpisodesBySeries: allEpisodes.mapValues { $0.map(\.id) }, allVideosByGroup: allVideos.mapValues { $0.map(\.id) })
    }

    // MARK: Evaluating

    static let kindOrder = ["movie": 0, "series": 1, "episode": 2, "video": 3]

    /// Items matching the rule among the given types, in display order. A matched show covers its episodes.
    func evaluate(_ node: RuleNode?, types: [RuleItemType], now: Date = Date()) -> [RuleItem] {
        guard let node, !types.isEmpty else { return [] }
        let kinds = Set(types.map(\.itemKind))
        var matches = items.filter { kinds.contains($0.kind) && test($0, node, now: now) }
        let shows = Set(matches.filter { $0.kind == "series" }.map(\.id))
        if !shows.isEmpty { matches.removeAll { $0.kind == "episode" && $0.seriesID.map(shows.contains) == true } }
        return matches.sorted(by: Self.displayOrder)
    }

    static func displayOrder(_ a: RuleItem, _ b: RuleItem) -> Bool {
        let ka = kindOrder[a.kind] ?? 9, kb = kindOrder[b.kind] ?? 9
        if ka != kb { return ka < kb }
        switch a.kind {
        case "episode":
            if a.seriesID != b.seriesID { return (a.seriesSortTitle ?? "", a.seriesID ?? 0) < (b.seriesSortTitle ?? "", b.seriesID ?? 0) }
            return (a.season ?? 9999, a.episode ?? 9999) < (b.season ?? 9999, b.episode ?? 9999)
        case "video":
            if a.videoGroupID != b.videoGroupID { return (a.folders.first ?? "", a.videoGroupID ?? 0) < (b.folders.first ?? "", b.videoGroupID ?? 0) }
            return (a.groupOrder ?? .max) < (b.groupOrder ?? .max)
        default:
            return (a.sortTitle, a.id) < (b.sortTitle, b.id)
        }
    }

    /// Playable items an item stands for: a show's episodes, or the item itself.
    func leaves(of item: RuleItem) -> [Int] {
        switch item.kind {
        case "series": return episodesBySeries[item.id] ?? []
        default: return item.playable ? [item.id] : []
        }
    }

    func test(_ item: RuleItem, _ node: RuleNode, now: Date) -> Bool {
        match(item, node, now: now) == true
    }

    /// Unknown personal data stays unknown through NOT. An independent true OR or false AND
    /// term can still determine the result.
    private func match(_ item: RuleItem, _ node: RuleNode, now: Date) -> Bool? {
        switch node {
        case .and(let nodes): return combine(item, nodes, decisive: false, now: now)
        case .or(let nodes): return combine(item, nodes, decisive: true, now: now)
        case .not(let inner): return match(item, inner, now: now).map { !$0 }
        case .term(let row):
            if !personalDataAvailable && (row.field == "favorite" || row.field == "watched") { return nil }
            return test(item, row, now: now)
        }
    }

    private func combine(_ item: RuleItem, _ nodes: [RuleNode], decisive: Bool, now: Date) -> Bool? {
        var complete = true
        for node in nodes {
            let result = match(item, node, now: now)
            if result == decisive { return decisive }
            if result == nil { complete = false }
        }
        return complete ? !decisive : nil
    }

    private func test(_ item: RuleItem, _ row: RuleRow, now: Date) -> Bool {
        guard let field = RuleField.byKey[row.field] else { return false }
        switch field.kind {
        case .list:
            let have = Set(listValue(item, row.field).map { $0.lowercased() })
            let want = row.value.list.map { $0.lowercased() }
            switch row.op {
            case "all": return want.allSatisfy(have.contains)
            case "not": return !want.contains(where: have.contains)
            default: return want.contains(where: have.contains)
            }
        case .number:
            guard let target = row.value.number else { return false }
            guard let value = numberValue(item, row.field) else { return row.op == "!=" }
            switch row.op {
            case "!=": return (value * 100).rounded() != (target * 100).rounded()
            case ">=": return value >= target
            case "<=": return value <= target
            case ">": return value > target
            case "<": return value < target
            default: return (value * 100).rounded() == (target * 100).rounded()
            }
        case .text:
            let values = textValues(item, row.field).map { $0.lowercased() }
            let target = row.value.text.lowercased()
            let joined = values.joined(separator: ", ")
            switch row.op {
            case "notContains": return !joined.contains(target)
            case "is": return values.contains(target)
            case "startsWith": return values.contains { $0.hasPrefix(target) }
            default: return !joined.isEmpty && joined.contains(target)
            }
        case .bool:
            let value = row.field == "watched" ? item.played : item.favorite
            return row.op == "isNot" ? !value : value
        case .days:
            guard let date = row.field == "added" ? item.dateAdded : item.released, let days = row.value.number else { return false }
            let cutoff = now.addingTimeInterval(-days * 86_400)
            return row.op == "olderThanDays" ? date < cutoff : date >= cutoff
        }
    }

    private func listValue(_ item: RuleItem, _ key: String) -> [String] {
        switch key {
        case "category": [item.category]
        case "genre": item.genres
        case "tag": item.techTags + item.labels
        case "label": item.labels
        case "contentRating": item.contentRating.map { [$0] } ?? []
        case "folder": item.folders
        case "studio": item.studios
        case "library": item.library.map { [$0] } ?? []
        case "resolution": item.resolution.map { [$0] } ?? []
        case "audioLanguage": item.audioLanguages
        case "subtitleLanguage": item.subtitleLanguages
        default: []
        }
    }

    private func numberValue(_ item: RuleItem, _ key: String) -> Double? {
        switch key {
        case "score": item.score
        case "criticScore": item.criticScore
        case "duration": item.runtimeMinutes
        case "season": item.season.map(Double.init)
        case "episode": item.episode.map(Double.init)
        case "year": item.year.map(Double.init)
        case "audioChannels": item.audioChannels
        default: nil
        }
    }

    private func textValues(_ item: RuleItem, _ key: String) -> [String] {
        switch key {
        case "showName": item.seriesTitle.map { [$0] } ?? []
        case "title": [item.title]
        case "episodeTitle": item.kind == "episode" ? [item.title] : []
        case "summary": item.overview.isEmpty ? [] : [item.overview]
        case "cast": item.cast
        case "director": item.directors
        case "writer": item.writers
        case "producer": item.producers
        case "audioCodec": item.audioCodec.map { [$0] } ?? []
        case "filename": item.filename.map { [$0] } ?? []
        default: []
        }
    }

    // MARK: Suggestions

    /// Values from the library for a field's chips and autocomplete.
    func suggestions(for key: String, limit: Int = 400, query: String = "") -> [String] {
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        var seen: Set<String> = []
        var out: [String] = []
        func matches(_ value: String) -> Bool {
            search.isEmpty || value.localizedCaseInsensitiveContains(search)
        }
        func add(_ values: [String]) {
            for value in values {
                let trimmed = value.trimmingCharacters(in: .whitespaces)
                if !trimmed.isEmpty, matches(trimmed), seen.insert(trimmed.lowercased()).inserted { out.append(trimmed) }
            }
        }
        switch key {
        case "category": return ["Movie", "Show", "Episode", "Video"].filter(matches)
        case "tag": add(["HD", "4K", "SD", "HEVC", "5.1", "7.1", "Stereo"]); items.forEach { add($0.labels) }
        case "resolution": return ["4K", "1440p", "1080p", "720p", "SD"].filter(matches)
        case "showName": items.filter { $0.kind == "series" }.forEach { add([$0.title]) }
        case "title": items.filter { $0.kind == "movie" || $0.kind == "series" }.forEach { add([$0.title]) }
        default:
            for item in items {
                switch key {
                case "genre": add(item.genres)
                case "label": add(item.labels)
                case "contentRating": add(item.contentRating.map { [$0] } ?? [])
                case "folder": add(item.folders)
                case "studio": add(item.studios)
                case "library": add(item.library.map { [$0] } ?? [])
                case "cast": add(item.cast)
                case "director": add(item.directors)
                case "writer": add(item.writers)
                case "producer": add(item.producers)
                case "audioLanguage": add(item.audioLanguages)
                case "subtitleLanguage": add(item.subtitleLanguages)
                case "audioCodec": add(item.audioCodec.map { [$0] } ?? [])
                default: break
                }
            }
        }
        let sorted = key == "folder" ? out : out.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
        return Array(sorted.prefix(limit))
    }
}
