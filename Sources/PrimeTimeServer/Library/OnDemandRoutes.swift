import Foundation
import Hummingbird
import PrimeTimeCore

extension OnDemandHome: ResponseEncodable {}
extension OnDemandDetail: ResponseEncodable {}
extension OnDemandItem: ResponseEncodable {}

private struct CourseSetting: Codable { var numbered: Bool }

/// TV library endpoints use the synced cache for browsing and Jellyfin for the actual stream and user writes.
func addOnDemandRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db
    let library = OnDemandQueries(db: db, provider: services.provider)

    api.get("ondemand") { _, _ -> OnDemandHome in try library.home() }

    api.get("ondemand/:kind/:id") { _, context -> OnDemandDetail in
        let kind = try context.parameters.require("kind", as: String.self)
        let id = try context.parameters.require("id", as: Int.self)
        guard let detail = try library.detail(kind: kind, id: id) else { throw HTTPError(.notFound) }
        return detail
    }

    api.put("ondemand/items/:id/favorite") { request, context -> OnDemandItem in
        let id = try context.parameters.require("id", as: Int.self)
        let body = try await request.decode(as: FavoriteRequest.self, context: context)
        guard let row = try db.query("SELECT provider_id FROM items WHERE id = ? AND missing = 0", id).first,
              let providerID = row.string("provider_id") else { throw HTTPError(.notFound) }
        let provider = try requireProvider(services.provider)
        try await upstream { try await provider.setFavorite(itemID: providerID, favorite: body.favorite) }
        if try PersonalDataCache(db: db).containsViewerData(for: provider) {
            try db.run("UPDATE items SET favorite = ?, favorited_at = ? WHERE id = ?", body.favorite ? 1 : 0,
                       body.favorite ? isoNow() : nil as String?, id)
        }
        guard var item = try library.item(id: id) else { throw HTTPError(.notFound) }
        item.favorite = body.favorite
        return item
    }

    api.put("ondemand/:kind/:id/favorite") { request, context -> OnDemandItem in
        let kind = try context.parameters.require("kind", as: String.self)
        let id = try context.parameters.require("id", as: Int.self)
        let body = try await request.decode(as: FavoriteRequest.self, context: context)
        let table: String
        switch kind {
        case "primeCollection": table = "collections"
        case "videoGroup":
            table = "video_groups"
            if let providerID = try db.query("SELECT provider_id FROM video_groups WHERE id = ?", id).first?.string("provider_id") {
                let provider = try requireProvider(services.provider)
                try await upstream { try await provider.setFavorite(itemID: providerID, favorite: body.favorite) }
                if try !PersonalDataCache(db: db).containsViewerData(for: provider) {
                    guard var detail = try library.detail(kind: kind, id: id) else { throw HTTPError(.notFound) }
                    detail.item.favorite = body.favorite
                    return detail.item
                }
            }
        default: throw HTTPError(.badRequest, message: "This favorite belongs to Jellyfin.")
        }
        guard try db.run("UPDATE \(table) SET favorite = ? WHERE id = ?", body.favorite ? 1 : 0, id) > 0,
              let detail = try library.detail(kind: kind, id: id) else { throw HTTPError(.notFound) }
        return detail.item
    }

    api.post("ondemand/items/:id/playback") { request, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        let event = try await request.decode(as: OnDemandPlaybackEvent.self, context: context)
        guard let row = try db.query("SELECT provider_id, runtime_ticks FROM items WHERE id = ? AND missing = 0", id).first,
              let providerID = row.string("provider_id") else { throw HTTPError(.notFound) }
        let provider = try requireProvider(services.provider)
        let duration = row.int64("runtime_ticks") ?? 0
        let bounded = OnDemandPlaybackEvent(kind: event.kind,
            positionTicks: duration > 0 ? min(max(0, event.positionTicks), duration) : max(0, event.positionTicks), paused: event.paused,
            ended: event.ended, sessionID: event.sessionID)
        try await upstream { try await provider.reportPlayback(itemID: providerID, event: bounded) }
        if try PersonalDataCache(db: db).containsViewerData(for: provider) {
            let played = bounded.ended || (duration > 0 && bounded.positionTicks >= duration - 10_000_000)
            try db.run("UPDATE items SET position_ticks = ?, played = CASE WHEN ? THEN 1 ELSE played END, last_played = ? WHERE id = ?",
                       played ? 0 : bounded.positionTicks, played ? 1 : 0, isoNow(), id)
        }
        return Response(status: .noContent)
    }

    api.put("ondemand/groups/:id/course") { request, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        let body = try await request.decode(as: CourseSetting.self, context: context)
        guard try db.run("UPDATE video_groups SET numbered_course = ? WHERE id = ?", body.numbered ? 1 : 0, id) > 0
        else { throw HTTPError(.notFound) }
        return Response(status: .noContent)
    }
}

