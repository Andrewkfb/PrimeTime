import Foundation
import Hummingbird
import HTTPTypes
import NIOCore
import PrimeTimeCore

struct TransitionClipInfo: Codable, Sendable {
    var id: Int
    var title: String
    var path: String?
}

struct TransitionClipList: ResponseCodable, Sendable {
    var clips: [TransitionClipInfo]
}

struct AiringList: ResponseCodable {
    var airings: [Airing]
    var randomSeed: String?
    var timeZone: String? = nil
}

struct PreviewRequest: Codable, Sendable {
    var id: Int?
    var orderMode: OrderMode
    var entries: [ChannelEntry]
    var followCollectionOrder: Bool?
    var programming: ChannelProgramming?
    var date: String?
}

struct GroupList: ResponseCodable { var groups: [ChannelGroupInfo] }
struct GroupRequest: Codable { var name: String }

struct RenumberRequest: Codable {
    struct Move: Codable, Equatable {
        var channelID: Int
        var from: Int
        var to: Int
    }

    var groupID: Int?
    var start: Int
    var step: Int
    /// Omitted or false previews the changes.
    var apply: Bool?
    /// Browser confirmation applies only the moves shown in the last preview.
    var expected: [Move]?
}

struct RenumberResponse: ResponseCodable {
    var changes: [ChannelStore.RenumberChange]
    var applied: Bool
}

struct PlayoutInfo: ResponseCodable {
    var horizonDays: Int
    var timeZone: String
    var databasePath: String
    var schemaVersion: Int
    var channels: Int
    var airings: Int
    var lastAiringEnd: Date?
    var today: String? = nil
}

struct PickerResult: Codable, Sendable {
    var kind: EntryKind
    var refID: Int
    var title: String
    var subtitle: String?
    var imageURL: String?
}

struct PickerPage: ResponseCodable {
    var results: [PickerResult]
    var total: Int
    var offset: Int
}

extension LiveChannelStatus: ResponseEncodable {}

struct LiveFeatureSettings: ResponseCodable { var enabled: Bool }

struct LiveStreamResponse: ResponseCodable { var url: String }

func channelError(_ error: Error) -> Error {
    if let error = error as? ChannelValidationError { return HTTPError(.badRequest, message: error.description) }
    return error
}

func isoNow() -> String { ISO8601DateFormatter().string(from: Date()) }

func addChannelRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    addScheduleTimelineRoute(api, services: services)
    addChannelLineupRoutes(api, services: services)
    let store = ChannelStore(db: services.db)
    let guide = GuideQueries(db: services.db, provider: services.provider)
    let playout = services.playout
    let settings = SettingsStore(db: services.db)

    @Sendable func detail(_ id: Int) async throws -> ChannelDetail {
        guard var detail = try store.detail(id: id, seedDay: await playout.today()) else { throw HTTPError(.notFound) }
        if let creator = detail.liveCreator { detail.liveStatus = await services.live?.status(channelID: id, creator: creator) ?? .checking }
        return detail
    }

    // MARK: Channels

    api.get("channels") { _, _ in ChannelList(channels: try store.summaries(), groups: try store.groups()) }

    api.post("channels") { request, context -> Response in
        let draft = try await request.decode(as: ChannelDraft.self, context: context)
        let id = try services.db.transaction { () throws -> Int in
            do { return try store.create(draft, now: isoNow()) } catch { throw channelError(error) }
        }
        try await playout.rebuild(channelID: id)
        if let creator = try store.liveCreator(channelID: id), let live = services.live {
            Task { await live.refresh(channelID: id, creator: creator) }
        }
        return try await detail(id).response(from: request, context: context)
    }

    api.get("channels/:id") { _, context -> ChannelDetail in
        try await detail(try context.parameters.require("id", as: Int.self))
    }

    api.put("channels/:id") { request, context -> ChannelDetail in
        let id = try context.parameters.require("id", as: Int.self)
        let draft = try await request.decode(as: ChannelDraft.self, context: context)
        do { try await playout.saveChannel(id: id, draft: draft, updatedAt: isoNow()) }
        catch { throw channelError(error) }
        if let creator = try store.liveCreator(channelID: id), let live = services.live {
            Task { await live.refresh(channelID: id, creator: creator) }
        }
        return try await detail(id)
    }

    api.get("channels/:id/live") { _, context -> LiveChannelStatus in
        let id = try context.parameters.require("id", as: Int.self)
        guard let creator = try store.liveCreator(channelID: id) else { throw HTTPError(.notFound) }
        return LiveChannelStatus(creator: creator, status: await services.live?.status(channelID: id, creator: creator) ?? .checking)
    }

    api.get("channels/:id/live/stream") { _, context -> LiveStreamResponse in
        let id = try context.parameters.require("id", as: Int.self)
        guard let creator = try store.liveCreator(channelID: id), let live = services.live else { throw HTTPError(.notFound) }
        do { return LiveStreamResponse(url: try await live.resolve(channelID: id, creator: creator).absoluteString) }
        catch { throw HTTPError(.serviceUnavailable, message: "Live stream is unavailable. Try again shortly.") }
    }

    api.delete("channels/:id") { _, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        try services.db.withLock {
            let previous = try store.logoFile(id: id)
            guard try services.db.run("DELETE FROM channels WHERE id = ?", id) == 1 else { throw HTTPError(.notFound) }
            try Artwork.remove(previous, folder: "logos", directory: services.configDirectory, db: services.db)
        }
        return Response(status: .noContent)
    }

    api.post("channels/:id/duplicate") { _, context -> ChannelDetail in
        let id = try context.parameters.require("id", as: Int.self)
        guard var draft = try store.draft(id: id) else { throw HTTPError(.notFound) }
        draft.name = String((draft.name + " (copy)").prefix(80))
        draft.number = nil
        let copy = try services.db.transaction { () throws -> Int in
            do { return try store.create(draft, now: isoNow()) } catch { throw channelError(error) }
        }
        try await playout.rebuild(channelID: copy)
        return try await detail(copy)
    }

    api.put("channels/:id/favorite") { request, context -> ChannelSummary in
        let id = try context.parameters.require("id", as: Int.self)
        let body = try await request.decode(as: FavoriteRequest.self, context: context)
        guard try store.setFavorite(id: id, body.favorite, now: isoNow()), let summary = try store.summary(id: id) else {
            throw HTTPError(.notFound)
        }
        return summary
    }

    api.get("channels/:id/upnext") { request, context -> AiringList in
        let id = try context.parameters.require("id", as: Int.self)
        let count = min(50, max(1, request.uri.queryParameters["count"].flatMap { Int(String($0)) } ?? 10))
        let detail = try await detail(id)
        let now = Date()
        var airings = try guide.upcoming(channelID: id, after: Int(now.timeIntervalSince1970), count: count)
        if let creator = detail.liveCreator, let status = await services.live?.status(channelID: id, creator: creator) {
            airings = LiveOverlay.apply(airings, channelID: id, status: status, from: now,
                                        to: now.addingTimeInterval(86_400), now: now)
        }
        return AiringList(airings: airings,
                          randomSeed: detail.randomSeed, timeZone: await playout.calendar.timeZone.identifier)
    }

    // What an unsaved draft would schedule, from where a save would rebuild.
    api.post("channels/preview") { request, context -> AiringList in
        let body = try await request.decode(as: PreviewRequest.self, context: context)
        var date: Date?
        if let selected = body.date, !selected.isEmpty {
            guard ChannelProgramming.validDate(selected) else { throw HTTPError(.badRequest, message: "Preview dates use YYYY-MM-DD.") }
            let formatter = DateFormatter(); formatter.calendar = Calendar(identifier: .gregorian)
            formatter.locale = Locale(identifier: "en_US_POSIX"); formatter.timeZone = playout.calendar.timeZone; formatter.dateFormat = "yyyy-MM-dd"
            guard let parsed = formatter.date(from: selected), formatter.string(from: parsed) == selected else {
                throw HTTPError(.badRequest, message: "Preview dates use YYYY-MM-DD.")
            }
            date = parsed
        }
        let drafts: [AiringDraft]
        do {
            drafts = try await playout.preview(channelID: body.id, mode: body.orderMode, entries: body.entries,
                follow: body.followCollectionOrder ?? true, programming: body.programming ?? ChannelProgramming(), date: date,
                count: date != nil || body.programming?.mode == .programmed ? 30 : 10)
        } catch { throw channelError(error) }
        let day = await playout.today()
        return AiringList(airings: try guide.previewAirings(drafts, channelID: body.id ?? 0),
                          randomSeed: body.orderMode == .random && body.id != nil
                            ? String(dailySeed(channelID: body.id!, day: day), radix: 16) : nil,
                          timeZone: await playout.calendar.timeZone.identifier)
    }

    // MARK: Logos

    api.get("channels/:id/logo") { _, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        if let file = try store.logoFile(id: id), let data = FileManager.default.contents(atPath: services.logoPath(file)) {
            var headers = HTTPFields()
            headers[.contentType] = LogoUpload.contentType(forFile: file)
            headers[.cacheControl] = "max-age=86400"
            // Uploaded SVGs are shown as images only; never let them run scripts.
            headers[.contentSecurityPolicy] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(bytes: data)))
        }
        guard let channel = try store.summary(id: id) else { throw HTTPError(.notFound) }
        var headers = HTTPFields()
        headers[.contentType] = "image/svg+xml"
        headers[.cacheControl] = "max-age=300"
        return Response(status: .ok, headers: headers,
                        body: .init(byteBuffer: ByteBuffer(string: generatedLogo(number: channel.number, name: channel.name))))
    }

    api.put("channels/:id/logo") { request, context -> ChannelSummary in
        let id = try context.parameters.require("id", as: Int.self)
        guard try store.summary(id: id) != nil else { throw HTTPError(.notFound) }
        let type = request.headers[.contentType]?.split(separator: ";").first.map { String($0).lowercased() } ?? ""
        guard let ext = LogoUpload.extensions[type] else {
            throw HTTPError(.unsupportedMediaType, message: "Logos can be PNG, SVG, WebP or JPEG.")
        }
        let body = try await request.body.collect(upTo: LogoUpload.maxBytes + 1)
        guard body.readableBytes <= LogoUpload.maxBytes else { throw HTTPError(.contentTooLarge, message: "Logos can be up to 2 MB.") }
        guard body.readableBytes > 0 else { throw HTTPError(.badRequest, message: "The logo is empty.") }
        return try services.db.withLock {
        guard try store.summary(id: id) != nil else { throw HTTPError(.notFound) }
        try Artwork.replace(data: Data(buffer: body), prefix: "\(id)", ext: ext, folder: "logos",
                            directory: services.configDirectory, db: services.db, current: { try store.logoFile(id: id) },
                            save: { try store.setLogoFile(id: id, $0, now: isoNow()) })
        return try store.summary(id: id)!
        }
    }

    api.delete("channels/:id/logo") { _, context -> ChannelSummary in
        let id = try context.parameters.require("id", as: Int.self)
        return try services.db.withLock {
            let previous = try store.logoFile(id: id)
            try store.setLogoFile(id: id, nil, now: isoNow())
            guard let summary = try store.summary(id: id) else { throw HTTPError(.notFound) }
            try Artwork.remove(previous, folder: "logos", directory: services.configDirectory, db: services.db)
            return summary
        }
    }

    // MARK: Groups and renumbering

    api.get("channel-groups") { _, _ in GroupList(groups: try store.groups()) }

    api.post("channel-groups") { request, context -> ChannelGroupInfo in
        let body = try await request.decode(as: GroupRequest.self, context: context)
        do { return try store.createGroup(name: body.name) } catch { throw channelError(error) }
    }

    api.put("channel-groups/:id") { request, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        let name = try await request.decode(as: GroupRequest.self, context: context).name.trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty, name.count <= 40 else { throw HTTPError(.badRequest, message: "A group needs a name of up to 40 characters.") }
        do {
            guard try services.db.run("UPDATE channel_groups SET name = ? WHERE id = ?", name, id) == 1 else { throw HTTPError(.notFound) }
        } catch let error as SQLiteError where error.code == 19 {
            throw HTTPError(.conflict, message: "There's already a group called \(name).")
        }
        return Response(status: .noContent)
    }

    // Deleting a group keeps its channels.
    api.delete("channel-groups/:id") { _, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        guard try services.db.run("DELETE FROM channel_groups WHERE id = ?", id) == 1 else { throw HTTPError(.notFound) }
        return Response(status: .noContent)
    }

    api.post("channels/renumber") { request, context -> RenumberResponse in
        let body = try await request.decode(as: RenumberRequest.self, context: context)
        guard (1...ChannelStore.maxNumber).contains(body.start), [1, 2, 5, 10].contains(body.step) else {
            throw HTTPError(.badRequest, message: "Start at 1–999 with a step of 1, 2, 5 or 10.")
        }
        return try services.db.transaction {
            let changes = try store.renumberPlan(groupID: body.groupID, start: body.start, step: body.step)
            let moves = changes.map { RenumberRequest.Move(channelID: $0.channelID, from: $0.from, to: $0.to) }
            let canApply = body.apply == true && !changes.isEmpty && changes.allSatisfy { $0.conflict == nil }
                && (body.expected == nil || body.expected == moves)
            if canApply { try store.applyRenumber(changes, now: isoNow()) }
            return RenumberResponse(changes: changes, applied: canApply)
        }
    }

    // MARK: Guide

    /// Shared by the JSON guide and the XMLTV export so they filter and overlay identically.
    @Sendable func buildGuide(query: Parameters, from: Date, to: Date, defaultLimit: Int = 500) async throws -> GuideResponse {
        let now = Date()
        var channels = try store.summaries()
        if let group = query["group"].flatMap({ Int(String($0)) }) { channels = channels.filter { $0.groupIDs.contains(group) } }
        if query["favorites"] == "1" || query["favorites"] == "true" { channels = channels.filter(\.favorite) }
        if let range = query["numbers"].map(String.init) {
            let bounds = range.split(separator: "-").compactMap { Int($0) }
            if bounds.count == 2 { channels = channels.filter { (bounds[0]...max(bounds[0], bounds[1])).contains($0.number) } }
        }
        let total = channels.count
        let offset = max(0, query["offset"].flatMap { Int(String($0)) } ?? 0)
        let limit = min(500, max(1, query["limit"].flatMap { Int(String($0)) } ?? defaultLimit))
        channels = Array(channels.dropFirst(offset).prefix(limit))
        let airings = try guide.airings(channelIDs: channels.map(\.id), from: Int(from.timeIntervalSince1970),
                                        to: Int(to.timeIntervalSince1970), merged: query["raw"] != "1")
        var shown = airings
        if let live = services.live {
            for channel in channels {
                if let creator = try store.liveCreator(channelID: channel.id) {
                    let status = await live.status(channelID: channel.id, creator: creator)
                    shown[channel.id] = LiveOverlay.apply(airings[channel.id] ?? [], channelID: channel.id,
                                                          status: status, from: from, to: to, now: now)
                }
            }
        }
        return GuideResponse(from: from, to: to, totalChannels: total,
                             channels: channels.map { GuideChannel(channel: $0, airings: shown[$0.id] ?? []) })
    }

    api.get("guide") { request, _ -> GuideResponse in
        let query = request.uri.queryParameters
        let from = query["from"].flatMap { parseTime(String($0)) } ?? Date()
        let to = query["to"].flatMap { parseTime(String($0)) } ?? from.addingTimeInterval(3 * 3600)
        guard to > from, to.timeIntervalSince(from) <= 7 * 86_400 else {
            throw HTTPError(.badRequest, message: "The guide window must be positive and at most 7 days.")
        }
        var response = try await buildGuide(query: query, from: from, to: to)
        if query["includeTimeZone"] == "1" {
            response.timeZone = playout.calendar.timeZone.identifier
        }
        return response
    }

    /// XMLTV guide export for other players. `days` (1-7, default 3), `from`, and the guide's
    /// group/favorites/numbers filters apply. Guide data only: PrimeTime has no streams to link.
    api.get("guide.xml") { request, _ -> Response in
        let query = request.uri.queryParameters
        let from = query["from"].flatMap { parseTime(String($0)) } ?? Date()
        let days = query["days"].flatMap { Int(String($0)) } ?? 3
        guard (1...7).contains(days) else { throw HTTPError(.badRequest, message: "Days must be 1 to 7.") }
        let guideResponse = try await buildGuide(query: query, from: from, to: from.addingTimeInterval(Double(days) * 86_400))
        var headers = HTTPFields()
        headers[.contentType] = "application/xml; charset=utf-8"
        headers[.cacheControl] = "no-cache"
        let xml = XMLTV.render(guideResponse, baseURL: requestBaseURL(request))
        return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(string: xml)))
    }

    api.get("now") { request, _ -> NowResponse in
        let query = request.uri.queryParameters
        let channels = try store.summaries()
        let channel: ChannelSummary?
        if let id = query["id"].flatMap({ Int(String($0)) }) {
            channel = channels.first { $0.id == id }
        } else if let number = query["channel"].flatMap({ Int(String($0)) }) {
            channel = channels.first { $0.number == number }
        } else {
            throw HTTPError(.badRequest, message: "Pass channel=<number> or id=<channel ID>.")
        }
        guard let channel else { throw HTTPError(.notFound) }
        let now = Int(Date().timeIntervalSince1970)
        if let creator = try store.liveCreator(channelID: channel.id),
           let status = await services.live?.status(channelID: channel.id, creator: creator), status.state == "live" {
            let liveAiring = LiveOverlay.apply([], channelID: channel.id, status: status,
                                               from: Date(timeIntervalSince1970: Double(now)),
                                               to: Date(timeIntervalSince1970: Double(now + 14_400)),
                                               now: Date(timeIntervalSince1970: Double(now))).first
            return NowResponse(channel: channel, current: liveAiring, next: nil)
        }
        let upcoming = try guide.upcoming(channelID: channel.id, after: now, count: 2)
        let current = upcoming.first.flatMap { $0.start.timeIntervalSince1970 <= Double(now) ? $0 : nil }
        return NowResponse(channel: channel, current: current, next: current == nil ? upcoming.first : upcoming.dropFirst().first)
    }

    // MARK: Settings

    api.get("settings/live") { _, _ in LiveFeatureSettings(enabled: try settings.liveEnabled()) }
    api.put("settings/live") { request, context -> LiveFeatureSettings in
        let body = try await request.decode(as: LiveFeatureSettings.self, context: context)
        try settings.setLiveEnabled(body.enabled)
        await services.live?.settingsChanged()
        return body
    }

    api.get("settings/appletv") { _, _ in try settings.appleTV() }

    api.get("settings/transition-clips") { _, _ -> TransitionClipList in
        let rows = try services.db.query("""
            SELECT id, title, relative_path, problems FROM items
            WHERE kind = 'video' AND missing = 0 AND runtime_ticks > 0 AND runtime_ticks <= 30000000
            ORDER BY relative_path, title LIMIT 200
            """)
        return TransitionClipList(clips: rows.filter {
            !LibraryQueries.problems($0.string("problems")).contains(where: \.blocksPlayback)
        }.map {
            TransitionClipInfo(id: $0.int("id") ?? 0, title: $0.string("title") ?? "",
                               path: $0.string("relative_path"))
        })
    }

    api.put("settings/appletv") { request, context -> AppleTVSettings in
        let body = try await request.decode(as: AppleTVSettings.self, context: context)
        guard body.isValid else {
            throw HTTPError(.badRequest, message: "Banner 3, 5 or 8 s; guide window 120, 150 or 180 min; hold 0, 2 or 3 s; a clip needs a video.")
        }
        if body.transition == .clip {
            guard let id = body.transitionClipItemID,
                  let row = try services.db.query("SELECT runtime_ticks, problems FROM items WHERE id = ? AND kind = 'video' AND missing = 0", id).first,
                  let ticks = row.int64("runtime_ticks"), ticks > 0, ticks <= 30_000_000,
                  !LibraryQueries.problems(row.string("problems")).contains(where: \.blocksPlayback)
            else { throw HTTPError(.badRequest, message: "Choose a playable video clip no longer than 3 seconds.") }
        }
        try settings.setAppleTV(body)
        return body
    }

    api.get("playout") { _, _ -> PlayoutInfo in
        let counts = try services.db.query("SELECT COUNT(*) AS n, MAX(end) AS last FROM airings").first
        return PlayoutInfo(
            horizonDays: PlayoutBuilder.horizon / 86_400,
            timeZone: playout.calendar.timeZone.identifier,
            databasePath: services.databasePath, schemaVersion: services.db.schemaVersion,
            channels: try services.db.query("SELECT COUNT(*) AS n FROM channels").first?.int("n") ?? 0,
            airings: counts?.int("n") ?? 0,
            lastAiringEnd: counts?.int("last").map { Date(timeIntervalSince1970: TimeInterval($0)) }, today: await playout.today())
    }

    // MARK: Content picker

    api.get("library/filler-folders") { _, _ -> FillerFolderList in
        let libraries = try services.db.query("SELECT id, locations FROM libraries")
        let locations = Dictionary(uniqueKeysWithValues: libraries.map { row in
            (row.int("id")!, (row.string("locations").flatMap { try? JSONDecoder().decode([String].self, from: Data($0.utf8)) }) ?? [])
        })
        let rows = try services.db.query("SELECT path, library_id FROM items WHERE path IS NOT NULL AND missing = 0 AND kind IN ('movie','episode','video')")
        var paths = Set<String>()
        for row in rows {
            let roots = locations[row.int("library_id") ?? -1] ?? []
            var path = (row.string("path")! as NSString).deletingLastPathComponent
            while path != "/" && !path.isEmpty {
                paths.insert(path)
                if roots.contains(path) { break }
                let parent = (path as NSString).deletingLastPathComponent
                if parent == path || !roots.contains(where: { path.hasPrefix($0 + "/") }) { break }
                path = parent
            }
        }
        return FillerFolderList(folders: paths.sorted())
    }

    api.get("library/filler-clips") { request, _ -> FillerClipList in
        let folder = request.uri.queryParameters["folder"].map(String.init) ?? ""
        let query = request.uri.queryParameters["q"].map(String.init)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let prefix = folder + (folder.hasSuffix("/") ? "" : "/")
        let rows = try services.db.query("""
            SELECT id, title, runtime_ticks FROM items WHERE \(ProgramList.playable)
              AND (? = '' OR path LIKE ? ESCAPE '\\') AND (? = '' OR title LIKE ? ESCAPE '\\')
            ORDER BY path COLLATE NOCASE LIMIT 500
            """, folder, LibraryQueries.likeEscaped(prefix) + "%", query, "%" + LibraryQueries.likeEscaped(query) + "%")
        return FillerClipList(clips: rows.map {
            FillerClip(id: $0.int("id")!, title: $0.string("title") ?? "", seconds: Int(($0.int64("runtime_ticks") ?? 0) / 10_000_000))
        })
    }

    api.get("library/search") { request, _ -> PickerPage in
        let query = request.uri.queryParameters
        guard let kind = query["kind"].map(String.init) else {
            throw HTTPError(.badRequest, message: "Unknown kind.")
        }
        let text = query["q"].map(String.init)?.trimmingCharacters(in: .whitespaces) ?? ""
        let offset = max(0, query["offset"].flatMap { Int(String($0)) } ?? 0)
        let limit = min(200, max(1, query["limit"].flatMap { Int(String($0)) } ?? 60))
        let kinds: [EntryKind]
        switch kind {
        case "collections": kinds = [.primeCollection, .collection]
        case "videoSources": kinds = text.count >= 2 ? [.videoGroup, .video] : [.videoGroup]
        default:
            guard let entryKind = EntryKind(rawValue: kind) else {
                throw HTTPError(.badRequest, message: "Unknown kind.")
            }
            kinds = [entryKind]
        }
        return try pickerSearch(db: services.db, kinds: kinds, text: text, offset: offset, limit: limit)
    }
}

