// macOS-only: generate an eight-second H.264/AAC MP4 for Scripts/android-fixture.py.
import AVFoundation
import CoreVideo
import Foundation

let output = URL(fileURLWithPath: CommandLine.arguments[1])
let videoURL = output.appendingPathExtension("video.mp4")
let audioURL = output.appendingPathExtension("wav")
for url in [output, videoURL, audioURL] { try? FileManager.default.removeItem(at: url) }
defer { try? FileManager.default.removeItem(at: videoURL); try? FileManager.default.removeItem(at: audioURL) }
let writer = try AVAssetWriter(outputURL: videoURL, fileType: .mp4)
let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 640, AVVideoHeightKey: 360,
])
let pixels = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
    kCVPixelBufferWidthKey as String: 640, kCVPixelBufferHeightKey as String: 360,
])
writer.add(input)
guard writer.startWriting() else { throw writer.error! }
writer.startSession(atSourceTime: .zero)
for frame in 0..<192 {
    while !input.isReadyForMoreMediaData {
        if writer.status == .failed { throw writer.error! }
        Thread.sleep(forTimeInterval: 0.005)
    }
    var pixel: CVPixelBuffer?
    guard let pool = pixels.pixelBufferPool else { fatalError("Video encoder unavailable") }
    CVPixelBufferPoolCreatePixelBuffer(nil, pool, &pixel)
    CVPixelBufferLockBaseAddress(pixel!, [])
    let stride = CVPixelBufferGetBytesPerRow(pixel!)
    let base = CVPixelBufferGetBaseAddress(pixel!)!.assumingMemoryBound(to: UInt8.self)
    for y in 0..<360 { for x in 0..<640 {
        let i = y * stride + x * 4
        base[i] = 255; base[i+1] = UInt8((frame * 3 + x / 4) % 255)
        base[i+2] = UInt8((y + frame) % 255); base[i+3] = 170
    } }
    CVPixelBufferUnlockBaseAddress(pixel!, [])
    guard pixels.append(pixel!, withPresentationTime: CMTime(value: Int64(frame), timescale: 24)) else { throw writer.error! }
}
input.markAsFinished()
await withCheckedContinuation { continuation in writer.finishWriting { continuation.resume() } }
guard writer.status == .completed else { throw writer.error! }

// A PCM WAV is easy to synthesize; AVFoundation's exporter handles AAC conversion/muxing.
func little<T: FixedWidthInteger>(_ value: T) -> Data {
    var value = value.littleEndian
    return withUnsafeBytes(of: &value) { Data($0) }
}
let count = 48_000 * 8
var wav = Data("RIFF".utf8) + little(UInt32(36 + count * 2)) + Data("WAVEfmt ".utf8)
wav += little(UInt32(16)) + little(UInt16(1)) + little(UInt16(1))
wav += little(UInt32(48_000)) + little(UInt32(96_000)) + little(UInt16(2)) + little(UInt16(16))
wav += Data("data".utf8) + little(UInt32(count * 2))
for index in 0..<count { wav += little(Int16(sin(2 * Double.pi * 440 * Double(index) / 48_000) * 1_600)) }
try wav.write(to: audioURL)
let composition = AVMutableComposition()
let videoAsset = AVURLAsset(url: videoURL)
let audioAsset = AVURLAsset(url: audioURL)
let videoTrack = try await videoAsset.loadTracks(withMediaType: .video)[0]
let audioTrack = try await audioAsset.loadTracks(withMediaType: .audio)[0]
let range = CMTimeRange(start: .zero, duration: CMTime(seconds: 8, preferredTimescale: 48_000))
try composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)!.insertTimeRange(range, of: videoTrack, at: .zero)
try composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)!.insertTimeRange(range, of: audioTrack, at: .zero)
let exporter = AVAssetExportSession(asset: composition, presetName: AVAssetExportPresetMediumQuality)!
exporter.shouldOptimizeForNetworkUse = true
try await exporter.export(to: output, as: .mp4)
print("Generated 8-second H.264/AAC fixture at \(output.path)")
