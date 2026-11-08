import Foundation
import Hummingbird
#if canImport(Glibc)
import Glibc
#elseif canImport(Musl)
import Musl
#else
import Darwin
#endif

/// Held for the server's lifetime and for offline restore. Never unlink the lock inode.
final class ConfigLock {
    private let descriptor: Int32
    init(directory: String) throws {
        try FileManager.default.createDirectory(atPath: directory, withIntermediateDirectories: true)
        descriptor = open((directory as NSString).appendingPathComponent(".server.lock"), O_CREAT | O_RDWR, 0o600)
        guard descriptor >= 0 else { throw ConfigurationError("Cannot open the config lock.") }
        guard flock(descriptor, LOCK_EX | LOCK_NB) == 0 else {
            close(descriptor)
            throw ConfigurationError("PrimeTime is running against this config directory. Stop it before restoring.")
        }
    }
    deinit { flock(descriptor, LOCK_UN); close(descriptor) }
}

struct BackupArchive: Codable {
    struct File: Codable {
        var path: String
        var bytes: Int
        var crc32: String
        var data: Data
        init(path: String, data: Data) {
            self.path = path; self.data = data; bytes = data.count; crc32 = checksum(data)
        }
    }
    var formatVersion = 1
    var schemaVersion: Int
    var createdAt: String
    var files: [File]
}

/// CRC-32 checks accidental corruption, not authenticity. Backups are private, unencrypted state.
func checksum(_ data: Data) -> String {
    var crc: UInt32 = 0xffffffff
    for byte in data {
        crc ^= UInt32(byte)
        for _ in 0..<8 { crc = (crc >> 1) ^ (crc & 1 == 1 ? 0xedb88320 : 0) }
    }
    return String(format: "%08x", crc ^ 0xffffffff)
}

enum Backups {
    static let maxBytes = 64 * 1024 * 1024
    static let stateNames = ["primetime.sqlite", "primetime.sqlite-wal", "primetime.sqlite-shm", "logos", "images"]

