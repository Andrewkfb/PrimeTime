import Foundation

// Channel, guide and settings types shared by the server and the TV clients.

public enum OrderMode: String, Codable, Sendable, CaseIterable {
    /// Entries in the order you arrange them; each entry plays in its natural order.
    case custom
    /// Everything shuffled, reshuffled each local day.
    case random
    /// Oldest release first.
    case releaseDate
    /// All of one show before cycling to the next.
    case show
    /// One season of a show, then a season of the next show.
    case season
    /// Episodes by season and episode number, interleaving shows.
    case seasonEpisode
    /// Blocks of three episodes per show, taking turns.
    case miniMarathon
}

public struct ChannelSummary: Codable, Sendable, Equatable {
    public var id: Int
    public var number: Int
    public var name: String
    /// An uploaded or linked logo, or a generated one.
    public var logoURL: String
    public var favorite: Bool
    public var groupIDs: [Int]
    public var orderMode: OrderMode
    public var entryCount: Int

    public init(id: Int, number: Int, name: String, logoURL: String, favorite: Bool, groupIDs: [Int],
                orderMode: OrderMode, entryCount: Int) {
        self.id = id
        self.number = number
        self.name = name
        self.logoURL = logoURL
        self.favorite = favorite
        self.groupIDs = groupIDs
        self.orderMode = orderMode
        self.entryCount = entryCount
    }
}

public struct ChannelGroupInfo: Codable, Sendable, Equatable {
    public var id: Int
    public var name: String
    public var channelCount: Int

    public init(id: Int, name: String, channelCount: Int) {
        self.id = id
        self.name = name
        self.channelCount = channelCount
    }
}

/// `GET /api/channels`: every channel by number, plus the channel groups.
public struct ChannelList: Codable, Sendable, Equatable {
    public var channels: [ChannelSummary]
    public var groups: [ChannelGroupInfo]

    public init(channels: [ChannelSummary], groups: [ChannelGroupInfo]) {
        self.channels = channels
        self.groups = groups
    }
}

/// `PUT /api/channels/{id}/favorite`.
public struct FavoriteRequest: Codable, Sendable, Equatable {
    public var favorite: Bool

    public init(favorite: Bool) { self.favorite = favorite }
}

public struct Airing: Codable, Sendable, Equatable {
    public var id: Int
    public var channelID: Int
    public var start: Date
    public var end: Date
    public var itemID: Int
    /// movie, episode or video
    public var kind: String
    public var title: String
    /// Episode code and title, or the series or group name.
    public var subtitle: String?
    public var seriesTitle: String?
    public var seasonNumber: Int?
    public var episodeNumber: Int?
    public var year: Int?
    public var officialRating: String?
    public var overview: String?
    /// Artwork through PrimeTime (relative to the server).
    public var imageURL: String?
    /// The Jellyfin direct-play URL; play it from `now - start`.
    public var streamURL: String?
    /// program, filler, fallback, live or offAir. nil is a program from an older server.
    public var airingKind: String?
    /// Seconds within the source file. nil inPoint is zero; nil outPoint is the natural end.
    public var inPoint: Double?
    public var outPoint: Double?
    public var loop: Bool?
    public var guideGroup: String?
    public var guideTitle: String?
    public var guideHidden: Bool?

    public init(id: Int, channelID: Int, start: Date, end: Date, itemID: Int, kind: String, title: String,
                subtitle: String? = nil, seriesTitle: String? = nil, seasonNumber: Int? = nil, episodeNumber: Int? = nil,
                year: Int? = nil, officialRating: String? = nil, overview: String? = nil, imageURL: String? = nil,
                streamURL: String? = nil, airingKind: String? = nil, inPoint: Double? = nil, outPoint: Double? = nil,
                loop: Bool? = nil, guideGroup: String? = nil, guideTitle: String? = nil, guideHidden: Bool? = nil) {
        self.id = id
        self.channelID = channelID
        self.start = start
        self.end = end
        self.itemID = itemID
        self.kind = kind
        self.title = title
        self.subtitle = subtitle
        self.seriesTitle = seriesTitle
        self.seasonNumber = seasonNumber
        self.episodeNumber = episodeNumber
        self.year = year
        self.officialRating = officialRating
        self.overview = overview
        self.imageURL = imageURL
        self.streamURL = streamURL
        self.airingKind = airingKind; self.inPoint = inPoint; self.outPoint = outPoint; self.loop = loop
        self.guideGroup = guideGroup; self.guideTitle = guideTitle; self.guideHidden = guideHidden
    }

