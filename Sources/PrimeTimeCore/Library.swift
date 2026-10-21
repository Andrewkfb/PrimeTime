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
