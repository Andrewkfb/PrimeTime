import PrimeTimeCore
import SwiftUI

/// Everything drawn over live video: the slates, the corner logo, the pause badge, the Return to Live
/// pill, the clock and the info banner.
struct LiveOverlay: View {
    let model: AppModel
    var live: LivePlayer { model.live }

    var body: some View {
        ZStack {
            slate
            if let channel = live.channel, live.status == .playing {
                ChannelLogo(channel: channel, api: model.api, size: 80)
                    .opacity(model.bannerVisible ? 0 : 0.38)
                    .saturation(0.7)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomTrailing)
                    .padding(.trailing, 96).padding(.bottom, 84)
                    .animation(.easeOut(duration: 0.4), value: model.bannerVisible)
            }
            if live.isPaused {
                Image(systemName: "pause.fill")
                    .font(.system(size: 60))
                    .frame(width: 150, height: 150)
                    .glass(cornerRadius: 75)
                    .offset(y: -65)
            }
            if live.status == .playing, live.isBehindLive {
                ReturnToLivePill(behind: live.behind)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    .padding(.leading, 80).padding(.top, 58)
                    .transition(.opacity)
            }
            if model.bannerVisible, model.numberEntry == nil {
                Text(Format.time(live.clock))
                    .font(.system(size: 38, weight: .semibold)).monospacedDigit()
                    .shadow(color: .black.opacity(0.6), radius: 10, y: 2)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
                    .padding(.trailing, 86).padding(.top, 62)
            }
            if model.bannerVisible, let channel = live.channel {
                InfoBanner(model: model, channel: channel)
                    .frame(maxHeight: .infinity, alignment: .bottom)
                    .padding(.horizontal, 80).padding(.bottom, 56)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .foregroundStyle(Theme.ink)
        .animation(model.reduceMotion ? nil : .easeOut(duration: 0.35), value: model.bannerVisible)
    }

    @ViewBuilder private var slate: some View {
        switch live.status {
        case .offAir(let next):
            SlateView(title: "Off the air", message: next.map { "Back at \(Format.time($0.start)) with \($0.title)" }
                ?? "Nothing is scheduled on \(live.channel?.name ?? "this channel").")
        case .unavailable(let airing):
            SlateView(title: "Can't play “\(airing.title)”",
                      message: airing.airingKind == "live" ? "Trying the live stream again shortly."
                        : "PrimeTime has been told. The channel returns at \(Format.time(airing.end)).")
        case .failed(let message):
            SlateView(title: "Can't reach PrimeTime", message: message)
        case .playbackUnavailable:
            SlateView(title: "Playback unavailable", message: "Check Jellyfin, its non-admin playback credential and the network in web Settings. Trying again shortly.")
        case .tuning where !model.transitionVisible:
            ProgressView().scaleEffect(1.5)
        default:
            EmptyView()
        }
    }
}

struct SlateView: View {
    var title: String
    var message: String

    var body: some View {
        ZStack {
            LinearGradient(colors: [Color(red: 0.08, green: 0.09, blue: 0.13), Theme.page], startPoint: .top, endPoint: .bottom)
            VStack(spacing: 22) {
                Image(systemName: "tv").font(.system(size: 90, weight: .light)).foregroundStyle(Theme.ink3)
                Text(title).font(.system(size: 52, weight: .bold))
                Text(message).font(.system(size: 28)).foregroundStyle(Theme.ink2).multilineTextAlignment(.center)
            }
            .frame(maxWidth: 1200)
        }
    }
}

struct ReturnToLivePill: View {
    var behind: TimeInterval

    var body: some View {
        HStack(spacing: 14) {
            Circle().fill(Theme.live).frame(width: 14, height: 14).shadow(color: Theme.live, radius: 6)
            Text("Return to Live").font(.system(size: 26, weight: .bold))
            Text("−" + Format.clock(behind)).font(.system(size: 26, weight: .semibold)).monospacedDigit().foregroundStyle(Theme.ink3)
        }
        .padding(.leading, 24).padding(.trailing, 30)
        .frame(height: 72)
        .glass(cornerRadius: 36)
    }
}

struct InfoBanner: View {
    let model: AppModel
    let channel: ChannelSummary
    var live: LivePlayer { model.live }

    var body: some View {
        HStack(spacing: 38) {
            ChannelLogo(channel: channel, api: model.api, size: 168)
                .shadow(color: .black.opacity(0.35), radius: 12, y: 10)
            main
            side
        }
        .padding(.leading, 36).padding(.trailing, 40).padding(.vertical, 34)
        .frame(height: 306)
        .glass(cornerRadius: 46)
    }