    public func mediaOffset(at date: Date) -> Double {
        let offset = max(0, date.timeIntervalSince(start))
        let point = inPoint ?? 0
        if loop == true, let end = outPoint, end > point { return point + offset.truncatingRemainder(dividingBy: end - point) }
        return point + offset
    }

    public var isCompleteProgram: Bool { (airingKind ?? "program") == "program" && (inPoint ?? 0) == 0 && outPoint == nil }
}

public struct GuideChannel: Codable, Sendable, Equatable {
    public var channel: ChannelSummary
    public var airings: [Airing]

    public init(channel: ChannelSummary, airings: [Airing]) {
        self.channel = channel
        self.airings = airings
    }
}

public struct GuideResponse: Codable, Sendable, Equatable {
    public var from: Date
    public var to: Date
    /// Channels matching the filter, before the channel window was applied.
    public var totalChannels: Int
    public var channels: [GuideChannel]
    public var timeZone: String?

    public init(from: Date, to: Date, totalChannels: Int, channels: [GuideChannel], timeZone: String? = nil) {
        self.from = from
        self.to = to
        self.totalChannels = totalChannels
        self.channels = channels
        self.timeZone = timeZone
    }
}

public struct NowResponse: Codable, Sendable, Equatable {
    public var channel: ChannelSummary
    public var current: Airing?
    public var next: Airing?

    public init(channel: ChannelSummary, current: Airing?, next: Airing?) {
        self.channel = channel
        self.current = current
        self.next = next
    }
}

/// Settings every Apple TV (and, from M8, every TV client) reads from the server.
public struct AppleTVSettings: Codable, Sendable, Equatable {
    public enum Transition: String, Codable, Sendable, CaseIterable { case `static`, clip, none }
    public enum AutoPlay: String, Codable, Sendable, CaseIterable { case next, prompt, off }

    public var bootToLastChannel = true
    /// 3, 5 or 8.
    public var bannerSeconds = 5
    /// 120, 150 or 180.
    public var guideWindowMinutes = 150
    public var transition = Transition.static
    /// A library video used when `transition` is `clip` (M5).
    public var transitionClipItemID: Int?
    public var transitionWaitForReady = true
    public var transitionSound = false
    /// 2, 3 or 0 for off.
    public var holdToJumpSeconds = 2
    /// On-demand Auto Play (M5).
    public var autoPlay = AutoPlay.next

    public init() {}

    // Missing keys keep their defaults, so older stored settings and partial updates decode.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let defaults = AppleTVSettings()
        bootToLastChannel = try container.decodeIfPresent(Bool.self, forKey: .bootToLastChannel) ?? defaults.bootToLastChannel
        bannerSeconds = try container.decodeIfPresent(Int.self, forKey: .bannerSeconds) ?? defaults.bannerSeconds
        guideWindowMinutes = try container.decodeIfPresent(Int.self, forKey: .guideWindowMinutes) ?? defaults.guideWindowMinutes
        transition = try container.decodeIfPresent(Transition.self, forKey: .transition) ?? defaults.transition
        transitionClipItemID = try container.decodeIfPresent(Int.self, forKey: .transitionClipItemID)
        transitionWaitForReady = try container.decodeIfPresent(Bool.self, forKey: .transitionWaitForReady) ?? defaults.transitionWaitForReady
        transitionSound = try container.decodeIfPresent(Bool.self, forKey: .transitionSound) ?? defaults.transitionSound
        holdToJumpSeconds = try container.decodeIfPresent(Int.self, forKey: .holdToJumpSeconds) ?? defaults.holdToJumpSeconds
        autoPlay = try container.decodeIfPresent(AutoPlay.self, forKey: .autoPlay) ?? defaults.autoPlay
    }

    public static let bannerChoices = [3, 5, 8]
    public static let guideWindowChoices = [120, 150, 180]
    public static let holdChoices = [0, 2, 3]

    public var isValid: Bool {
        Self.bannerChoices.contains(bannerSeconds) && Self.guideWindowChoices.contains(guideWindowMinutes)
            && Self.holdChoices.contains(holdToJumpSeconds) && (transition != .clip || transitionClipItemID != nil)
    }
}
