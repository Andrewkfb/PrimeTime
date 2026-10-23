import Foundation

enum LivePlatform: String, Codable, Sendable { case twitch, youtube }
enum LiveQuality: String, Codable, Sendable { case best, p1080 = "1080p", p720 = "720p" }

struct LiveCreator: Codable, Sendable, Equatable {
    var url: String
    var platform: LivePlatform
    var quality: LiveQuality

    init(url: String, quality: LiveQuality = .best) throws {
        let input = url.trimmingCharacters(in: .whitespacesAndNewlines)
        let candidate = input.hasPrefix("@") || input.hasPrefix("UC") ? "https://www.youtube.com/\(input.hasPrefix("UC") ? "channel/" : "")\(input)" : input
        guard let parts = URLComponents(string: candidate), parts.scheme?.lowercased() == "https",
              parts.user == nil, parts.password == nil, parts.port == nil, parts.query == nil, parts.fragment == nil,
              let host = parts.host?.lowercased() else { throw ChannelValidationError(description: "Enter a Twitch or YouTube creator URL.") }
        let path = parts.path.split(separator: "/").map(String.init)
        let platform: LivePlatform
        let canonical: String
        if ["twitch.tv", "www.twitch.tv"].contains(host), path.count == 1,
           Self.validName(path[0], allowed: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") {
            platform = .twitch
            canonical = "https://www.twitch.tv/\(path[0].lowercased())"
        } else if ["youtube.com", "www.youtube.com", "m.youtube.com"].contains(host),
                  path.count == 1, path[0].hasPrefix("@"),
                  Self.validHandle(String(path[0].dropFirst())) {
            platform = .youtube
            canonical = "https://www.youtube.com/\(path[0])"
        } else if ["youtube.com", "www.youtube.com", "m.youtube.com"].contains(host),
                  path.count == 2, path[0] == "channel", path[1].hasPrefix("UC"), path[1].count == 24,
                  Self.validName(path[1], allowed: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") {
            platform = .youtube
            canonical = "https://www.youtube.com/channel/\(path[1])"
        } else {
            throw ChannelValidationError(description: "Use a Twitch creator URL, a YouTube @handle, or a YouTube channel ID URL.")
        }
        self.url = canonical
        self.platform = platform
        self.quality = quality
    }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let url = try container.decode(String.self, forKey: .url)
        let quality = try container.decodeIfPresent(LiveQuality.self, forKey: .quality) ?? .best
        do { try self.init(url: url, quality: quality) }
        catch {
            throw DecodingError.dataCorruptedError(forKey: .url, in: container, debugDescription: "Invalid live creator URL.")
        }
        if let claimed = try container.decodeIfPresent(LivePlatform.self, forKey: .platform), claimed != platform {
            throw DecodingError.dataCorruptedError(forKey: .platform, in: container, debugDescription: "Creator platform does not match the URL.")
        }
    }

    private static func validName(_ text: String, allowed: String) -> Bool {
        !text.isEmpty && text.count <= 100 && text.allSatisfy { allowed.contains($0) }
    }

    private static func validHandle(_ text: String) -> Bool {
        !text.isEmpty && text.count <= 100 && text.allSatisfy { $0.isLetter || $0.isNumber || "._-".contains($0) }
    }

    var twitchLogin: String? { platform == .twitch ? URL(string: url)?.lastPathComponent : nil }
    var youtubeID: String? { platform == .youtube && url.contains("/channel/") ? URL(string: url)?.lastPathComponent : nil }
    var youtubeHandle: String? { platform == .youtube && url.contains("/@") ? URL(string: url)?.lastPathComponent : nil }
}

struct LiveStatus: Codable, Sendable, Equatable {
    var state: String // checking, live, offline, unavailable
    var title: String?
    var watchURL: String?
    var startedAt: Date?
    var checkedAt: Date?
    var message: String?

    static let checking = LiveStatus(state: "checking", title: nil, watchURL: nil, startedAt: nil, checkedAt: nil, message: nil)
}

struct LiveChannelStatus: Codable, Sendable {
    var creator: LiveCreator
    var status: LiveStatus
}
