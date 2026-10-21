import Foundation

// Reports from TV clients about what they played.

/// `POST /api/playback/problems`: a client couldn't play an airing's file (a 404, an unsupported
/// file or a network failure) and skipped to the next airing.
public struct PlaybackProblemReport: Codable, Sendable, Equatable {
    public var itemID: Int
    public var channelID: Int?
    public var airingID: Int?
    /// What the player said, for the server log. Never shown to other clients.
    public var message: String

    public init(itemID: Int, channelID: Int? = nil, airingID: Int? = nil, message: String) {
        self.itemID = itemID
        self.channelID = channelID
        self.airingID = airingID
        self.message = message
    }
}

public struct PlaybackProblemResult: Codable, Sendable, Equatable {
    /// `removed` when the provider no longer has the item (it's marked missing and the channels
    /// that used it are rebuilt), `rechecked` when it's still there and gets re-synced.
    public var action: String

    public init(action: String) { self.action = action }
}