struct OnDemandQueries {
    let db: Database
    let provider: (any LibraryProvider)?

    func item(id: Int) throws -> OnDemandItem? {
        try db.query("SELECT i.*, s.title AS series_title FROM items i LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ?", id)
            .first.map(item)
    }

    private func item(_ row: Row) -> OnDemandItem {
        let id = row.int("id") ?? 0
        let kind = row.string("kind") ?? "movie"
        let subtitle = kind == "episode" ? row.string("series_title") : row.string("relative_path")
        let problems = LibraryQueries.problems(row.string("problems"))
        return OnDemandItem(id: id, kind: kind, title: row.string("title") ?? "", subtitle: subtitle,
            imageURL: "/api/images/items/\(id)", runtimeTicks: row.int64("runtime_ticks"),
            positionTicks: row.int64("position_ticks") ?? 0, played: row.bool("played") ?? false,
            favorite: row.bool("favorite") ?? false, seasonNumber: row.int("season_number"),
            episodeNumber: row.int("episode_number"),
            playable: row.bool("missing") != true && !problems.contains(where: \.blocksPlayback))
    }

    private func rows(_ sql: String, _ args: SQLBindable...) throws -> [OnDemandItem] {
        try db.query(sql, args).map(item)
    }

    func home() throws -> OnDemandHome {
        let select = """
            SELECT i.id, i.kind, i.title, i.relative_path, i.problems, i.runtime_ticks,
              i.position_ticks, i.played, i.favorite, i.season_number, i.episode_number, i.missing,
              s.title AS series_title FROM items i LEFT JOIN items s ON s.id = i.series_id
            """
        let resume = try rows("\(select) WHERE i.kind IN ('movie','episode','video') AND i.missing = 0 AND i.position_ticks > 0 AND i.played = 0 ORDER BY i.last_played DESC LIMIT 60")
        let movies = try rows("\(select) WHERE i.kind = 'movie' AND i.missing = 0 ORDER BY i.sort_title")
        let shows = try rows("\(select) WHERE i.kind = 'series' AND i.missing = 0 ORDER BY i.sort_title")
        let videos = try db.query("""
            SELECT g.id, g.name, g.numbered_course, g.favorite,
              \(LibrarySQL.firstVideo)
            FROM video_groups g WHERE g.missing = 0 AND g.parent_id IS NULL ORDER BY g.name
            """).map(group)
        let index = try RuleIndex.load(db)
        let summaries = try CollectionStore(db: db).summaries(index: index)
        let collections = try summaries.map { summary in
            let favorite = try db.query("SELECT favorite FROM collections WHERE id = ?", summary.id).first?.bool("favorite") ?? false
            return OnDemandItem(id: summary.id, kind: "primeCollection", title: summary.title,
                         subtitle: summary.countText, imageURL: summary.imageURL, favorite: favorite)
        }
        let movieCollectionIDs = Set(try db.query("SELECT id FROM collections WHERE in_movies = 1").compactMap { $0.int("id") })
        let movieCollections = zip(summaries, collections).compactMap { summary, item in
            summary.type == "movie" && movieCollectionIDs.contains(summary.id) ? item : nil
        }
        let jellyfin = try db.query("SELECT id, title FROM provider_collections WHERE missing = 0 ORDER BY sort_title")
            .map { OnDemandItem(id: $0.int("id") ?? 0, kind: "jellyfinCollection", title: $0.string("title") ?? "") }
        return OnDemandHome(shelves: [
            OnDemandShelf(title: "Continue Watching", items: resume),
            OnDemandShelf(title: "Movies", items: movies + movieCollections),
            OnDemandShelf(title: "TV Shows", items: shows),
            OnDemandShelf(title: "Videos", items: videos),
            OnDemandShelf(title: "Collections", items: collections + jellyfin),
        ])
    }

