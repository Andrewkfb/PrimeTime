import Foundation

/// Writes provider data into the cache. Call within a transaction; `stamp` marks every row touched
/// by this run so a full sync can tell what disappeared. Only used from `LibrarySync`'s actor.
final class LibraryWriter: @unchecked Sendable {
    let db: Database
    let stamp: String
    let tunerMedia: Bool
    private(set) var summary = SyncSummary()
    private var localIDs: [String: Int64] = [:]
    private var groupIDs: [String: Int64] = [:]
    private var touchedGroups: Set<Int64> = []

    static let playableKinds: [ProviderItemKind] = [.movie, .episode, .video]
    static func isSupported(_ library: ProviderLibrary) -> Bool {
        [nil, "mixed", "movies", "tvshows", "homevideos", "musicvideos"].contains(library.kind)
    }

    init(db: Database, stamp: String, tunerMedia: Bool = false) {
        self.db = db
        self.stamp = stamp
        self.tunerMedia = tunerMedia
    }

    // MARK: Full and incremental writes

    func writeFull(_ libraries: [(ProviderLibrary, [ProviderItem])], collections: [ProviderCollection]) throws {
        // Empty responses can be a provider outage or a scan in progress. Preserve the last
        // usable cache; deliberate emptying can still arrive as explicit deletion events.
        if libraries.isEmpty, try !db.query("SELECT id FROM libraries WHERE missing = 0 LIMIT 1").isEmpty {
            throw ConfigurationError("Sync returned no libraries; cached library was preserved.")
        }
        for (library, items) in libraries where items.isEmpty {
            if try !db.query("""
                SELECT i.id FROM items i JOIN libraries l ON l.id = i.library_id
                WHERE l.provider_id = ? AND i.missing = 0 LIMIT 1
                """, library.id).isEmpty {
                throw ConfigurationError("Sync returned an empty cached library; cache was preserved.")
            }
        }
        let fetchedIDs = Set(libraries.flatMap { $0.1.map(\.id) })
        var libraryIDs: [Int64] = []
        for (library, items) in libraries {
            let libraryID = try upsertLibrary(library)
            libraryIDs.append(libraryID)
            for item in Self.parentsFirst(items) {
                try upsertItem(item, library: library, libraryID: libraryID, fetchedIDs: fetchedIDs)
            }
        }
        let placeholders = libraryIDs.map { _ in "?" }.joined(separator: ",")
        try db.run("UPDATE libraries SET missing = 1 WHERE id NOT IN (\(placeholders))", libraryIDs.map { $0 as SQLBindable })

        // Anything not seen in this run has gone from the provider.
        for row in try db.query("SELECT id FROM items WHERE synced_at <> ? AND missing = 0", stamp) {
            try markMissing(row.int64("id")!)
        }
        let seenGroups = groupIDs.values.map { $0 as SQLBindable }
        try db.run("UPDATE video_groups SET missing = 1 WHERE id NOT IN (\(seenGroups.map { _ in "?" }.joined(separator: ",")))",
                   seenGroups)
        for row in try db.query("SELECT id FROM video_groups") { touchedGroups.insert(row.int64("id")!) }
        try orderGroups()
        try VideoHierarchy.rebuild(db)
        try writeCollections(collections, full: true)
    }

    /// Returns false when an item can't be placed (its series isn't cached), so the caller should
    /// run a full sync instead.
    func writeIncremental(_ items: [ProviderItem], removed: [String], collections: [ProviderCollection]) throws -> Bool {
        for id in removed {
            if let row = try db.query("SELECT id FROM items WHERE provider_id = ?", id).first {
                try markMissing(row.int64("id")!)
            }
        }
        let libraries = try cachedLibraries()
        let fetchedIDs = Set(items.map(\.id))
        for item in Self.parentsFirst(items) {
            guard let path = item.path, let (library, libraryID) = Self.library(containing: path, in: libraries) else { continue }
            if let seriesID = item.seriesID, try localID(for: seriesID) == nil { return false }
            if let seasonID = item.seasonID, try localID(for: seasonID) == nil { return false }
            try upsertItem(item, library: library, libraryID: libraryID, fetchedIDs: fetchedIDs)
        }
        let roots = touchedGroups
        try orderGroups()
        try VideoHierarchy.rebuild(db, roots: roots)
        try writeCollections(collections, full: true)
        return true
    }