    static func validPath(_ path: String) -> Bool {
        if path == "primetime.sqlite" { return true }
        let parts = path.split(separator: "/", omittingEmptySubsequences: false)
        return parts.count == 2 && ["logos", "images"].contains(String(parts[0])) && !parts[1].isEmpty
            && parts[1] != "." && parts[1] != ".."
            && parts[1].allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || "-_.".contains($0)) }
    }

    static func export(db: Database, directory: String) throws -> Data {
        try db.withLock {
            let temp = URL(fileURLWithPath: directory).appendingPathComponent(".primetime-backup-\(UUID()).sqlite")
            defer { try? FileManager.default.removeItem(at: temp) }
            try db.snapshot(to: temp.path)
            guard (try temp.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? Int.max) <= maxBytes else { throw ConfigurationError("Backup exceeds 64 MB.") }
            var files = [BackupArchive.File(path: "primetime.sqlite", data: try Data(contentsOf: temp))]
            var total = files[0].bytes
            // Only referenced artwork; credentials, logs, other backups and provider media are excluded.
            let references = try db.query("SELECT 'logos/' || logo_file AS path FROM channels WHERE logo_file IS NOT NULL UNION SELECT 'images/' || image_file AS path FROM collections WHERE image_file IS NOT NULL")
            for row in references {
                guard let path = row.string("path"), validPath(path) else { throw ConfigurationError("Invalid artwork path.") }
                let url = URL(fileURLWithPath: directory).appendingPathComponent(path)
                let parent = try url.deletingLastPathComponent().resourceValues(forKeys: [.isSymbolicLinkKey])
                guard parent.isSymbolicLink != true else { throw ConfigurationError("Artwork directories must not be symbolic links.") }
                let info = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
                guard info.isRegularFile == true, info.isSymbolicLink != true, total + (info.fileSize ?? maxBytes) <= maxBytes else {
                    throw ConfigurationError("Backup artwork is unavailable or the backup exceeds 64 MB.")
                }
                let data = try Data(contentsOf: url); total += data.count
                files.append(.init(path: path, data: data))
            }
            guard total <= maxBytes else { throw ConfigurationError("Backup exceeds 64 MB.") }
            let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
            return try encoder.encode(BackupArchive(schemaVersion: db.schemaVersion, createdAt: isoNow(), files: files))
        }
    }

    private struct Recovery: Codable {
        var previous: String
        var existed: [String]
    }

    /// A crash during replacement is rolled back before opening SQLite at the next startup.
    static func recoverInterruptedRestore(directory: String) throws {
        let root = URL(fileURLWithPath: directory)
        let marker = root.appendingPathComponent(".restore-in-progress.json")
        guard FileManager.default.fileExists(atPath: marker.path) else { return }
        let record = try JSONDecoder().decode(Recovery.self, from: Data(contentsOf: marker))
        guard record.previous.hasPrefix("restore-previous-"), !record.previous.contains("/"),
              record.existed.allSatisfy(stateNames.contains) else { throw ConfigurationError("Invalid restore recovery record.") }
        for name in stateNames {
            let old = root.appendingPathComponent(record.previous).appendingPathComponent(name)
            let target = root.appendingPathComponent(name)
            if FileManager.default.fileExists(atPath: old.path) {
                if FileManager.default.fileExists(atPath: target.path) { try FileManager.default.removeItem(at: target) }
                try FileManager.default.moveItem(at: old, to: target)
            } else if !record.existed.contains(name), FileManager.default.fileExists(atPath: target.path) {
                try FileManager.default.removeItem(at: target)
            }
        }
        try FileManager.default.removeItem(at: marker)
    }

    /// Caller must hold ConfigLock; staging and rollback stay on the config filesystem (also works at /config).
    static func restore(_ data: Data, directory: String) throws -> String {
        guard data.count <= maxBytes * 2 else { throw ConfigurationError("Backup archive is too large.") }
        let archive = try JSONDecoder().decode(BackupArchive.self, from: data)
        guard archive.formatVersion == 1, (1...migrations.count).contains(archive.schemaVersion),
              archive.files.count <= 10000, archive.files.filter({ $0.path == "primetime.sqlite" }).count == 1,
              Set(archive.files.map(\.path)).count == archive.files.count else {
            throw ConfigurationError("Unsupported backup format/schema or duplicate files.")
        }
        var total = 0
        for file in archive.files {
            total += file.data.count
            guard validPath(file.path), file.bytes == file.data.count, checksum(file.data) == file.crc32, total <= maxBytes else {
                throw ConfigurationError("Backup path, size or integrity check failed.")
            }
        }
        try recoverInterruptedRestore(directory: directory)
        let fm = FileManager.default
        let root = URL(fileURLWithPath: directory)
        let stage = root.appendingPathComponent(".restore-stage-\(UUID())")
        try fm.createDirectory(at: stage, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: stage) }
        for file in archive.files {
            let target = stage.appendingPathComponent(file.path)
            try fm.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true)
            try file.data.write(to: target)
        }
        try validateDatabase(stage: stage, archive: archive)
        let previous = "restore-previous-\(UUID())"
        let rollback = root.appendingPathComponent(previous)
        try fm.createDirectory(at: rollback, withIntermediateDirectories: false)
        let record = Recovery(previous: previous, existed: stateNames.filter { fm.fileExists(atPath: root.appendingPathComponent($0).path) })
        let marker = root.appendingPathComponent(".restore-in-progress.json")
        try JSONEncoder().encode(record).write(to: marker, options: .atomic)
        do {
            for name in record.existed { try fm.moveItem(at: root.appendingPathComponent(name), to: rollback.appendingPathComponent(name)) }
            for name in stateNames where fm.fileExists(atPath: stage.appendingPathComponent(name).path) {
                try fm.moveItem(at: stage.appendingPathComponent(name), to: root.appendingPathComponent(name))
            }
            try fm.removeItem(at: marker)
        } catch {
            try recoverInterruptedRestore(directory: directory)
            throw error
        }
        return rollback.path
    }

    private static func validateDatabase(stage: URL, archive: BackupArchive) throws {
        let db = try Database(path: stage.appendingPathComponent("primetime.sqlite").path)
        guard db.schemaVersion == archive.schemaVersion,
              try db.query("PRAGMA integrity_check").first?.string("integrity_check") == "ok",
              try db.query("PRAGMA foreign_key_check").isEmpty else { throw ConfigurationError("Backup database integrity check failed.") }
        try db.migrate()
        let refs = try db.query("SELECT 'logos/' || logo_file AS path FROM channels WHERE logo_file IS NOT NULL UNION SELECT 'images/' || image_file AS path FROM collections WHERE image_file IS NOT NULL")
        let paths = Set(archive.files.map(\.path))
        guard refs.allSatisfy({ paths.contains($0.string("path") ?? "") }) else { throw ConfigurationError("Backup is missing referenced artwork.") }
        try db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    }
}

func addBackupRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    api.get("system/backup") { _, _ -> Response in
        let data = try Backups.export(db: services.db, directory: services.configDirectory)
        var headers = HTTPFields()
        headers[.contentType] = "application/json"
        headers[.contentDisposition] = "attachment; filename=\"primetime-backup.json\""
        headers[.cacheControl] = "no-store"
        return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(bytes: data)))
    }
}
