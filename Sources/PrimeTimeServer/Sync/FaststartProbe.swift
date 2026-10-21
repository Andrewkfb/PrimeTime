import Foundation

/// Walks an MP4's top-level boxes with small range reads to find whether `moov` comes before `mdat`.
/// Typically two or three 16-byte reads (ftyp, maybe free, then moov or mdat).
enum FaststartProbe {
    struct Result: Equatable {
        /// nil when the file ended or was malformed before either box appeared.
        var faststart: Bool?
        var fileSize: Int64?
    }

    static let maxBoxes = 32

    static func probe(itemID: String, provider: any LibraryProvider) async throws -> Result {
        var offset: Int64 = 0
        var fileSize: Int64?
        for _ in 0..<maxBoxes {
            if let fileSize, offset >= fileSize { break }
            let read = try await provider.readBytes(itemID: itemID, range: offset...(offset + 15))
            fileSize = fileSize ?? read.totalSize
            let bytes = [UInt8](read.data)
            guard bytes.count >= 8 else { break }
            let size32 = bytes[0..<4].reduce(UInt64(0)) { $0 << 8 | UInt64($1) }
            let type = String(decoding: bytes[4..<8], as: UTF8.self)
            if type == "moov" { return Result(faststart: true, fileSize: fileSize) }
            if type == "mdat" { return Result(faststart: false, fileSize: fileSize) }
            let boxSize: UInt64
            switch size32 {
            case 0: return Result(faststart: nil, fileSize: fileSize) // runs to end of file without moov/mdat
            case 1:
                guard bytes.count >= 16 else { return Result(faststart: nil, fileSize: fileSize) }
                boxSize = bytes[8..<16].reduce(UInt64(0)) { $0 << 8 | UInt64($1) }
                guard boxSize >= 16 else { return Result(faststart: nil, fileSize: fileSize) }
            default:
                boxSize = size32
                guard boxSize >= 8 else { return Result(faststart: nil, fileSize: fileSize) }
            }
            guard boxSize < UInt64(Int64.max) - UInt64(offset) else { break }
            offset += Int64(boxSize)
        }
        return Result(faststart: nil, fileSize: fileSize)
    }
}