struct FillerFolderList: ResponseCodable { var folders: [String] }
struct FillerClip: Codable, Sendable { var id: Int; var title: String; var seconds: Int }
struct FillerClipList: ResponseCodable { var clips: [FillerClip] }

func parseTime(_ text: String) -> Date? {
    if let seconds = Double(text) { return Date(timeIntervalSince1970: seconds) }
    let formatter = ISO8601DateFormatter()
    if let date = formatter.date(from: text) { return date }
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.date(from: text)
}

private struct PickerQuery {
    let fields: String
    let matching: String
    let order: String
    let values: [SQLBindable]
    let decode: (Row) -> PickerResult
}

private func pickerSearch(db: Database, kinds: [EntryKind], text: String, offset: Int, limit: Int) throws -> PickerPage {
    let queries = kinds.compactMap { pickerQuery(kind: $0, text: text) }
    return try db.withLock {
        var page = PickerPage(results: [], total: 0, offset: offset)
        for query in queries {
            let count = try db.query("SELECT COUNT(*) AS n \(query.matching)", query.values).first?.int("n") ?? 0
            let skip = max(0, offset - page.total)
            page.total += count
            let remaining = limit - page.results.count
            if skip < count && remaining > 0 {
                let rows = try db.query("""
                    SELECT \(query.fields) \(query.matching)
                    ORDER BY \(query.order) LIMIT ? OFFSET ?
                    """, query.values + [remaining, skip])
                page.results.append(contentsOf: rows.map(query.decode))
            }
        }
        return page
    }
}

