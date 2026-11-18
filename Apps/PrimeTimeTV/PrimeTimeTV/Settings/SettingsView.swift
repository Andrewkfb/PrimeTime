import PrimeTimeCore
import SwiftUI

/// Settings use the native focus engine. Server-wide settings are saved to the server and apply to every
/// Apple TV; only the server address and Reduce Motion stay on this device.
struct SettingsView: View {
    let model: AppModel
    @State private var jellyfin = "Checking…"
    @State private var jellyfinOK = false
    @State private var showCredits = false
    @FocusState private var focusedRow: String?

    var body: some View {
        ZStack(alignment: .top) {
            RadialGradient(colors: [Color(red: 0.1, green: 0.11, blue: 0.16), Color(red: 0.04, green: 0.043, blue: 0.06)],
                           center: UnitPoint(x: 0.2, y: 0.3), startRadius: 0, endRadius: 1300)
            HStack(spacing: 110) {
                VStack(spacing: 0) {
                    BrandMark(size: 300).shadow(color: Color(red: 1, green: 0.18, blue: 0.44).opacity(0.25), radius: 45, y: 40)
                    Text("PrimeTime").font(.system(size: 52, weight: .heavy)).padding(.top, 44)
                    Text("Version \(Self.version)").font(.system(size: 24)).foregroundStyle(Theme.ink3).padding(.top, 10)
                }
                .frame(width: 460)
                if showCredits { credits } else { rows }
            }
            .padding(.horizontal, 160).padding(.top, 200).padding(.bottom, 80)
            HStack(spacing: 6) {
                Button("Guide") { model.openGuide() }
                Button("Library") { model.openLibrary() }
                Button { focusedRow = "Server" } label: { Image(systemName: "gearshape.fill").foregroundStyle(Theme.ink) }
                    .background(Capsule().fill(.white.opacity(0.17)))
            }
            .padding(.top, 40)
        }
        .foregroundStyle(Theme.ink)
        .ignoresSafeArea()
        .onExitCommand {
            if showCredits { showCredits = false } else { model.backToLive() }
        }
        .task { await checkJellyfin() }
        .onAppear { focusedRow = "Server" }
    }

    static var version: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.3" }

    private var settings: AppleTVSettings { model.settings }

    private var rows: some View {
        ScrollView {
            VStack(spacing: 10) {
                Text("Settings apply to all TV apps · select a row to cycle its choices")
                    .font(.system(size: 20)).foregroundStyle(Theme.ink3)
                row("Server", value: model.api?.base.host() ?? model.serverAddress, note: "Connected", ok: true) {
                    model.screen = .setup
                }
                row("Jellyfin", value: jellyfinOK ? "Connected" : "Not connected", note: jellyfin, ok: jellyfinOK) {
                    Task { await checkJellyfin() }
                }
                row("Boot into last channel", value: settings.bootToLastChannel ? "On" : "Off", server: true, note: "Choose: On · Off") {
                    var changed = settings
                    changed.bootToLastChannel.toggle()
                    model.save(changed, describing: "Boot into last channel: \(changed.bootToLastChannel ? "On" : "Off")")
                }
                row("Info banner", value: "\(settings.bannerSeconds) seconds", server: true, note: "Choose: 3 · 5 · 8 seconds") {
                    var changed = settings
                    changed.bannerSeconds = next(after: settings.bannerSeconds, in: AppleTVSettings.bannerChoices)
                    model.save(changed, describing: "Info banner: \(changed.bannerSeconds) seconds")
                }
                row("Channel change transition", value: settings.transition == .none ? "None" :
                    settings.transition == .clip ? "Video clip" : "Static", server: true,
                    note: "Choose: Static · Video clip (set in web admin) · None") {
                    var changed = settings
                    switch settings.transition {
                    case .static: changed.transition = settings.transitionClipItemID == nil ? .none : .clip
                    case .clip: changed.transition = .none
                    case .none: changed.transition = .static
                    }
                    model.save(changed, describing: "Transition: \(changed.transition == .none ? "None" : changed.transition == .clip ? "Video clip" : "Static")")
                }
                row("Auto Play", value: settings.autoPlay == .next ? "Play Next Item" : settings.autoPlay == .prompt ? "Prompt" : "Off", server: true, note: "Choose: Play Next Item · Prompt · Off") {
                    var changed = settings
                    changed.autoPlay = settings.autoPlay == .next ? .prompt : settings.autoPlay == .prompt ? .off : .next
                    model.save(changed, describing: "Auto Play: \(changed.autoPlay == .next ? "Play Next Item" : changed.autoPlay == .prompt ? "Prompt" : "Off")")
                }
                row("Hold ↑ ↓ in guide to jump", value: holdText(settings.holdToJumpSeconds), server: true, note: "Choose: 2 seconds · 3 seconds · Off") {
                    var changed = settings
                    changed.holdToJumpSeconds = next(after: settings.holdToJumpSeconds, in: [2, 3, 0])
                    model.save(changed, describing: "Hold to jump: \(holdText(changed.holdToJumpSeconds))")
                }
                row("Guide window", value: windowText(settings.guideWindowMinutes), server: true, note: "Choose: 2 hours · 2½ hours · 3 hours") {
                    var changed = settings
                    changed.guideWindowMinutes = next(after: settings.guideWindowMinutes, in: AppleTVSettings.guideWindowChoices)
                    model.save(changed, describing: "Guide window: \(windowText(changed.guideWindowMinutes))")
                }
                row("Reduce motion", value: model.reduceMotionAlways ? "On" : "Follows system",
                    note: "This Apple TV only · system setting is \(UIAccessibility.isReduceMotionEnabled ? "on" : "off")") {
                    model.reduceMotionAlways.toggle()
                    model.show(Toast(text: "Reduce motion: \(model.reduceMotionAlways ? "On" : "Follows system")", icon: .check))
                }
                row("Credits & acknowledgements", value: "Jellyfin · TMDB · Auto Collections · ErsatzTV · Tunarr",
                    note: "Open-source licenses and data credits") {
                    showCredits = true
                }
            }
            .padding(.vertical, 40).padding(.horizontal, 30)
        }
    }