    private func group(_ row: Row) -> OnDemandItem {
        OnDemandItem(id: row.int("id") ?? 0, kind: "videoGroup", title: row.string("name") ?? "",
                     imageURL: row.int("first_video").map { "/api/images/items/\($0)" },
                     favorite: row.bool("favorite") ?? false)
    }

    func detail(kind: String, id: Int) throws -> OnDemandDetail? {
        if kind == "videoGroup" {
            guard let group = try db.query("SELECT g.*, \(LibrarySQL.firstVideo) FROM video_groups g WHERE g.id = ? AND g.missing = 0", id).first else { return nil }
            let children = try rows("SELECT i.*, NULL AS series_title FROM items i WHERE i.id IN (SELECT item_id FROM video_group_members WHERE group_id = ?) AND i.missing = 0 ORDER BY i.group_order, i.relative_path", id)
            return OnDemandDetail(item: self.group(group), overview: nil, streamURL: nil, children: children,
                                  similar: [], channels: try channels(kind: "videoGroup", id: id),
                                  nextItemID: children.first(where: { $0.positionTicks > 0 && !$0.played && $0.playable })?.id
                                      ?? children.first(where: { !$0.played && $0.playable })?.id ?? children.first?.id,
                                  numberedCourse: group.bool("numbered_course") ?? false,
                                  folders: try db.query("SELECT * FROM video_groups WHERE parent_id = ? AND missing = 0 ORDER BY name", id).map(self.group),
                                  parent: try group.int("parent_id").flatMap { try db.query("SELECT * FROM video_groups WHERE id = ?", $0).first.map(self.group) })
        }
        if kind == "primeCollection" {
            let store = CollectionStore(db: db)
            let index = try RuleIndex.load(db)
            guard let detail = try store.detail(id: id, index: index) else { return nil }
            let children = try store.play(detail.draft, index: index).itemIDs.compactMap { try item(id: $0) }
            let favorite = try db.query("SELECT favorite FROM collections WHERE id = ?", id).first?.bool("favorite") ?? false
            var result = OnDemandDetail(item: OnDemandItem(id: id, kind: kind, title: detail.summary.title,
                    subtitle: detail.summary.countText, imageURL: detail.summary.imageURL, favorite: favorite), overview: nil,
                    streamURL: nil, children: children, similar: [], channels: try channels(kind: kind, id: id),
                    nextItemID: detail.draft.playback == "order" ? children.first?.id : nil, numberedCourse: false)
            if detail.draft.playback == "order" { result.autoPlay = AppleTVSettings.AutoPlay(rawValue: detail.draft.autoplay) }
            return result
        }
        if kind == "jellyfinCollection" {
            guard let collection = try db.query("SELECT id, title, overview FROM provider_collections WHERE id = ? AND missing = 0", id).first else { return nil }
            let children = try rows("""
                SELECT i.*, s.title AS series_title FROM provider_collection_items ci
                JOIN items i ON i.id = ci.item_id LEFT JOIN items s ON s.id = i.series_id
                WHERE ci.collection_id = ? AND i.missing = 0 ORDER BY ci.position
                """, id)
            return OnDemandDetail(item: OnDemandItem(id: id, kind: kind, title: collection.string("title") ?? ""),
                                  overview: collection.string("overview"), streamURL: nil, children: children,
                                  similar: [], channels: try channels(kind: "collection", id: id),
                                  nextItemID: nil, numberedCourse: false)
        }
        guard let row = try db.query("SELECT i.*, s.title AS series_title FROM items i LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ? AND i.kind = ? AND i.missing = 0", id, kind).first else { return nil }
        let selected = item(row)
        var children: [OnDemandItem] = []
        if kind == "series" {
            children = try rows("SELECT i.*, NULL AS series_title FROM items i WHERE i.series_id = ? AND i.kind = 'episode' AND i.missing = 0 ORDER BY COALESCE(i.season_number,9999), COALESCE(i.episode_number,9999), i.sort_title", id)
        }
        var next: Int?
        var siblings: [OnDemandItem]?
        if kind == "episode" || kind == "video" {
            let ordered = try rows("SELECT i.*, NULL AS series_title FROM items i WHERE i.\(kind == "episode" ? "series_id" : "video_group_id") = ? AND i.kind = ? AND i.missing = 0 ORDER BY \(kind == "episode" ? "COALESCE(i.season_number,9999), COALESCE(i.episode_number,9999)" : "i.group_order"), i.sort_title, i.id", row.int(kind == "episode" ? "series_id" : "video_group_id") ?? -1, kind)
            siblings = ordered.filter { $0.playable && (kind != "episode" || $0.seasonNumber == selected.seasonNumber) }
            next = siblings?.drop(while: { $0.id != id }).dropFirst().first?.id
        }
        let similar: [OnDemandItem] = kind == "movie" ? try rows("""
            SELECT i.*, NULL AS series_title FROM items i WHERE i.kind = 'movie' AND i.id <> ? AND i.missing = 0
              AND EXISTS (SELECT 1 FROM json_each(i.genres) g JOIN json_each(?) source ON source.value = g.value)
            ORDER BY i.community_rating DESC, i.sort_title LIMIT 12
            """, id, row.string("genres") ?? "[]") : []
        let channelKind = kind == "episode" ? "series" : kind
        let channelID = kind == "episode" ? row.int("series_id") ?? id : id
        return OnDemandDetail(item: selected, overview: row.string("overview"),
            streamURL: kind == "movie" || kind == "episode" || kind == "video"
                ? row.string("provider_id").flatMap { provider?.streamURL(itemID: $0)?.absoluteString } : nil,
            children: children, similar: similar, channels: try channels(kind: channelKind, id: channelID),
            nextItemID: next ?? (kind == "series" ? children.first(where: { $0.positionTicks > 0 && !$0.played && $0.playable })?.id
                ?? children.first(where: { !$0.played && $0.playable })?.id ?? children.first?.id : nil),
            numberedCourse: false, siblings: siblings)
    }