    /// A watch/progress event must never rewrite metadata, paths, grouping or file flags.
    func writeUserData(_ items: [ProviderUserDataChange]) throws {
        for item in items {
            let data = item.userData
            try db.run("""
                UPDATE items SET played = ?, favorite = ?, play_count = ?, position_ticks = ?, last_played = ?,
                  favorited_at = CASE WHEN ? THEN COALESCE(favorited_at, ?) ELSE NULL END
                WHERE provider_id = ?
                """, data.played, data.favorite, data.playCount, data.positionTicks, data.lastPlayed,
                       data.favorite, stamp, item.id)
            try db.run("UPDATE video_groups SET favorite = ? WHERE provider_id = ?", data.favorite, item.id)
        }
    }

    /// The library whose folder most specifically contains `path`.
    static func library(containing path: String, in libraries: [(ProviderLibrary, Int64)]) -> (ProviderLibrary, Int64)? {
        var best: (entry: (ProviderLibrary, Int64), length: Int)?
        for entry in libraries {
            for location in entry.0.locations {
                let folder = location.hasSuffix("/") ? String(location.dropLast()) : location
                if (path == folder || path.hasPrefix(folder + "/")) && folder.count > (best?.length ?? -1) {
                    best = (entry, folder.count)
                }
            }
        }
        return best?.entry
    }

    static func parentsFirst(_ items: [ProviderItem]) -> [ProviderItem] {
        let rank: [ProviderItemKind: Int] = [.series: 0, .season: 1]
        return items.enumerated().sorted { lhs, rhs in
            let l = rank[lhs.element.kind] ?? 2, r = rank[rhs.element.kind] ?? 2
            return l != r ? l < r : lhs.offset < rhs.offset
        }.map(\.element)
    }

    // MARK: Libraries and items

    private func upsertLibrary(_ library: ProviderLibrary) throws -> Int64 {
        let locations = String(decoding: try JSONEncoder().encode(library.locations), as: UTF8.self)
        if let row = try db.query("SELECT id FROM libraries WHERE provider_id = ?", library.id).first {
            let id = row.int64("id")!
            try db.run("UPDATE libraries SET name = ?, kind = ?, locations = ?, missing = 0 WHERE id = ?",
                       library.name, library.kind, locations, id)
            return id
        }
        try db.run("INSERT INTO libraries (provider_id, name, kind, locations) VALUES (?, ?, ?, ?)",
                   library.id, library.name, library.kind, locations)
        return db.lastInsertRowID
    }

    func cachedLibraries() throws -> [(ProviderLibrary, Int64)] {
        try db.query("SELECT id, provider_id, name, kind, locations FROM libraries WHERE missing = 0").map { row in
            let locations = (try? JSONDecoder().decode([String].self, from: Data((row.string("locations") ?? "[]").utf8))) ?? []
            return (ProviderLibrary(id: row.string("provider_id")!, name: row.string("name")!, kind: row.string("kind"),
                                    locations: locations), row.int64("id")!)
        }
    }

    private func localID(for providerID: String) throws -> Int64? {
        if let id = localIDs[providerID] { return id }
        let id = try db.query("SELECT id FROM items WHERE provider_id = ?", providerID).first?.int64("id")
        if let id { localIDs[providerID] = id }
        return id
    }

