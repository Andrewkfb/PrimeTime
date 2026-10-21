/// SplitMix64: a tiny PRNG whose output is identical on every platform and Swift version, so a
/// channel's shuffle for a given day never changes across restarts. Never use the system RNG or
/// `shuffled()` for scheduling.
struct SplitMix64: RandomNumberGenerator {
    private var state: UInt64

    init(seed: UInt64) { state = seed }

    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }

    /// A uniform value in `0..<bound` (rejection sampling, so no modulo bias).
    mutating func next(below bound: Int) -> Int {
        precondition(bound > 0)
        let bound = UInt64(bound)
        let limit = UInt64.max - UInt64.max % bound
        while true {
            let value = next()
            if value < limit { return Int(value % bound) }
        }
    }
}

/// FNV-1a over UTF-8, for stable seeds (Swift's `Hasher` is randomized per process).
func stableHash(_ text: String) -> UInt64 {
    var hash: UInt64 = 0xCBF2_9CE4_8422_2325
    for byte in text.utf8 {
        hash ^= UInt64(byte)
        hash &*= 0x0000_0100_0000_01B3
    }
    return hash
}

/// The seed for a channel's Random order on one local day (`yyyy-MM-dd`).
func dailySeed(channelID: Int, day: String) -> UInt64 {
    stableHash("primetime:\(channelID):\(day)")
}

/// Fisher–Yates with a deterministic generator.
func seededShuffle<T>(_ values: [T], seed: UInt64) -> [T] {
    var result = values
    var generator = SplitMix64(seed: seed)
    guard result.count > 1 else { return result }
    for index in stride(from: result.count - 1, to: 0, by: -1) {
        result.swapAt(index, generator.next(below: index + 1))
    }
    return result
}
