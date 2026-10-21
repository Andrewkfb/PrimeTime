import Foundation

/// FNV-1a over UTF-8, for stable seeds and colors (Swift's `Hasher` is randomized per process).
public func stableHash(_ text: String) -> UInt64 {
    var hash: UInt64 = 0xCBF2_9CE4_8422_2325
    for byte in text.utf8 {
        hash ^= UInt64(byte)
        hash &*= 0x0000_0100_0000_01B3
    }
    return hash
}

/// The logo a channel gets when none is uploaded or linked: initials and the number on a color picked
/// from the name. The server serves it as SVG; the TV clients draw it natively (tvOS can't decode SVG).
public struct GeneratedLogo: Sendable, Equatable {
    public static let palette = ["#2f5bd3", "#b4472c", "#2e7d4f", "#7b3fb0", "#a26200", "#1f7a8c", "#a8325e", "#4d5b6b"]

    public var number: Int
    /// Up to two letters or digits.
    public var initials: String
    /// `#rrggbb`.
    public var color: String

    public init(number: Int, name: String) {
        self.number = number
        initials = name.split(separator: " ").compactMap { $0.first(where: { $0.isLetter || $0.isNumber }) }
            .prefix(2).map(String.init).joined().uppercased()
        color = Self.palette[Int(stableHash(name) % UInt64(Self.palette.count))]
    }
}

extension ChannelSummary {
    /// The server's generated-logo path; any other `logoURL` is an upload or a link.
    public var usesGeneratedLogo: Bool { logoURL == "/api/channels/\(id)/logo" }
}