private func pickerQuery(kind: EntryKind, text: String) -> PickerQuery? {
    let pattern = "%" + LibraryQueries.likeEscaped(text) + "%"
    switch kind {
    case .movie, .series, .video:
        return PickerQuery(fields: """
            i.id, i.title, i.year, g.name AS group_name,
              (SELECT COUNT(*) FROM items e WHERE e.series_id = i.id AND e.kind = 'episode' AND e.missing = 0) AS episodes
            """, matching: """
            FROM items i LEFT JOIN video_groups g ON g.id = i.video_group_id
            WHERE i.kind = ? AND i.missing = 0 AND i.title LIKE ? ESCAPE '\\'
            """, order: "i.sort_title, i.id", values: [kind.rawValue, pattern]) { row in
            let subtitle = kind == .series ? "\(row.int("episodes") ?? 0) episodes"
                : kind == .video ? row.string("group_name") : row.int("year").map(String.init)
            return PickerResult(kind: kind, refID: row.int("id")!, title: row.string("title")!, subtitle: subtitle,
                                imageURL: "/api/images/items/\(row.int("id")!)")
        }
    case .episode:
        // Episode search starts at two characters; there can be thousands.
        guard text.count >= 2 else { return nil }
        return PickerQuery(fields: "e.id, e.title, e.season_number, e.episode_number, s.title AS series_title", matching: """
            FROM items e
            LEFT JOIN items s ON s.id = e.series_id
            WHERE e.kind = 'episode' AND e.missing = 0 AND (e.title LIKE ? ESCAPE '\\' OR s.title LIKE ? ESCAPE '\\')
            """, order: "s.sort_title, e.season_number, e.episode_number, e.id", values: [pattern, pattern]) { row in
            let code = [row.int("season_number").map { "S\($0)" }, row.int("episode_number").map { "E\($0)" }].compactMap { $0 }.joined()
            return PickerResult(kind: .episode, refID: row.int("id")!, title: row.string("title")!,
                                subtitle: [row.string("series_title"), code.isEmpty ? nil : code].compactMap { $0 }.joined(separator: " · "),
                                imageURL: "/api/images/items/\(row.int("id")!)")
        }
    case .videoGroup:
        return PickerQuery(fields: """
            g.id, g.name, g.path, l.name AS library_name,
              (SELECT COUNT(*) FROM items v WHERE v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0) AS videos,
              \(LibrarySQL.firstVideo)
            """, matching: """
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            WHERE g.missing = 0 AND g.name LIKE ? ESCAPE '\\'
            """, order: "g.name COLLATE NOCASE, g.id", values: [pattern]) { row in
            PickerResult(kind: .videoGroup, refID: row.int("id")!, title: row.string("name")!,
                         subtitle: "\(row.int("videos") ?? 0) videos · \(row.string("path") ?? row.string("library_name") ?? "")",
                         imageURL: row.int("first_video").map { "/api/images/items/\($0)" })
        }
    case .collection:
        return PickerQuery(fields: "c.id, c.title, (SELECT COUNT(*) FROM provider_collection_items m WHERE m.collection_id = c.id) AS n",
                           matching: "FROM provider_collections c WHERE c.missing = 0 AND c.title LIKE ? ESCAPE '\\'",
                           order: "c.sort_title, c.id", values: [pattern]) { row in
            PickerResult(kind: .collection, refID: row.int("id")!, title: row.string("title")!,
                         subtitle: "Jellyfin collection · \(row.int("n") ?? 0) items", imageURL: nil)
        }
    case .primeCollection:
        return PickerQuery(fields: "id, title, rule, playback",
                           matching: "FROM collections WHERE title LIKE ? ESCAPE '\\' OR sort_name LIKE ? ESCAPE '\\'",
                           order: "COALESCE(sort_name, title) COLLATE NOCASE, id", values: [pattern, pattern]) { row in
            let parts = ["PrimeTime collection", row.string("rule") != nil ? "Smart" : nil,
                         row.string("playback") == "order" ? "Plays in order" : nil].compactMap { $0 }
            return PickerResult(kind: .primeCollection, refID: row.int("id")!, title: row.string("title")!,
                                subtitle: parts.joined(separator: " · "), imageURL: "/api/collections/\(row.int("id")!)/image")
        }
    case .rule:
        return nil
    }
}