    private func groupID(for placement: VideoGroupPlacement, libraryID: Int64) throws -> Int64 {
        if let id = groupIDs[placement.path] { return id }
        let id: Int64
        if let row = try db.query("SELECT id FROM video_groups WHERE path = ?", placement.path).first {
            id = row.int64("id")!
            try db.run("UPDATE video_groups SET name = ?, library_id = ?, missing = 0 WHERE id = ?",
                       placement.name, libraryID, id)
        } else {
            try db.run("INSERT INTO video_groups (library_id, name, path) VALUES (?, ?, ?)",
                       libraryID, placement.name, placement.path)
            id = db.lastInsertRowID
        }
        try db.run("UPDATE video_groups SET root_id = id, parent_id = NULL WHERE id = ?", id)
        groupIDs[placement.path] = id
        return id
    }

    private func upsertItem(_ item: ProviderItem, library: ProviderLibrary, libraryID: Int64, fetchedIDs: Set<String>) throws {
        var existing = try db.query("SELECT id, faststart, faststart_size, video_group_id FROM items WHERE provider_id = ?", item.id).first
        if existing == nil, let path = item.path {
            // Jellyfin derives IDs from paths and issues new ones when a library is re-created or a file
            // moves. Keep channel references: first by the same path, then by the same file name and size
            // (a moved file).
            var candidates = try db.query(
                "SELECT id, provider_id, faststart, faststart_size, video_group_id FROM items WHERE path = ? AND kind = ? AND synced_at <> ?",
                path, item.kind.rawValue, stamp)
            if candidates.isEmpty, let size = item.fileSize {
                let name = "%/" + LibraryQueries.likeEscaped((path as NSString).lastPathComponent)
                candidates = try db.query("""
                    SELECT id, provider_id, faststart, faststart_size, video_group_id FROM items
                    WHERE kind = ? AND file_size = ? AND path LIKE ? ESCAPE '\\' AND synced_at <> ?
                    """, item.kind.rawValue, size, name, stamp)
            }
            if let candidate = candidates.first(where: { !fetchedIDs.contains($0.string("provider_id") ?? "") }) {
                existing = candidate
                summary.relinked += 1
            }
        }

        if let previous = existing?.int64("video_group_id") { touchedGroups.insert(previous) }
        var groupID: Int64?
        var relativePath: String?
        if item.kind == .video, library.isVideoLibrary, let path = item.path,
           let placement = videoGroupPlacement(path: path, library: library) {
            groupID = try self.groupID(for: placement, libraryID: libraryID)
            relativePath = placement.relativePath
            touchedGroups.insert(groupID!)
        }
        // A faststart result belongs to one file size; a replaced file is probed again.
        var faststart = existing?.bool("faststart")
        var faststartSize = existing?.int64("faststart_size")
        if faststartSize == nil || faststartSize != item.fileSize {
            faststart = nil
            faststartSize = nil
        }
        let playable = Self.playableKinds.contains(item.kind)
        let problems = playable
            ? Eligibility.problems(path: item.path, container: item.container, streams: item.streams,
                                   missing: false, faststart: faststart, tunerMedia: tunerMedia, runtimeTicks: item.runtimeTicks)
            : []
        let video = Eligibility.defaultStream("Video", in: item.streams)
        let audio = Eligibility.defaultStream("Audio", in: item.streams)
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let json = { (value: any Encodable) in String(decoding: (try? encoder.encode(value)) ?? Data("null".utf8), as: UTF8.self) }

        let columns: [(String, SQLBindable)] = [
            ("provider_id", item.id), ("kind", item.kind.rawValue), ("library_id", libraryID), ("path", item.path),
            ("title", item.title), ("sort_title", sortTitle(item)), ("overview", item.overview), ("year", item.year),
            ("premiere_date", item.premiereDate), ("official_rating", item.officialRating),
            ("community_rating", item.communityRating), ("critic_rating", item.criticRating),
            ("series_id", try item.seriesID.flatMap(localID(for:))), ("season_id", try item.seasonID.flatMap(localID(for:))),
            ("season_number", item.seasonNumber), ("episode_number", item.episodeNumber),
            ("video_group_id", groupID), ("relative_path", relativePath),
            ("runtime_ticks", item.runtimeTicks), ("file_size", item.fileSize), ("container", item.container),
            ("video_codec", video?.codec), ("video_profile", video?.profile), ("width", video?.width), ("height", video?.height),
            ("audio_codec", audio?.codec), ("audio_channels", audio?.channels),
            ("streams", json(item.streams)), ("people", json(item.people)), ("genres", json(item.genres)),
            ("tags", json(item.tags)), ("studios", json(item.studios)), ("provider_ids", json(item.providerIDs)), ("image_tag", item.imageTag),
            ("date_added", item.dateAdded), ("played", item.userData.played), ("favorite", item.userData.favorite),
            ("play_count", item.userData.playCount), ("position_ticks", item.userData.positionTicks),
            ("last_played", item.userData.lastPlayed), ("missing", false),
            ("problems", problems.map(\.rawValue).joined(separator: ",")),
            ("faststart", faststart), ("faststart_size", faststartSize), ("synced_at", stamp),
        ]
        let id: Int64
        if let existing, let existingID = existing.int64("id") {
            let assignments = columns.map { "\($0.0) = ?" }.joined(separator: ", ")
            try db.run("UPDATE items SET \(assignments) WHERE id = ?", columns.map(\.1) + [existingID])
            id = existingID
        } else {
            let names = columns.map(\.0).joined(separator: ", ")
            let placeholders = columns.map { _ in "?" }.joined(separator: ", ")
            try db.run("INSERT INTO items (\(names)) VALUES (\(placeholders))", columns.map(\.1))
            id = db.lastInsertRowID
        }
        localIDs[item.id] = id
        // Jellyfin doesn't say when something became a favorite, so the first sync that sees it does.
        try db.run("UPDATE items SET favorited_at = CASE WHEN favorite = 1 THEN COALESCE(favorited_at, ?) ELSE NULL END WHERE id = ?",
                   stamp, id)
    }

