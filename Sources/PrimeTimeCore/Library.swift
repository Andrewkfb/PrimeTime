public struct MediaLibrary: Codable, Sendable, Equatable {
    public let id: String
    public let name: String
    public let kind: String?

    public init(id: String, name: String, kind: String?) {
        self.id = id
        self.name = name
        self.kind = kind
    }
}

// M0 deliberately exposes only the operation exercised by the connection spike.
public protocol LibraryProvider: Sendable {
    func libraries() async throws -> [MediaLibrary]
}