enum LogoUpload {
    static let maxBytes = 2 * 1024 * 1024
    static let extensions = ["image/png": "png", "image/svg+xml": "svg", "image/webp": "webp", "image/jpeg": "jpg"]

    static func contentType(forFile file: String) -> String {
        extensions.first { file.hasSuffix("." + $0.value) }?.key ?? "application/octet-stream"
    }
}

/// A square logo with the channel number and initials, for channels without one.
func generatedLogo(number: Int, name: String) -> String {
    let logo = GeneratedLogo(number: number, name: name)
    let escaped = logo.initials.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
    return """
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 500"><rect width="500" height="500" rx="90" fill="\(logo.color)"/>\
        <text x="250" y="235" font-family="-apple-system, Helvetica, Arial, sans-serif" font-size="190" font-weight="700" \
        fill="#fff" text-anchor="middle">\(escaped)</text><text x="250" y="380" font-family="-apple-system, Helvetica, Arial, \
        sans-serif" font-size="110" font-weight="600" fill="#fff" fill-opacity="0.85" text-anchor="middle">\(number)</text></svg>
        """
}

/// `http(s)://host[:port]` as the client reached the server, for absolute artwork links in exports.
/// Only a plain host[:port] is trusted from the Host header; anything else yields nil (relative icons are dropped).
func requestBaseURL(_ request: Request) -> String? {
    guard let host = request.head.authority,
          !host.isEmpty, host.allSatisfy({ $0.isLetter || $0.isNumber || ".-:[]".contains($0) }) else { return nil }
    let forwarded = request.headers[HTTPField.Name("X-Forwarded-Proto")!]
    let scheme = forwarded == "https" ? "https" : (request.head.scheme ?? "http")
    return "\(scheme)://\(host)"
}
