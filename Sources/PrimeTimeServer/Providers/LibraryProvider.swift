import Foundation
import PrimeTimeCore

/// A library as the provider reports it, with the folders it scans.
struct ProviderLibrary: Sendable, Equatable {
    var id: String
    var name: String
    /// Provider collection type: movies, tvshows, homevideos, musicvideos or nil for mixed.
    var kind: String?
    var locations: [String]
}

enum ProviderItemKind: String, Sendable, Codable, CaseIterable {
    case movie, series, season, episode, video
}

struct ProviderStream: Sendable, Equatable, Codable {
    var type: String
    var codec: String?
    /// Container codec tag, e.g. hvc1 or hev1 for HEVC.
    var codecTag: String?
    var profile: String?
    var language: String?
    var title: String?
    var width: Int?
    var height: Int?
    var channels: Int?
    var channelLayout: String?
    var bitRate: Int?
    var isDefault: Bool
}

struct ProviderPerson: Sendable, Equatable, Codable {
    var name: String
    var role: String?
    var type: String
}

struct ProviderUserData: Sendable, Equatable {
    var played = false
    var favorite = false
    var playCount = 0
    var positionTicks: Int64 = 0
    var lastPlayed: String?
}

/// A targeted user-state response, including folders that are not playable library items.
struct ProviderUserDataChange: Sendable {
    var id: String
    var userData: ProviderUserData
}

/// One library item in backend-neutral form. Every item carries both the provider ID and the path.
struct ProviderItem: Sendable, Equatable {
    var id: String
    var kind: ProviderItemKind
    var title: String
    var sortTitle: String?
    var path: String?
    var overview: String?
    var year: Int?
    var premiereDate: String?
    var officialRating: String?
    var communityRating: Double?
    var criticRating: Double?
    /// Provider IDs of the parent series and season (episodes, seasons).
    var seriesID: String?
    var seasonID: String?
    var seasonNumber: Int?
    var episodeNumber: Int?
    var runtimeTicks: Int64?
    var fileSize: Int64?
    var container: String?
    var streams: [ProviderStream] = []
    var people: [ProviderPerson] = []
    var genres: [String] = []
    var tags: [String] = []
    var studios: [String] = []
    var providerIDs: [String: String] = [:]
    var imageTag: String?
    var dateAdded: String?
    var userData = ProviderUserData()
}

struct ProviderCollection: Sendable, Equatable {
    var id: String
    var title: String
    var sortTitle: String?
    var overview: String?
    var imageTag: String?
    /// Provider IDs of the collection's members, in the provider's order.
    var itemIDs: [String]
}

struct ProviderLibraryScan: Sendable, Equatable {
    var active: Bool
    var lastFinishedAt: String?
}

struct ProviderVideoFolder: Sendable, Equatable {
    var id: String
    var path: String
    var favorite: Bool
}

/// Backend-neutral library access. Jellyfin is the only implementation; Plex or a native scanner
/// can be added later.
protocol LibraryProvider: Sendable {
    /// Nil when the provider does not expose a library scan status.
    func libraryScan() async -> ProviderLibraryScan?
    func libraries() async throws -> [ProviderLibrary]
    /// All playable items and their containers (series, seasons) in one library.
    func items(in library: ProviderLibrary) async throws -> [ProviderItem]
    /// Items by provider ID, for incremental updates.
    func items(ids: [String]) async throws -> [ProviderItem]
    func userData(ids: [String]) async throws -> [ProviderUserDataChange]
    func collections() async throws -> [ProviderCollection]
    func collectionPublishingInfo() async throws -> CollectionPublishingInfo
    func mirrorCollection(marker: String, remoteID: String?, title: String, itemIDs: [String]) async throws -> String
    /// The backing Jellyfin folders for PrimeTime's path-derived video groups.
    func videoFolders(in library: ProviderLibrary) async throws -> [ProviderVideoFolder]
    /// The direct-play URL for an item, with the credential in the query for clients that
    /// can't send headers (AVPlayer, Media3).
    func streamURL(itemID: String) -> URL?
    /// Reads `range` bytes of the item's file through the direct-play endpoint.
    func readBytes(itemID: String, range: ClosedRange<Int64>) async throws -> RangeRead
    func image(itemID: String, tag: String?, maxHeight: Int) async throws -> (data: Data, contentType: String)?
    /// A link that opens the item in the provider's own UI, for metadata editing.
    func webURL(itemID: String) -> URL
    /// Marks the item played for the provider's user (watched reporting from the TV clients).
    func markPlayed(itemID: String) async throws
    func setFavorite(itemID: String, favorite: Bool) async throws
    func reportPlayback(itemID: String, event: OnDemandPlaybackEvent) async throws
    /// Changes an item's genres, tags, studios or content rating in the provider (Batch Edit).
    func editItemRecorded(itemID: String, edits: [MetadataEdit], expected: MetadataValues?,
                          record: @Sendable (MetadataValues, MetadataValues) throws -> Void) async throws
    func editItem(itemID: String, edits: [MetadataEdit]) async throws
}


struct RangeRead: Sendable {
    var data: Data
    /// Total file size from `Content-Range`, if the server sent one.
    var totalSize: Int64?
}

extension ProviderLibrary {
    var mediaLibrary: MediaLibrary { MediaLibrary(id: id, name: name, kind: kind) }
    /// Libraries whose top-level folders become video groups.
    var isVideoLibrary: Bool { kind == "homevideos" || kind == "musicvideos" }
}

struct CollectionPublishingInfo: Sendable {
    var serverID: String
    var version: String
    var supportedKinds: Set<String>
}

extension LibraryProvider {
    func libraryScan() async -> ProviderLibraryScan? { nil }

    func userData(ids: [String]) async throws -> [ProviderUserDataChange] {
        try await items(ids: ids).map { ProviderUserDataChange(id: $0.id, userData: $0.userData) }
    }

    func collectionPublishingInfo() async throws -> CollectionPublishingInfo {
        throw PublicationError("Collection publishing is unavailable for this provider.")
    }
    func mirrorCollection(marker: String, remoteID: String?, title: String, itemIDs: [String]) async throws -> String {
        throw PublicationError("Collection publishing is unavailable for this provider.")
    }
}
