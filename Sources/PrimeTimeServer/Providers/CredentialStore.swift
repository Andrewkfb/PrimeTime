import Foundation
#if canImport(Glibc)
import Glibc
#elseif canImport(Musl)
import Musl
#else
import Darwin
#endif

/// Jellyfin credentials entered in the web admin. Lives in `credentials.json` in the config directory,
/// never in SQLite and never in backups.
struct SavedCredentials: Codable, Sendable, Equatable {
    struct PersonalAccount: Codable, Sendable, Equatable {
        /// Nil explicitly disables personal data. An absent selection in files from earlier versions inherits the old user ID.
        var userID: String?
        var name: String?
    }

    var url: String
    var apiKey: String
    var personalAccount: PersonalAccount?
    private var previousUserID: String? = nil

    private enum CodingKeys: String, CodingKey { case url, apiKey, personalAccount }
    private enum PreviousKeys: String, CodingKey { case userID, viewerName }

    init(url: String, apiKey: String, personalAccount: PersonalAccount? = nil) {
        self.url = url
        self.apiKey = apiKey
        self.personalAccount = personalAccount
    }

    init(from decoder: any Decoder) throws {
        let current = try decoder.container(keyedBy: CodingKeys.self)
        url = try current.decode(String.self, forKey: .url)
        apiKey = try current.decode(String.self, forKey: .apiKey)
        personalAccount = try current.decodeIfPresent(PersonalAccount.self, forKey: .personalAccount)

        let previous = try decoder.container(keyedBy: PreviousKeys.self)
        previousUserID = try previous.decodeIfPresent(String.self, forKey: .userID)
        if personalAccount == nil, let previousUserID {
            personalAccount = .init(userID: previousUserID, name: try previous.decodeIfPresent(String.self, forKey: .viewerName))
        }
    }

    func configuration() throws -> JellyfinConfiguration {
        try JellyfinConfiguration(url: url, apiKey: apiKey, personalAccount: personalAccount, previousUserID: previousUserID)
    }
}

/// Reads and writes `credentials.json` (mode 0600, replaced atomically). All access is serialized, so a
/// read-modify-write through `update` cannot interleave with another one in this process.
final class CredentialStore: @unchecked Sendable {
    static let fileName = "credentials.json"
    static let maxBytes = 64 * 1024

    let path: String
    private let directory: String
    private let lock = NSLock()

    init(directory: String) {
        self.directory = directory
        self.path = (directory as NSString).appendingPathComponent(Self.fileName)
    }

    /// The saved credentials, or nil when the file is missing, unreadable or not valid. Never throws and
    /// never reports file contents.
    func load() -> SavedCredentials? {
        lock.lock(); defer { lock.unlock() }
        return read()
    }

    func save(_ credentials: SavedCredentials) throws {
        lock.lock(); defer { lock.unlock() }
        try persist(credentials)
    }

    /// Removes the file. A missing file is fine.
    func clear() throws {
        lock.lock(); defer { lock.unlock() }
        do { try FileManager.default.removeItem(atPath: path) } catch let error as CocoaError where error.code == .fileNoSuchFile {}
    }

    /// Reads the current value, lets `change` produce the new one (nil removes the file) and stores it.
    func update(_ change: (SavedCredentials?) throws -> SavedCredentials?) throws {
        lock.lock(); defer { lock.unlock() }
        if let next = try change(read()) {
            try persist(next)
        } else {
            do { try FileManager.default.removeItem(atPath: path) } catch let error as CocoaError where error.code == .fileNoSuchFile {}
        }
    }

    // MARK: Private (lock held)

    private func read() -> SavedCredentials? {
        guard let handle = FileHandle(forReadingAtPath: path) else { return nil }
        defer { try? handle.close() }
        guard let data = try? handle.read(upToCount: Self.maxBytes + 1), data.count <= Self.maxBytes,
              let credentials = try? JSONDecoder().decode(SavedCredentials.self, from: data),
              !credentials.url.isEmpty, !credentials.apiKey.isEmpty else { return nil }
        return credentials
    }

    private func persist(_ credentials: SavedCredentials) throws {
        try FileManager.default.createDirectory(atPath: directory, withIntermediateDirectories: true)
        let data = try JSONEncoder().encode(credentials)
        let temp = (directory as NSString).appendingPathComponent(".credentials-\(UUID().uuidString).tmp")
        // Exclusive create with the final mode, so the secret is never readable by anyone else.
        let descriptor = open(temp, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        guard descriptor >= 0 else { throw ConfigurationError("Cannot save the Jellyfin credentials.") }
        do {
            guard fchmod(descriptor, 0o600) == 0 else { throw ConfigurationError("Cannot save the Jellyfin credentials.") }
            try data.withUnsafeBytes { buffer in
                var offset = 0
                while offset < buffer.count {
                    let written = write(descriptor, buffer.baseAddress! + offset, buffer.count - offset)
                    guard written > 0 else { throw ConfigurationError("Cannot save the Jellyfin credentials.") }
                    offset += written
                }
            }
            guard fsync(descriptor) == 0 else { throw ConfigurationError("Cannot save the Jellyfin credentials.") }
        } catch {
            close(descriptor)
            unlink(temp)
            throw error
        }
        close(descriptor)
        guard rename(temp, path) == 0 else {
            unlink(temp)
            throw ConfigurationError("Cannot save the Jellyfin credentials.")
        }
    }
}