    private func channels(kind: String, id: Int) throws -> [OnDemandChannel] {
        // Container IDs belong to independent tables. Expand membership before matching airings.
        let ids: [Int]
        switch kind {
        case "primeCollection":
            let store = CollectionStore(db: db)
            guard let draft = try store.draft(id: id) else { return [] }
            ids = try store.play(draft, index: RuleIndex.load(db)).itemIDs
        case "videoGroup":
            ids = try db.query("SELECT id FROM items WHERE id IN (SELECT item_id FROM video_group_members WHERE group_id = ?) AND missing = 0", id).compactMap { $0.int("id") }
        case "collection":
            ids = try db.query("""
                SELECT i.id FROM items i WHERE i.missing = 0 AND
                (i.id IN (SELECT item_id FROM provider_collection_items WHERE collection_id = ?)
                 OR i.series_id IN (SELECT item_id FROM provider_collection_items WHERE collection_id = ?))
                """, id, id).compactMap { $0.int("id") }
        case "series":
            ids = try db.query("SELECT id FROM items WHERE series_id = ? AND missing = 0", id).compactMap { $0.int("id") }
        case "movie", "episode", "video": ids = [id]
        default: return []
        }
        guard !ids.isEmpty else { return [] }
        let membership = String(decoding: try JSONEncoder().encode(ids), as: UTF8.self)
        let now = Int(Date().timeIntervalSince1970)
        let rows = try db.query("""
            SELECT DISTINCT c.number, c.name, a.start, a.end FROM airings a JOIN channels c ON c.id = a.channel_id
            JOIN items i ON i.id = a.item_id
            WHERE a.end > ? AND a.start < ? AND i.missing = 0
              AND a.item_id IN (SELECT value FROM json_each(?))
            ORDER BY a.start LIMIT 8
            """, now, now + 7 * 86_400, membership)
        return rows.map { row in
            OnDemandChannel(number: row.int("number") ?? 0, name: row.string("name") ?? "",
                            current: (row.int("start") ?? 0) <= now, starts: Date(timeIntervalSince1970: Double(row.int("start") ?? now)))
        }
    }
}
