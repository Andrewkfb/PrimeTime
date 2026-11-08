import Foundation

/// Small, stable TV-facing models. All media URLs still point directly at Jellyfin.
public struct OnDemandItem: Codable, Sendable, Identifiable, Equatable {
    public var id: Int
    public var kind: String
    public var title: String
    public var subtitle: String?
    public var imageURL: String?
    public var runtimeTicks: Int64?
    public var positionTicks: Int64
    public var played: Bool
    public var favorite: Bool
    public var seasonNumber: Int?
    public var episodeNumber: Int?
    public var playable: Bool

    public init(id: Int, kind: String, title: String, subtitle: String? = nil, imageURL: String? = nil,
                runtimeTicks: Int64? = nil, positionTicks: Int64 = 0, played: Bool = false,
                favorite: Bool = false, seasonNumber: Int? = nil, episodeNumber: Int? = nil, playable: Bool = true) {
        self.id = id; self.kind = kind; self.title = title; self.subtitle = subtitle
        self.imageURL = imageURL; self.runtimeTicks = runtimeTicks; self.positionTicks = positionTicks
        self.played = played; self.favorite = favorite; self.seasonNumber = seasonNumber
        self.episodeNumber = episodeNumber; self.playable = playable
    }
}

public struct OnDemandShelf: Codable, Sendable {
    public var title: String
    public var items: [OnDemandItem]

    public init(title: String, items: [OnDemandItem]) { self.title = title; self.items = items }
}

public struct OnDemandHome: Codable, Sendable {
    public var shelves: [OnDemandShelf]

    public init(shelves: [OnDemandShelf]) { self.shelves = shelves }
}

public struct OnDemandChannel: Codable, Sendable {
    public var number: Int
    public var name: String
    public var current: Bool
    public var starts: Date

    public init(number: Int, name: String, current: Bool, starts: Date) {
        self.number = number; self.name = name; self.current = current; self.starts = starts
    }
}

public struct OnDemandDetail: Codable, Sendable {
    public var item: OnDemandItem
    public var overview: String?
    public var streamURL: String?
    public var children: [OnDemandItem]
    public var similar: [OnDemandItem]
    public var channels: [OnDemandChannel]
    public var nextItemID: Int?
    public var numberedCourse: Bool
    /// A play-in-order collection can override the server-wide behavior.
    public var autoPlay: AppleTVSettings.AutoPlay? = nil
    /// Ordered playable siblings for a directly opened episode/video. Leaves keep children empty.
    public var siblings: [OnDemandItem]? = nil
    public var folders: [OnDemandItem]? = nil
    public var parent: OnDemandItem? = nil

    public init(item: OnDemandItem, overview: String?, streamURL: String?, children: [OnDemandItem],
                similar: [OnDemandItem], channels: [OnDemandChannel], nextItemID: Int?, numberedCourse: Bool,
                autoPlay: AppleTVSettings.AutoPlay? = nil, siblings: [OnDemandItem]? = nil, folders: [OnDemandItem]? = nil, parent: OnDemandItem? = nil) {
        self.item = item; self.overview = overview; self.streamURL = streamURL; self.children = children
        self.similar = similar; self.channels = channels; self.nextItemID = nextItemID
        self.numberedCourse = numberedCourse; self.autoPlay = autoPlay
        self.siblings = siblings; self.folders = folders; self.parent = parent
    }
}

public struct OnDemandPlaybackEvent: Codable, Sendable {
    public enum Kind: String, Codable, Sendable { case started, progress, stopped }
    public var kind: Kind
    public var positionTicks: Int64
    public var paused: Bool
    public var ended: Bool
    public var sessionID: String?

    public init(kind: Kind, positionTicks: Int64, paused: Bool = false, ended: Bool = false,
                sessionID: String? = nil) {
        self.kind = kind; self.positionTicks = positionTicks; self.paused = paused; self.ended = ended
        self.sessionID = sessionID
    }
}