    private var credits: some View {
        VStack(alignment: .leading, spacing: 26) {
            Text("Credits & acknowledgements").font(.system(size: 40, weight: .bold))
            credit("Jellyfin", "PrimeTime's library, metadata and direct play come from your Jellyfin server (GPL-2.0). PrimeTime only talks to its API.")
            credit("TMDB", "Movie and TV metadata and artwork arrive through Jellyfin. This product uses the TMDB API but is not endorsed or certified by TMDB.")
            credit("Jellyfin Auto Collections", "Smart rule syntax is borrowed from Jellyfin Auto Collections (MIT License).")
            credit("ErsatzTV and Tunarr", "Scheduling ideas come from ErsatzTV and Tunarr (zlib License), with thanks.")
            Button("Done") { showCredits = false }.padding(.top, 10)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func credit(_ title: String, _ text: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.system(size: 30, weight: .semibold))
            Text(text).font(.system(size: 24)).foregroundStyle(Theme.ink2)
        }
    }

    private func row(_ title: String, value: String, server: Bool = false, note: String? = nil, ok: Bool = false,
                     action: @escaping () -> Void) -> some View {
        Button(action: action) {
            SettingsRow(title: title, value: value, note: note ?? (server ? "Server setting · all TV apps" : nil), ok: ok)
        }
        .buttonStyle(SettingsRowStyle())
        .focused($focusedRow, equals: title)
    }

    private func next(after value: Int, in choices: [Int]) -> Int {
        guard let index = choices.firstIndex(of: value) else { return choices[0] }
        return choices[(index + 1) % choices.count]
    }

    private func holdText(_ seconds: Int) -> String { seconds == 0 ? "Off" : "After \(seconds) seconds" }

    private func windowText(_ minutes: Int) -> String {
        switch minutes {
        case 120: "2 hours"
        case 150: "2½ hours"
        default: "3 hours"
        }
    }

    private func checkJellyfin() async {
        guard let api = model.api else { return }
        do {
            let status = try await api.jellyfinStatus()
            jellyfinOK = status.ok
            jellyfin = status.ok ? "Direct play · \(status.libraries.count) libraries" : (status.message ?? "Not connected")
        } catch {
            jellyfinOK = false
            jellyfin = error.localizedDescription
        }
    }
}

private struct SettingsRow: View {
    var title: String
    var value: String
    var note: String?
    var ok: Bool
    @Environment(\.isFocused) private var focused

    var body: some View {
        HStack {
            Text(title).font(.system(size: 30, weight: .semibold))
            Spacer(minLength: 30)
            VStack(alignment: .trailing, spacing: 2) {
                Text(value).font(.system(size: 30)).lineLimit(1)
                if let note {
                    Text(note).font(.system(size: 20)).lineLimit(1)
                        .foregroundStyle(focused ? Theme.focusInk.opacity(0.5) : (ok ? Theme.ok : Theme.ink4))
                }
            }
            .foregroundStyle(focused ? Theme.focusInk.opacity(0.5) : Theme.ink3)
        }
        .padding(.horizontal, 36)
        .frame(height: 94)
        .foregroundStyle(focused ? Theme.focusInk : Theme.ink)
        .background(RoundedRectangle(cornerRadius: 24, style: .continuous).fill(focused ? Theme.focus : .white.opacity(0.06)))
        .scaleEffect(focused ? 1.04 : 1)
        .shadow(color: .black.opacity(focused ? 0.45 : 0), radius: 20, y: 16)
        .animation(.easeOut(duration: 0.2), value: focused)
    }
}

private struct SettingsRowStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.opacity(configuration.isPressed ? 0.85 : 1)
    }
}