    private var main: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 14) {
                Text(String(channel.number)).fontWeight(.heavy).foregroundStyle(Theme.ink).monospacedDigit()
                Text(channel.name)
                if channel.favorite { Image(systemName: "star.fill").foregroundStyle(Theme.star) }
                if live.isPaused { RatingChip(text: "Paused") }
            }
            .font(.system(size: 28, weight: .semibold))
            .foregroundStyle(Theme.ink2)
            .lineLimit(1)
            if let airing = live.current {
                Text(airing.title)
                    .font(.system(size: 62, weight: .heavy)).lineLimit(1)
                    .padding(.top, 4)
                subLine(airing).padding(.top, 6)
                progress(airing).padding(.top, 20)
            } else {
                Text(statusTitle).font(.system(size: 62, weight: .heavy)).lineLimit(1).padding(.top, 4)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var statusTitle: String {
        switch live.status {
        case .offAir: "Off the air"
        case .playbackUnavailable: "Playback unavailable"
        case .failed: "Can't reach PrimeTime"
        default: "Tuning…"
        }
    }

    private func subLine(_ airing: Airing) -> some View {
        HStack(spacing: 12) {
            if airing.kind == "episode", let subtitle = airing.subtitle {
                let parts = subtitle.components(separatedBy: " · ")
                if parts.count > 1 {
                    Text(parts[0]).fontWeight(.bold).foregroundStyle(Theme.ink).monospacedDigit()
                    Text("·").opacity(0.45)
                    Text("“\(parts.dropFirst().joined(separator: " · "))”")
                } else {
                    Text(subtitle)
                }
            } else {
                Text(airing.detailLine)
            }
            if let rating = airing.officialRating { RatingChip(text: rating) }
            if live.isWatchingFromStart(airing) {
                Label("Watching from start", systemImage: "checkmark")
                    .font(.system(size: 20, weight: .bold))
                    .foregroundStyle(Theme.ok)
                    .padding(.horizontal, 10).padding(.vertical, 3)
                    .background(Theme.ok.opacity(0.14), in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .font(.system(size: 28))
        .foregroundStyle(Theme.ink2)
        .lineLimit(1)
    }

    private func progress(_ airing: Airing) -> some View {
        if airing.airingKind == "live" {
            return AnyView(HStack(spacing: 12) {
                Circle().fill(Theme.live).frame(width: 16, height: 16)
                Text("LIVE").fontWeight(.heavy)
                Text("Live now").foregroundStyle(Theme.ink2)
            }.font(.system(size: 26)).frame(maxWidth: .infinity, alignment: .leading))
        }
        let duration = max(1, airing.end.timeIntervalSince(airing.start))
        let shown = live.position ?? live.clock
        let played = min(1, max(0, shown.timeIntervalSince(airing.start) / duration))
        let liveEdge = min(1, max(0, live.clock.timeIntervalSince(airing.start) / duration))
        return AnyView(HStack(spacing: 18) {
            Text(Format.time(airing.start))
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    Capsule().fill(.white.opacity(0.2))
                    Capsule().fill(.white).frame(width: proxy.size.width * played).shadow(color: .white.opacity(0.35), radius: 6)
                    if live.isBehindLive {
                        RoundedRectangle(cornerRadius: 2).fill(Theme.live)
                            .frame(width: 4, height: 20)
                            .offset(x: proxy.size.width * liveEdge - 2)
                            .shadow(color: Theme.live, radius: 5)
                    }
                }
                .frame(height: 8)
                .frame(maxHeight: .infinity)
            }
            .frame(height: 20)
            Text(Format.time(airing.end))
            Text("\(Format.span(airing.end.timeIntervalSince(shown))) left")
                .foregroundStyle(Theme.ink3)
                .frame(minWidth: 150, alignment: .trailing)
        }
        .font(.system(size: 24)).monospacedDigit()
        .foregroundStyle(Theme.ink2)
        .lineLimit(1))
    }

    private var side: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let next = live.next {
                Text("UP NEXT · \(Format.time(next.start))")
                    .font(.system(size: 19, weight: .bold)).tracking(2.6).foregroundStyle(Theme.ink3)
                Text(next.title).font(.system(size: 31, weight: .bold)).lineLimit(1).padding(.top, 8)
                Text(next.detailLine).font(.system(size: 23)).foregroundStyle(Theme.ink2).lineLimit(1).padding(.top, 4)
            }
            Spacer(minLength: 0)
            let actions = model.bannerActions
            let columns = AppModel.bannerColumns
            ForEach(Array(stride(from: 0, to: actions.count, by: columns)), id: \.self) { start in
                HStack(spacing: 12) {
                    ForEach(start..<min(start + columns, actions.count), id: \.self) { index in
                        BannerButton(action: actions[index], channel: channel, lastChannel: model.previousChannelNumber,
                                     sleepTimerActive: model.sleepTimerActive, focused: model.bannerFocus == index)
                    }
                }
                .padding(.top, start == 0 ? 0 : 8)
            }
        }
        .padding(.leading, 36)
        .frame(width: 670, alignment: .leading)
        .frame(maxHeight: .infinity)
        .overlay(alignment: .leading) { Rectangle().fill(.white.opacity(0.1)).frame(width: 1.5) }
    }
}

struct BannerButton: View {
    var action: BannerAction
    var channel: ChannelSummary
    var lastChannel: Int?
    var sleepTimerActive: Bool
    var focused: Bool

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 26, weight: .semibold))
                .foregroundStyle(action == .favorite && channel.favorite ? (focused ? Theme.starOnLight : Theme.star) : (focused ? Theme.focusInk : Theme.ink))
            if let label { Text(label).font(.system(size: 23, weight: .bold)).lineLimit(1).fixedSize() }
        }
        .padding(.horizontal, label == nil ? 0 : 20)
        .fixedSize()
        .frame(minWidth: 60, minHeight: 60)
        .focusLook(focused, cornerRadius: 30, scale: 1.1)
    }

    private var symbol: String {
        switch action {
        case .startOver: "arrow.counterclockwise"
        case .returnToLive: "dot.radiowaves.left.and.right"
        case .favorite: channel.favorite ? "star.fill" : "star"
        case .guide: "list.bullet.rectangle"
        case .library: "books.vertical"
        case .settings: "gearshape"
        case .keypad: "circle.grid.3x3"
        case .lastChannel: "arrow.uturn.backward"
        case .tracks: "captions.bubble"
        case .sleepTimer: sleepTimerActive ? "moon.fill" : "moon"
        }
    }

    private var label: String? {
        switch action {
        case .startOver: "Start Over"
        case .returnToLive: "Return to Live"
        case .keypad: "123"
        case .library: "Library"
        case .settings: "Settings"
        case .sleepTimer: "Sleep Timer"
        case .lastChannel: lastChannel.map(String.init)
        default: nil
        }
    }
}
