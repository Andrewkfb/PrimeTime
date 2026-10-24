import Foundation

/// Reserve units before sending, including failed calls. Pacific midnight matches YouTube's quota day.
struct YouTubeBudget {
    static let limit = 9000 // Leave 1,000 units for other project usage and manual diagnostics.
    let db: Database
    func used(at now: Date = Date()) throws -> Int {
        try db.query("SELECT used FROM youtube_quota WHERE day = ?", Self.day(now)).first?.int("used") ?? 0
    }
    func reserve(at now: Date = Date()) throws {
        try db.transaction {
            guard try used(at: now) < Self.limit else { throw LiveError.quotaExhausted }
            try db.run("INSERT INTO youtube_quota (day, used) VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET used = used + 1", Self.day(now))
            try db.run("DELETE FROM youtube_quota WHERE day < ?", Self.day(now.addingTimeInterval(-7 * 86400)))
        }
    }
    static func day(_ date: Date) -> String {
        let format = DateFormatter(); format.locale = Locale(identifier: "en_US_POSIX")
        format.timeZone = TimeZone(identifier: "America/Los_Angeles"); format.dateFormat = "yyyy-MM-dd"
        return format.string(from: date)
    }
}

struct LiveDiagnostics: Codable, Sendable {
    var sidecar: String
    var streamlinkVersion: String?
    var twitchToken: String
    var youtubeUsed: Int
    var youtubeBudget: Int
    var youtubeDay: String
}
