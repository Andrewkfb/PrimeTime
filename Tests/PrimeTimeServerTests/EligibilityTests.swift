import Foundation
import Testing
@testable import PrimeTimeServer

private let h264 = ProviderStream(type: "Video", codec: "h264", codecTag: "avc1", isDefault: true)
private let aac = ProviderStream(type: "Audio", codec: "aac", isDefault: true)

@Test func naturalSortOrdersNumbersByValue() {
    let names = ["10 Tenth.mp4", "2 Second.mp4", "1 First.mp4", "episode 02.mp4", "Episode 1.mp4", "b.mp4", "A.mp4"]
    #expect(names.sorted(by: naturalLess) == ["1 First.mp4", "2 Second.mp4", "10 Tenth.mp4", "A.mp4", "b.mp4", "Episode 1.mp4", "episode 02.mp4"])
    #expect(naturalCompare("Lecture 007", "Lecture 7") != .orderedSame) // ties fall back to a stable order
    #expect(naturalLess("Part 9", "Part 10"))
}

@Test func videoGroupsUseTopLevelFoldersAndMergeSubfolders() {
    let library = ProviderLibrary(id: "v", name: "Home Videos", kind: "homevideos", locations: ["/media/Videos/"])
    #expect(videoGroupPlacement(path: "/media/Videos/Course/Sub/03 Intro.mp4", library: library)
            == VideoGroupPlacement(name: "Course", path: "/media/Videos/Course", relativePath: "Sub/03 Intro.mp4"))
    #expect(videoGroupPlacement(path: "/media/Videos/Loose.mp4", library: library)
            == VideoGroupPlacement(name: "Home Videos", path: "/media/Videos", relativePath: "Loose.mp4"))
    #expect(videoGroupPlacement(path: "/media/Other/x.mp4", library: library) == nil)
    // A prefix of a sibling folder name isn't a match.
    #expect(videoGroupPlacement(path: "/media/Videos2/x.mp4", library: library) == nil)

    let twoFolders = ProviderLibrary(id: "v", name: "Videos", kind: "homevideos", locations: ["/a/Clips", "/b/More"])
    #expect(videoGroupPlacement(path: "/b/More/x.mp4", library: twoFolders)?.name == "More")

    #expect(videoGroupOrder(["02 Second.mp4", "10 Tenth.mp4", "Sub Folder/01 Sub first.mp4", "Sub Folder/Deeper/05 Deep.mp4"])
            == ["Sub Folder/01 Sub first.mp4", "02 Second.mp4", "Sub Folder/Deeper/05 Deep.mp4", "10 Tenth.mp4"])
    #expect(videoGroupOrder(["B/1.mp4", "A/1.mp4"]) == ["A/1.mp4", "B/1.mp4"])
}

@Test func eligibilityFlagsWhatAppleTVCantDirectPlay() {
    #expect(Eligibility.problems(path: "/m/a.mp4", container: "mp4", streams: [h264, aac], missing: false, faststart: true) == [])
    #expect(Eligibility.problems(path: "/m/a.M4V", container: "mov,mp4,m4a,3gp,3g2,mj2", streams: [h264, aac], missing: false, faststart: nil) == [])
    #expect(Eligibility.problems(path: "/m/a.mkv", container: "mkv", streams: [h264, aac], missing: false, faststart: nil) == [.container])
    let dts = ProviderStream(type: "Audio", codec: "dts", isDefault: true)
    #expect(Eligibility.problems(path: "/m/a.mp4", container: "mp4", streams: [h264, dts, aac], missing: false, faststart: nil) == [.audio])
    let mpeg2 = ProviderStream(type: "Video", codec: "mpeg2video", isDefault: true)
    #expect(Eligibility.problems(path: "/m/a.mp4", container: "mp4", streams: [mpeg2, aac], missing: true, faststart: false)
            == [.video, .missing, .faststart])
    let hev1 = ProviderStream(type: "Video", codec: "hevc", codecTag: "hev1", isDefault: true)
    #expect(Eligibility.problems(path: "/m/a.mp4", container: "mp4", streams: [hev1, aac], missing: false, faststart: true) == [.videoTag])
    // A silent video still plays.
    #expect(Eligibility.problems(path: "/m/a.mp4", container: "mp4", streams: [h264], missing: false, faststart: true) == [])
    #expect(!MediaProblem.faststart.blocksPlayback)
}

@Test func fixCommandsMatchTheProblem() {
    let path = "/media/Movies/Bob's Movie.mkv"
    #expect(Eligibility.fixCommand(path: path, problems: [.container], streams: [h264, aac])
            == #"ffmpeg -i '/media/Movies/Bob'\''s Movie.mkv' -map 0:v:0 -map 0:a? -c:v copy -c:a copy -movflags +faststart '/media/Movies/Bob'\''s Movie.mp4'"#)
    #expect(Eligibility.fixCommand(path: "/m/a.mp4", problems: [.faststart], streams: [h264, aac])
            == "ffmpeg -i '/m/a.mp4' -map 0 -c copy -movflags +faststart '/m/a.fixed.mp4'")
    #expect(Eligibility.fixCommand(path: "/m/a.mp4", problems: [.audio], streams: [h264])?.contains("-c:v copy -c:a eac3 -b:a 640k") == true)
    #expect(Eligibility.fixCommand(path: "/m/a.avi", problems: [.container, .video], streams: [])?.contains("-c:v libx264 -crf 18") == true)
    let hev1 = ProviderStream(type: "Video", codec: "hevc", codecTag: "hev1", isDefault: true)
    #expect(Eligibility.fixCommand(path: "/m/a.mp4", problems: [.videoTag], streams: [hev1, aac])?.contains("-c:v copy -tag:v hvc1") == true)
    #expect(Eligibility.fixCommand(path: "/m/a.mp4", problems: [.missing], streams: []) == nil)
    #expect(Eligibility.advice(for: [.missing]).hasPrefix("Restore"))
}
