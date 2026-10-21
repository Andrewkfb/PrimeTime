import PrimeTimeCore
import SwiftUI
import UIKit

/// Artwork and logos from the PrimeTime server, cached in memory for the session.
@MainActor
final class ImageCache {
    static let shared = ImageCache()

    private let cache = NSCache<NSURL, UIImage>()
    private var inFlight: [URL: Task<UIImage?, Never>] = [:]

    init() {
        cache.countLimit = 400
    }

    func cached(_ url: URL) -> UIImage? { cache.object(forKey: url as NSURL) }

    func image(for url: URL) async -> UIImage? {
        if let image = cached(url) { return image }
        if let task = inFlight[url] { return await task.value }
        let task = Task<UIImage?, Never> {
            guard let (data, response) = try? await URLSession.shared.data(from: url),
                  (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
            // UIImage decodes PNG, JPEG and WebP. tvOS can't draw SVG, so SVG logos fall back to the generated one.
            return UIImage(data: data)?.preparingForDisplay()
        }
        inFlight[url] = task
        let image = await task.value
        inFlight[url] = nil
        if let image { cache.setObject(image, forKey: url as NSURL) }
        return image
    }
}

struct RemoteImage<Placeholder: View>: View {
    var url: URL?
    var contentMode: ContentMode = .fill
    @ViewBuilder var placeholder: () -> Placeholder
    @State private var image: UIImage?

    var body: some View {
        Group {
            if let image {
                Image(uiImage: image).resizable().aspectRatio(contentMode: contentMode)
            } else {
                placeholder()
            }
        }
        .task(id: url) {
            guard let url else {
                image = nil
                return
            }
            image = ImageCache.shared.cached(url)
            if image == nil { image = await ImageCache.shared.image(for: url) }
        }
    }
}

/// A channel's logo: the uploaded or linked image, or the generated one (drawn natively).
struct ChannelLogo: View {
    var channel: ChannelSummary
    var api: APIClient?
    var size: CGFloat

    var body: some View {
        Group {
            if channel.usesGeneratedLogo {
                GeneratedLogoView(logo: GeneratedLogo(number: channel.number, name: channel.name), size: size)
            } else {
                RemoteImage(url: api?.url(channel.logoURL), contentMode: .fit) {
                    GeneratedLogoView(logo: GeneratedLogo(number: channel.number, name: channel.name), size: size)
                }
            }
        }
        .frame(width: size, height: size)
    }
}

struct GeneratedLogoView: View {
    var logo: GeneratedLogo
    var size: CGFloat

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.18, style: .continuous)
            .fill(Color(hex: logo.color))
            .overlay {
                VStack(spacing: size * 0.02) {
                    Text(logo.initials).font(.system(size: size * 0.38, weight: .bold))
                    Text(String(logo.number)).font(.system(size: size * 0.22, weight: .semibold)).opacity(0.85)
                }
                .foregroundStyle(.white)
                .minimumScaleFactor(0.5)
                .lineLimit(1)
            }
            .overlay {
                RoundedRectangle(cornerRadius: size * 0.18, style: .continuous)
                    .fill(LinearGradient(colors: [.white.opacity(0.16), .clear], startPoint: .top, endPoint: .center))
            }
    }
}
