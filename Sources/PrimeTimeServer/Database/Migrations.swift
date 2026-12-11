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
    // 2: Channels, channel groups and the playout (M2).
    """
    CREATE TABLE channels (
        id INTEGER PRIMARY KEY,
        number INTEGER NOT NULL UNIQUE,
        name TEXT NOT NULL,
        logo_url TEXT,
        logo_file TEXT,
        order_mode TEXT NOT NULL DEFAULT 'custom',
        favorite INTEGER NOT NULL DEFAULT 0,
        program_hash TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE channel_entries (
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        kind TEXT NOT NULL,
        ref_id INTEGER NOT NULL,
        PRIMARY KEY (channel_id, position)
    );
    CREATE INDEX channel_entries_ref ON channel_entries(kind, ref_id);
    CREATE TABLE channel_groups (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE
    );
    CREATE TABLE channel_group_members (
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        group_id INTEGER NOT NULL REFERENCES channel_groups(id) ON DELETE CASCADE,
        PRIMARY KEY (channel_id, group_id)
    );
    CREATE TABLE airings (
        id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        start INTEGER NOT NULL,
        end INTEGER NOT NULL,
        item_id INTEGER NOT NULL REFERENCES items(id),
        seq_index INTEGER NOT NULL,
        seq_day TEXT
    );
    CREATE INDEX airings_channel_start ON airings(channel_id, start);
    CREATE INDEX airings_window ON airings(end, start);
    """,
    // 3: PrimeTime collections, Smart Rule channel entries, studios and favorite times (M4).
    """
    CREATE TABLE collections (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        sort_name TEXT,
        rule TEXT,
        rule_types TEXT NOT NULL DEFAULT '["movie","show"]',
        sort_by TEXT NOT NULL DEFAULT 'custom',
        direction TEXT NOT NULL DEFAULT 'forward',
        playback TEXT NOT NULL DEFAULT 'browse',
        autoplay TEXT NOT NULL DEFAULT 'default',
        in_movies INTEGER NOT NULL DEFAULT 0,
        image_url TEXT,
        image_file TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE collection_entries (
        collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        kind TEXT NOT NULL,
        ref_id INTEGER NOT NULL,
        PRIMARY KEY (collection_id, position)
    );
    CREATE INDEX collection_entries_ref ON collection_entries(kind, ref_id);
    ALTER TABLE channel_entries ADD COLUMN rule TEXT;
    ALTER TABLE channel_entries ADD COLUMN rule_types TEXT;
    ALTER TABLE channels ADD COLUMN follow_collection_order INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE items ADD COLUMN studios TEXT;
    ALTER TABLE items ADD COLUMN favorited_at TEXT;
    """,
    // 4: An on-demand display preference for folder-based video courses (M5).
    """
    ALTER TABLE video_groups ADD COLUMN numbered_course INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE video_groups ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE video_groups ADD COLUMN provider_id TEXT;
    ALTER TABLE collections ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0;
    """,
    // 5: Programmed schedules, filler and playout cuts (M6). Existing channels stay Simple.
    """
    ALTER TABLE channels ADD COLUMN programming TEXT NOT NULL DEFAULT '{}';
    CREATE TABLE airings_m6 (
        id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        start INTEGER NOT NULL,
        end INTEGER NOT NULL,
        item_id INTEGER REFERENCES items(id),
        seq_index INTEGER NOT NULL,
        seq_day TEXT,
        airing_kind TEXT NOT NULL DEFAULT 'program',
        in_point REAL NOT NULL DEFAULT 0,
        out_point REAL,
        guide_group TEXT,
        guide_title TEXT,
        guide_hidden INTEGER NOT NULL DEFAULT 0,
        loop INTEGER NOT NULL DEFAULT 0,
        cursor TEXT
    );
    INSERT INTO airings_m6 (id, channel_id, start, end, item_id, seq_index, seq_day)
      SELECT id, channel_id, start, end, item_id, seq_index, seq_day FROM airings;
    DROP TABLE airings;
    ALTER TABLE airings_m6 RENAME TO airings;
    CREATE INDEX airings_channel_start ON airings(channel_id, start);
    CREATE INDEX airings_window ON airings(end, start);
    CREATE INDEX airings_guide_group ON airings(channel_id, guide_group);
    """,
    // 6: Live creator configuration. The regular airings remain the offline fallback.
    """
    ALTER TABLE channels ADD COLUMN live_url TEXT;
    ALTER TABLE channels ADD COLUMN live_platform TEXT;
    ALTER TABLE channels ADD COLUMN live_quality TEXT NOT NULL DEFAULT 'best';
    """,
    // 7: Durable undo journal and daily API quota accounting (M7.5).
    """
    CREATE TABLE metadata_batches (id TEXT PRIMARY KEY, created_at TEXT NOT NULL);
    CREATE TABLE metadata_undo (
        batch_id TEXT NOT NULL REFERENCES metadata_batches(id) ON DELETE CASCADE,
        item_id INTEGER NOT NULL,
        provider_id TEXT NOT NULL,
        before_json TEXT NOT NULL,
        after_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        PRIMARY KEY (batch_id, item_id)
    );
    CREATE TABLE youtube_quota (day TEXT PRIMARY KEY, used INTEGER NOT NULL);
    """,
    // 8: Nested video folders. Original group identities and item ordering stay intact.
    """
    ALTER TABLE video_groups ADD COLUMN parent_id INTEGER REFERENCES video_groups(id);
    ALTER TABLE video_groups ADD COLUMN root_id INTEGER REFERENCES video_groups(id);
    UPDATE video_groups SET root_id = id;
    CREATE INDEX video_groups_parent ON video_groups(parent_id);
    CREATE VIEW video_group_members AS
      SELECT g.id AS group_id, i.id AS item_id FROM video_groups g JOIN items i
      ON i.video_group_id = COALESCE(g.root_id, g.id) AND
         (g.id = COALESCE(g.root_id, g.id) OR
          substr(i.path, 1, length(g.path) + 1) = g.path || '/');
    """,
    // 9: Opt-in, independently owned Jellyfin mirrors. Imported collections stay separate.
    """
    CREATE TABLE collection_publications (
      collection_id INTEGER PRIMARY KEY REFERENCES collections(id) ON DELETE CASCADE,
      marker TEXT NOT NULL UNIQUE,
      enabled INTEGER NOT NULL DEFAULT 0,
      server_id TEXT,
      remote_id TEXT,
      last_published TEXT,
      message TEXT NOT NULL DEFAULT 'Not published'
    );
    """,
    // 10: One-time Jellyfin imports keep their source identity across edits and retries.
    """
    ALTER TABLE collections ADD COLUMN jellyfin_import_id TEXT REFERENCES provider_collections(provider_id) ON DELETE SET NULL;
    CREATE UNIQUE INDEX collections_jellyfin_import ON collections(jellyfin_import_id);
    """,
    // 11: Watched filters and the Date Watched sort are retired. Saved configurations that used them keep their last
    // resolved order, captured once after the migrations finish (RetiredRules.captureIfPending).
    """
    CREATE TABLE retired_rule_results (
      scope TEXT NOT NULL,
      key TEXT NOT NULL,
      fingerprint TEXT NOT NULL,
      reasons TEXT NOT NULL,
      original TEXT NOT NULL,
      result TEXT,
      captured_at TEXT NOT NULL,
      PRIMARY KEY (scope, key)
    );
    INSERT INTO settings (key, value) VALUES ('retiredRuleCapture', 'pending')
      ON CONFLICT(key) DO UPDATE SET value = excluded.value;
    """,
    // 12: Retire live creator sources without touching channel identities, entries or airings.
    """
    UPDATE channels SET live_url = NULL, live_platform = NULL, live_quality = 'best'
      WHERE live_url IS NOT NULL OR live_platform IS NOT NULL OR live_quality <> 'best';
    DELETE FROM settings WHERE key = 'liveEnabled';
    DROP TABLE IF EXISTS youtube_quota;
    """,
]

extension Database {
    /// Applies any migrations newer than the stored schema version, each in its own transaction.
    func migrate(_ migrations: [String] = migrations) throws {
        try execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        let current = try query("SELECT MAX(version) AS version FROM schema_migrations").first?.int("version") ?? 0
        guard current <= migrations.count else { throw ConfigurationError("Database schema is newer than this server. Use a compatible server or restore a backup.") }
        for (index, sql) in migrations.enumerated() where index + 1 > current {
            try transaction {
                try execute(sql)
                if index + 1 == 8 { try VideoHierarchy.rebuild(self) }
                try run("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        index + 1, ISO8601DateFormatter().string(from: Date()))
            }
        }
        // Reads the fully migrated schema, so later migrations can't break it.
        if migrations.count >= 11 { try RetiredRules.captureIfPending(self) }
    }

    var schemaVersion: Int {
        (try? query("SELECT MAX(version) AS version FROM schema_migrations").first?.int("version")) ?? 0
    }
}
