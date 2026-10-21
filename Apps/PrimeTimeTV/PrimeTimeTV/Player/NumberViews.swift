import PrimeTimeCore
import SwiftUI

/// Digits typed on a keyboard or IR remote, top right.
struct NumberEntryView: View {
    var entry: ChannelNumberEntry
    var error: String?
    var channels: [ChannelSummary]

    var body: some View {
        VStack(alignment: .trailing, spacing: 10) {
            DigitsText(digits: entry.digits, size: 124)
            let (text, isError) = matchText(entry, error: error, channels: channels, emptyText: "")
            Text(text).font(.system(size: 27, weight: .semibold)).foregroundStyle(isError ? Theme.error : Theme.ink2).lineLimit(1)
        }
        .padding(.horizontal, 38).padding(.top, 20).padding(.bottom, 26)
        .frame(minWidth: 330, alignment: .trailing)
        .glass(cornerRadius: 38)
    }
}

/// The on-screen keypad: 1–9, delete, 0 and OK, with the channel name as you type.
struct KeypadView: View {
    var state: KeypadState
    var channels: [ChannelSummary]
    var inGuide: Bool

    var body: some View {
        VStack(spacing: 0) {
            Text("CHANNEL").font(.system(size: 20, weight: .bold)).tracking(2.4).foregroundStyle(Theme.ink3)
            DigitsText(digits: state.entry.digits, size: 88).padding(.top, 4)
            let (text, isError) = matchText(state.entry, error: state.error, channels: channels,
                                            emptyText: inGuide ? "Jump to a channel" : "Type a channel number")
            Text(text).font(.system(size: 24, weight: .semibold)).foregroundStyle(isError ? Theme.error : Theme.ink2)
                .lineLimit(1).frame(minHeight: 30).padding(.top, 6).padding(.bottom, 18)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: 3), spacing: 12) {
                ForEach(Array(KeypadState.keys.enumerated()), id: \.offset) { index, key in
                    let focused = state.focus == index
                    Group {
                        switch key {
                        case "del": Image(systemName: "delete.left").font(.system(size: 30, weight: .semibold))
                        case "ok": Text("OK").font(.system(size: 26, weight: .bold))
                        default: Text(key).font(.system(size: 40, weight: .semibold))
                        }
                    }
                    .frame(maxWidth: .infinity, minHeight: 82)
                    .foregroundStyle(focused ? Theme.focusInk : (key.count > 1 ? Theme.ink2 : Theme.ink))
                    .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(focused ? Theme.focus : .white.opacity(0.09)))
                    .scaleEffect(focused ? 1.08 : 1)
                    .shadow(color: .black.opacity(focused ? 0.4 : 0), radius: 15, y: 12)
                    .animation(.easeOut(duration: 0.15), value: focused)
                }
            }
        }
        .padding(.horizontal, 28).padding(.top, 26).padding(.bottom, 28)
        .frame(width: 430)
        .glass(cornerRadius: 38)
    }
}

private struct DigitsText: View {
    var digits: String
    var size: CGFloat

    var body: some View {
        (Text(digits) + Text(String(repeating: "_", count: max(0, ChannelNumberEntry.maxDigits - digits.count)))
            .foregroundStyle(.white.opacity(0.22)))
            .font(.system(size: size, weight: .heavy)).monospacedDigit()
    }
}

private func matchText(_ entry: ChannelNumberEntry, error: String?, channels: [ChannelSummary], emptyText: String) -> (String, Bool) {
    if let error { return (error, true) }
    switch entry.match(in: channels) {
    case .empty: return (emptyText, false)
    case .channel(let channel): return (channel.name, false)
    case .partial: return ("Keep typing…", false)
    case .none: return ("No such channel", true)
    }
}
