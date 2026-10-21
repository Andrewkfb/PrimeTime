import AVFoundation
import SwiftUI
import UIKit

/// The video, drawn by an `AVPlayerLayer` (the app draws its own controls, so no AVPlayerViewController).
struct PlayerLayerView: UIViewRepresentable {
    let player: AVPlayer

    final class LayerView: UIView {
        override class var layerClass: AnyClass { AVPlayerLayer.self }
        var playerLayer: AVPlayerLayer { layer as! AVPlayerLayer }
    }

    func makeUIView(context: Context) -> LayerView {
        let view = LayerView()
        view.backgroundColor = .black
        view.playerLayer.player = player
        view.playerLayer.videoGravity = .resizeAspect
        return view
    }

    func updateUIView(_ view: LayerView, context: Context) {}
}

/// The built-in channel-change transition: a burst of TV static.
struct StaticNoiseView: View {
    private static let frames: [UIImage] = (0..<8).compactMap { _ in noiseFrame(width: 240, height: 135) }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 24)) { context in
            let index = Int(context.date.timeIntervalSinceReferenceDate * 24) % max(1, Self.frames.count)
            if Self.frames.indices.contains(index) {
                Image(uiImage: Self.frames[index]).resizable().interpolation(.none)
            }
        }
        .overlay(Color.black.opacity(0.15))
    }

    private static func noiseFrame(width: Int, height: Int) -> UIImage? {
        var generator = SystemRandomNumberGenerator()
        var pixels = [UInt8](repeating: 0, count: width * height)
        for index in pixels.indices { pixels[index] = UInt8.random(in: 20...235, using: &generator) }
        guard let provider = CGDataProvider(data: Data(pixels) as CFData),
              let image = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: width,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGBitmapInfo(rawValue: 0), provider: provider,
                                  decode: nil, shouldInterpolate: false, intent: .defaultIntent) else { return nil }
        return UIImage(cgImage: image)
    }
}

struct ToastView: View {
    var toast: Toast

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: symbol).font(.system(size: 30, weight: .semibold)).foregroundStyle(tint)
            Text(toast.text).font(.system(size: 26, weight: .semibold)).lineLimit(1)
        }
        .foregroundStyle(Theme.ink)
        .padding(.horizontal, 32).padding(.vertical, 18)
        .glass(cornerRadius: 40)
        .frame(maxWidth: 1500)
    }

    private var symbol: String {
        switch toast.icon {
        case .check: "checkmark.circle.fill"
        case .star: "star.fill"
        case .starOutline: "star"
        case .live: "dot.radiowaves.left.and.right"
        case .restart: "arrow.counterclockwise"
        case .guide: "list.bullet.rectangle"
        case .warning: "exclamationmark.triangle.fill"
        }
    }

    private var tint: Color {
        switch toast.icon {
        case .star, .starOutline: Theme.star
        case .warning: Theme.error
        default: Theme.ok
        }
    }
}