    private func sortTitle(_ item: ProviderItem) -> String {
        // Jellyfin's SortName drops articles and pads numbers; fine for titles, but video groups sort
        // by filename separately.
        (item.sortTitle?.isEmpty == false ? item.sortTitle! : item.title).lowercased()
    }

    private func markMissing(_ id: Int64) throws {
        guard let row = try db.query("SELECT kind, problems, video_group_id FROM items WHERE id = ?", id).first else { return }
        var problems = Set((row.string("problems") ?? "").split(separator: ",").compactMap { MediaProblem(rawValue: String($0)) })
        if let kind = row.string("kind"), Self.playableKinds.map(\.rawValue).contains(kind) { problems.insert(.missing) }
        try db.run("UPDATE items SET missing = 1, problems = ?, group_order = NULL WHERE id = ?",
                   problems.sorted().map(\.rawValue).joined(separator: ","), id)
        if let group = row.int64("video_group_id") { touchedGroups.insert(group) }
        summary.missing += 1
    }

    /// Numbers each group's present videos by filename.
    private func orderGroups() throws {
        for group in touchedGroups {
            let rows = try db.query("SELECT id, relative_path FROM items WHERE video_group_id = ? AND missing = 0", group)
            let byPath = Dictionary(rows.map { ($0.string("relative_path") ?? "", $0.int64("id")!) }, uniquingKeysWith: { a, _ in a })
            for (index, path) in videoGroupOrder(Array(byPath.keys)).enumerated() {
                try db.run("UPDATE items SET group_order = ? WHERE id = ?", index, byPath[path]!)
            }
        }
        touchedGroups = []
    }

    // MARK: Collections

