import Foundation
import PrimeTimeCore

enum LiveOverlay {
    static func apply(_ airings: [Airing], channelID: Int, status: LiveStatus, from: Date, to: Date, now: Date = Date()) -> [Airing] {
        guard status.state == "live", to > now else { return airings }
        // Keep one stable ID and start across guide windows so TV clients can merge chunks.
        let start = min(now, status.startedAt ?? status.checkedAt ?? now)
        let end = now.addingTimeInterval(8 * 86_400)
        var previous = airings.compactMap { airing -> Airing? in
            guard airing.start < start else { return nil }
            var copy = airing
            if copy.end > start { copy.end = start }
            return copy.end > copy.start ? copy : nil
        }
        previous.append(Airing(id: -channelID, channelID: channelID, start: start, end: end, itemID: 0,
                               kind: "live", title: "🔴 LIVE: \(status.title ?? "Live now")", subtitle: "Live now",
                               streamURL: nil, airingKind: "live"))
        return previous
    }
}
