import Foundation

/// Why an item can't direct-play on Apple TV (or, for `faststart`, why it is slow to start).
enum MediaProblem: String, Codable, Sendable, CaseIterable, Comparable {
    /// Not an MP4/M4V file.
    case container
    /// Video isn't H.264 or HEVC, or there's no video stream.
    case video
    /// HEVC tagged hev1; Apple players need hvc1.
    case videoTag
    /// The default audio track isn't AAC, AC3 or EAC3.
    case audio
    /// The provider no longer has the file.
    case missing
    /// The `moov` atom comes after `mdat`. A warning only: the item stays on channels.
    case faststart

    /// Every problem except `faststart` keeps the item off channels.
    var blocksPlayback: Bool { self != .faststart }

    var summary: String {
        switch self {
        case .container: "Not an MP4 file"
        case .video: "Video codec isn't H.264 or HEVC"
        case .videoTag: "HEVC is tagged hev1 instead of hvc1"
        case .audio: "Audio codec isn't AAC, AC3 or EAC3"
        case .missing: "File is missing from Jellyfin"
        case .faststart: "Slow to start: the moov atom is at the end of the file"
        }
    }

    static func < (lhs: MediaProblem, rhs: MediaProblem) -> Bool {
        allCases.firstIndex(of: lhs)! < allCases.firstIndex(of: rhs)!
    }
}

enum Eligibility {
    static let extensions: Set<String> = ["mp4", "m4v"]
    static let videoCodecs: Set<String> = ["h264", "hevc"]
    static let audioCodecs: Set<String> = ["aac", "ac3", "eac3"]

    static func defaultStream(_ type: String, in streams: [ProviderStream]) -> ProviderStream? {
        let matching = streams.filter { $0.type == type }
        return matching.first(where: \.isDefault) ?? matching.first
    }

    /// Problems found from the file name and stream info. `faststart` is the probe's result, if known.
    static func problems(path: String?, container: String?, streams: [ProviderStream], missing: Bool,
                         faststart: Bool?) -> [MediaProblem] {
        var problems: [MediaProblem] = []
        let ext = ((path ?? "") as NSString).pathExtension.lowercased()
        let containerOK = container.map { c in ["mp4", "m4v", "mov"].contains { c.lowercased().contains($0) } } ?? true
        if !extensions.contains(ext) || !containerOK { problems.append(.container) }
        if let video = defaultStream("Video", in: streams), let codec = video.codec?.lowercased(),
           videoCodecs.contains(codec) {
            if codec == "hevc" && video.codecTag?.lowercased() == "hev1" { problems.append(.videoTag) }
        } else {
            problems.append(.video)
        }
        if let audio = defaultStream("Audio", in: streams),
           !audioCodecs.contains(audio.codec?.lowercased() ?? "") {
            problems.append(.audio)
        }
        if missing { problems.append(.missing) }
        if faststart == false { problems.append(.faststart) }
        return problems
    }

    /// A copyable ffmpeg command that fixes the item, or nil when there's nothing to run
    /// (a missing file needs restoring or removing instead).
    static func fixCommand(path: String, problems: [MediaProblem], streams: [ProviderStream]) -> String? {
        let set = Set(problems)
        if set.contains(.missing) || set.isEmpty { return nil }
        let input = shellQuoted(path)
        let base = (path as NSString).deletingPathExtension
        let outputPath = (path as NSString).pathExtension.lowercased() == "mp4" ? base + ".fixed.mp4" : base + ".mp4"
        let output = shellQuoted(outputPath)
        let audioArgs = set.contains(.audio) ? "-c:a eac3 -b:a 640k" : "-c:a copy"
        let isHEVC = defaultStream("Video", in: streams)?.codec?.lowercased() == "hevc"
        let videoArgs: String
        if set.contains(.video) {
            videoArgs = "-c:v libx264 -crf 18 -preset slow -pix_fmt yuv420p"
        } else {
            videoArgs = isHEVC ? "-c:v copy -tag:v hvc1" : "-c:v copy"
        }
        if set == [.faststart] {
            return "ffmpeg -i \(input) -map 0 -c copy -movflags +faststart \(output)"
        }
        return "ffmpeg -i \(input) -map 0:v:0 -map 0:a? \(videoArgs) \(audioArgs) -movflags +faststart \(output)"
    }

    static func advice(for problems: [MediaProblem]) -> String {
        let set = Set(problems)
        if set.contains(.missing) {
            return "Restore the file in Jellyfin's library folder, or remove it from the channels that use it."
        }
        if set.contains(.video) { return "Re-encode the video to H.264 (CRF 18) in an MP4." }
        if set.contains(.audio) { return "Keep the video and convert the audio to EAC3 640k." }
        if set.contains(.container) || set.contains(.videoTag) { return "Remux into an MP4 without re-encoding." }
        if set.contains(.faststart) { return "Move the moov atom to the front without re-encoding." }
        return ""
    }

    static func shellQuoted(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: #"'\''"#) + "'"
    }
}
