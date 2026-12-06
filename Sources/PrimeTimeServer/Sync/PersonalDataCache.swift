import Foundation

/// The account whose Jellyfin user data is in SQLite. A new account becomes ready after a
/// full catalog write, so missing user data isn't mistaken for a negative rule match.
struct PersonalDataCache {
    enum State: String { case none, pending, ready }

    let db: Database
    private static let key = "jellyfinPersonalDataScope"

    func state() throws -> State {
        guard let saved = try value() else { return .ready } // Database predates account tracking.
        return saved == "none" ? .none : saved.hasPrefix("pending\n") ? .pending : .ready
    }

    func prepare(for configuration: JellyfinConfiguration?) throws {
        try db.transaction {
            let saved = try value()
            let id = configuration?.personalUserID
            let scope = id.flatMap { id in
                configuration.map { "\($0.baseURL.absoluteString)\n\(id.lowercased().replacingOccurrences(of: "-", with: ""))" }
            }
            if let scope, saved == "ready\n" + scope || saved == "pending\n" + scope { return }
            if scope == nil, saved == "none" { return }

            // The inherited viewer on the first restart still owns the old cache.
            if saved == nil, let scope, let id, let viewer = configuration?.userID, sameJellyfinID(id, viewer) {
                try set("ready\n" + scope)
                return
            }
            try db.run("""
                UPDATE items SET favorite = 0, played = 0, position_ticks = 0, play_count = 0,
                    last_played = NULL, favorited_at = NULL
                WHERE favorite <> 0 OR played <> 0 OR position_ticks <> 0 OR play_count <> 0
                    OR last_played IS NOT NULL OR favorited_at IS NOT NULL
                """)
            try db.run("UPDATE video_groups SET favorite = 0 WHERE provider_id IS NOT NULL AND favorite <> 0")
            try set(scope.map { "pending\n" + $0 } ?? "none")
        }
    }

    /// Called in the same transaction as the successful catalog write.
    func completeFullSync() throws {
        if let saved = try value(), saved.hasPrefix("pending\n") {
            try set("ready\n" + saved.dropFirst("pending\n".count))
        }
    }

    func containsViewerData(for provider: any LibraryProvider) throws -> Bool {
        guard let jellyfin = provider as? JellyfinClient else { return true }
        guard let viewer = jellyfin.configuration.userID, let account = jellyfin.configuration.personalUserID,
              sameJellyfinID(viewer, account) else { return false }
        return try state() == .ready
    }

    private func value() throws -> String? {
        try db.query("SELECT value FROM settings WHERE key = ?", Self.key).first?.string("value")
    }

    private func set(_ value: String) throws {
        try db.run("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", Self.key, value)
    }
}
