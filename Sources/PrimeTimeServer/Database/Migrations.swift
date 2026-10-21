import Foundation

/// Ordered schema migrations. Never edit a shipped migration; append a new one.
let migrations: [String] = [
    // 1: Library cache mirrored from the provider (M1).
    """
    CREATE TABLE libraries (
        id INTEGER PRIMARY KEY,
        provider_id TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        kind TEXT,
        locations TEXT NOT NULL DEFAULT '[]',
        missing INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE video_groups (
        id INTEGER PRIMARY KEY,
        library_id INTEGER NOT NULL REFERENCES libraries(id),
        name TEXT NOT NULL,
        path TEXT NOT NULL UNIQUE,
        missing INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        provider_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        library_id INTEGER REFERENCES libraries(id),
        path TEXT,
        title TEXT NOT NULL,
        sort_title TEXT NOT NULL,
        overview TEXT,
        year INTEGER,
        premiere_date TEXT,
        official_rating TEXT,
        community_rating REAL,
        critic_rating REAL,
        series_id INTEGER REFERENCES items(id),
        season_id INTEGER REFERENCES items(id),
        season_number INTEGER,
        episode_number INTEGER,
        video_group_id INTEGER REFERENCES video_groups(id),
        relative_path TEXT,
        group_order INTEGER,
        runtime_ticks INTEGER,
        file_size INTEGER,
        container TEXT,
        video_codec TEXT,
        video_profile TEXT,
        width INTEGER,
        height INTEGER,
        audio_codec TEXT,
        audio_channels INTEGER,
        streams TEXT NOT NULL DEFAULT '[]',
        people TEXT NOT NULL DEFAULT '[]',
        genres TEXT NOT NULL DEFAULT '[]',
        tags TEXT NOT NULL DEFAULT '[]',
        provider_ids TEXT NOT NULL DEFAULT '{}',
        image_tag TEXT,
        date_added TEXT,
        played INTEGER NOT NULL DEFAULT 0,
        favorite INTEGER NOT NULL DEFAULT 0,
        play_count INTEGER NOT NULL DEFAULT 0,
        position_ticks INTEGER NOT NULL DEFAULT 0,
        last_played TEXT,
        missing INTEGER NOT NULL DEFAULT 0,
        problems TEXT NOT NULL DEFAULT '',
        faststart INTEGER,
        faststart_size INTEGER,
        synced_at TEXT NOT NULL
    );
    CREATE INDEX items_kind ON items(kind, missing);
    CREATE INDEX items_path ON items(path);
    CREATE INDEX items_series ON items(series_id);
    CREATE INDEX items_group ON items(video_group_id);
    CREATE TABLE provider_collections (
        id INTEGER PRIMARY KEY,
        provider_id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        sort_title TEXT NOT NULL,
        overview TEXT,
        image_tag TEXT,
        missing INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE provider_collection_items (
        collection_id INTEGER NOT NULL REFERENCES provider_collections(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        item_id INTEGER NOT NULL REFERENCES items(id),
        PRIMARY KEY (collection_id, position)
    );
    CREATE TABLE sync_runs (
        id INTEGER PRIMARY KEY,
        trigger TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        error TEXT,
        summary TEXT
    );
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
]

extension Database {
    /// Applies any migrations newer than the stored schema version, each in its own transaction.
    func migrate(_ migrations: [String] = migrations) throws {
        try execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        let current = try query("SELECT MAX(version) AS version FROM schema_migrations").first?.int("version") ?? 0
        for (index, sql) in migrations.enumerated() where index + 1 > current {
            try transaction {
                try execute(sql)
                try run("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        index + 1, ISO8601DateFormatter().string(from: Date()))
            }
        }
    }

    var schemaVersion: Int {
        (try? query("SELECT MAX(version) AS version FROM schema_migrations").first?.int("version")) ?? 0
    }
}
