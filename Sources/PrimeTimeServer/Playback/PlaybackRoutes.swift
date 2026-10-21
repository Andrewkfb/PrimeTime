import Foundation
import Hummingbird
import PrimeTimeCore

extension PlaybackProblemResult: ResponseEncodable {}

/// Reports from the TV clients: an airing watched from start to end, and files that wouldn't play.
func addPlaybackRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db

    @Sendable func providerID(item id: Int) throws -> String {
        guard let providerID = try db.query("SELECT provider_id FROM items WHERE id = ?", id).first?.string("provider_id") else {
            throw HTTPError(.notFound)
        }
        return providerID
    }

    // Marks the item played in Jellyfin and in the cache, so the admin shows it without waiting for a sync.
    api.post("items/:id/played") { _, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        let providerID = try providerID(item: id)
        let provider = try requireProvider(services.provider)
        try await upstream { try await provider.markPlayed(itemID: providerID) }
        try db.run("UPDATE items SET played = 1, last_played = ? WHERE id = ?", isoNow(), id)
        return Response(status: .noContent)
    }

    // A client skipped an airing it couldn't play. Ask the provider whether the item still exists:
    // a missing one is marked missing (its channels rebuild without it); otherwise it's re-synced.
    api.post("playback/problems") { request, context -> PlaybackProblemResult in
        let report = try await request.decode(as: PlaybackProblemReport.self, context: context)
        let providerID = try providerID(item: report.itemID)
        let provider = try requireProvider(services.provider)
        let exists = try await upstream { try await provider.items(ids: [providerID]) }.contains { $0.id == providerID }
        let channel = report.channelID.map { " on channel \($0)" } ?? ""
        context.logger.warning("Playback problem with item \(report.itemID)\(channel): \(report.message.prefix(300))")
        if exists {
            await services.sync.enqueueChanges(changed: [providerID], removed: [], delay: .zero)
        } else {
            await services.sync.enqueueChanges(changed: [], removed: [providerID], delay: .zero)
        }
        return PlaybackProblemResult(action: exists ? "rechecked" : "removed")
    }
}
