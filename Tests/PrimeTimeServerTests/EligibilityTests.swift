import Foundation
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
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

@Test func tunerAcceptsMatroskaDTSAndHEVCWithEitherMP4Tag() {
    let dts = ProviderStream(type: "Audio", codec: "dts", isDefault: true)
    let hev1 = ProviderStream(type: "Video", codec: "hevc", codecTag: "hev1", isDefault: true)
    #expect(Eligibility.problems(path: "/media/a.mkv", container: "mkv", streams: [h264, dts], missing: false,
                                 faststart: nil, tunerMedia: true, runtimeTicks: 600_000_000).isEmpty)
    #expect(Eligibility.problems(path: "/media/a.mp4", container: "mp4", streams: [hev1, aac], missing: false,
                                 faststart: false, tunerMedia: true, runtimeTicks: 600_000_000) == [.faststart])
    #expect(Eligibility.problems(path: "/media/a.mkv", container: "mkv", streams: [dts], missing: true,
                                 faststart: nil, tunerMedia: true) == [.video, .missing, .runtime])
}

@Test func tunerResyncMakesSupportedFilesSchedulableAndPreservesCurrentAiring() async throws {
    let db = try testDatabase()
    let provider = FakeProvider()
    let currentTime = Date(timeIntervalSince1970: 1_800_000_015)
    var mp4 = video("mp4", "/media/Movies/Original.mp4")
    mp4.kind = .movie
    let dts = ProviderStream(type: "Audio", codec: "dts", isDefault: true)
    var mkv = video("mkv", "/media/Movies/Matroska.mkv", streams: [h264, dts])
    mkv.kind = .movie
    mkv.container = "mkv"
    var unknown = video("unknown", "/media/Movies/Unknown.mp4")
    unknown.kind = .movie
    unknown.runtimeTicks = nil
    provider.set(libraries: [moviesLibrary], items: [moviesLibrary.id: [mp4, mkv, unknown]], files: ["mp4": fastFile])
    let legacy = LibrarySync(db: db, provider: provider)
    await legacy.runFull(trigger: "test")
    #expect(try LibraryQueries(db: db).counts().playable == 1)

    let entries = try ["mp4", "mkv", "unknown"].map { providerID -> ChannelEntry in
        let id = try #require(db.query("SELECT id FROM items WHERE provider_id = ?", providerID).first?.int("id"))
        return ChannelEntry(kind: .movie, refID: id)
    }
    let playout = PlayoutService(db: db, now: { currentTime })
    let channel = try ChannelStore(db: db).create(ChannelDraft(name: "Fixture", entries: entries), now: "fixture")
    try await playout.rebuild(channelID: channel)
    let timestamp = Int(currentTime.timeIntervalSince1970)
    let existing = try #require(db.query("SELECT id, item_id, end FROM airings WHERE channel_id = ? AND start <= ? AND end > ?",
                                        channel, timestamp, timestamp).first?.int("id"))

    let upgraded = AppServices(provider: provider, db: db, playout: playout, usesPrivateTuner: true)
    #expect(await upgraded.sync.requiresMediaFormatRefresh())
    await upgraded.sync.runFull(trigger: "test")
    #expect(await !upgraded.sync.requiresMediaFormatRefresh())
    #expect(try LibraryQueries(db: db).counts().playable == 2)
    #expect(try db.query("SELECT problems FROM items WHERE provider_id = 'unknown'").first?.string("problems") == "runtime")
    #expect(try db.query("SELECT id FROM airings WHERE channel_id = ? AND start <= ? AND end > ?",
                         channel, timestamp, timestamp).first?.int("id") == existing)
    #expect(try db.query("SELECT id FROM airings WHERE channel_id = ? AND item_id = ? AND start > ? LIMIT 1",
                         channel, entries[1].refID, timestamp).first != nil)

    try await Application(router: makeRouter(services: upgraded)).test(.router) { client in
        try await client.execute(uri: "/api/library/search?kind=movie", method: .get) { response in
            let result = try JSONDecoder().decode(PickerPage.self, from: Data(buffer: response.body))
            #expect(Set(result.results.map(\.title)) == ["Original.mp4", "Matroska.mkv"])
        }
        try await client.execute(uri: "/api/library/filler-clips", method: .get) { response in
            let result = try JSONDecoder().decode(FillerClipList.self, from: Data(buffer: response.body))
            #expect(Set(result.clips.map(\.title)) == ["Original.mp4", "Matroska.mkv"])
        }
    }
}