    private func writeCollections(_ collections: [ProviderCollection], full: Bool) throws {
        var seen: [Int64] = []
        for collection in collections {
            let id: Int64
            if let row = try db.query("SELECT id FROM provider_collections WHERE provider_id = ?", collection.id).first {
                id = row.int64("id")!
                try db.run("UPDATE provider_collections SET title = ?, sort_title = ?, overview = ?, image_tag = ?, missing = 0 WHERE id = ?",
                           collection.title, (collection.sortTitle ?? collection.title).lowercased(), collection.overview,
                           collection.imageTag, id)
            } else {
                try db.run("INSERT INTO provider_collections (provider_id, title, sort_title, overview, image_tag) VALUES (?, ?, ?, ?, ?)",
                           collection.id, collection.title, (collection.sortTitle ?? collection.title).lowercased(),
                           collection.overview, collection.imageTag)
                id = db.lastInsertRowID
            }
            seen.append(id)
            try db.run("DELETE FROM provider_collection_items WHERE collection_id = ?", id)
            var position = 0
            for member in collection.itemIDs {
                guard let itemID = try localID(for: member) else { continue }
                try db.run("INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (?, ?, ?)",
                           id, position, itemID)
                position += 1
            }
        }
        if full {
            try db.run("UPDATE provider_collections SET missing = 1 WHERE id NOT IN (\(seen.map { _ in "?" }.joined(separator: ",")))",
                       seen.map { $0 as SQLBindable })
        }
    }

    // MARK: Faststart

    struct ProbeCandidate: Sendable {
        var id: Int64
        var providerID: String
    }

    /// Present, direct-playable items whose faststart state is unknown for their current file size.
    func probeCandidates() throws -> [ProbeCandidate] {
        try db.query("""
            SELECT id, provider_id, problems, path FROM items
            WHERE kind IN ('movie', 'episode', 'video') AND missing = 0 AND faststart IS NULL
            ORDER BY id
            """).compactMap { row in
            let problems = (row.string("problems") ?? "").split(separator: ",").compactMap { MediaProblem(rawValue: String($0)) }
            guard !problems.contains(where: \.blocksPlayback),
                  Eligibility.mp4Path(row.string("path")) else { return nil }
            return ProbeCandidate(id: row.int64("id")!, providerID: row.string("provider_id")!)
        }
    }

    func recordProbe(itemID: Int64, result: FaststartProbe.Result) throws {
        guard let row = try db.query("SELECT path, container, streams, missing, file_size, runtime_ticks FROM items WHERE id = ?", itemID).first
        else { return }
        let streams = (try? JSONDecoder().decode([ProviderStream].self, from: Data((row.string("streams") ?? "[]").utf8))) ?? []
        let problems = Eligibility.problems(path: row.string("path"), container: row.string("container"), streams: streams,
                                            missing: row.bool("missing") ?? false, faststart: result.faststart,
                                            tunerMedia: tunerMedia, runtimeTicks: row.int64("runtime_ticks"))
        let size = row.int64("file_size") ?? result.fileSize
        try db.run("UPDATE items SET faststart = ?, faststart_size = ?, file_size = ?, problems = ? WHERE id = ?",
                   result.faststart, size, size, problems.map(\.rawValue).joined(separator: ","), itemID)
    }

    // MARK: Summary

    func counts(_ summary: SyncSummary) throws -> SyncSummary {
        var summary = summary
        for row in try db.query("SELECT kind, COUNT(*) AS n FROM items WHERE missing = 0 GROUP BY kind") {
            let n = row.int("n") ?? 0
            switch row.string("kind") {
            case "movie": summary.movies = n
            case "series": summary.series = n
            case "episode": summary.episodes = n
            case "video": summary.videos = n
            default: break
            }
        }
        summary.videoGroups = try db.query("SELECT COUNT(*) AS n FROM video_groups WHERE missing = 0").first?.int("n") ?? 0
        summary.collections = try db.query("SELECT COUNT(*) AS n FROM provider_collections WHERE missing = 0").first?.int("n") ?? 0
        summary.flagged = try db.query("SELECT COUNT(*) AS n FROM items WHERE problems NOT IN ('', 'faststart')").first?.int("n") ?? 0
        summary.slow = try db.query("SELECT COUNT(*) AS n FROM items WHERE problems = 'faststart'").first?.int("n") ?? 0
        return summary
    }
}
