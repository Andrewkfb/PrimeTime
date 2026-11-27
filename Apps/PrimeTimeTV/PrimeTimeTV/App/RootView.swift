import SwiftUI

/// Live video is always underneath; the guide sits over it with the channel still playing.
struct RootView: View {
    let model: AppModel

    var body: some View {
        ZStack {
            Color.black
            PlayerLayerView(player: model.live.player)
            if model.screen == .onDemand { PlayerLayerView(player: model.onDemand.player) }
            if model.transitionVisible {
                if model.transitionClipReady { PlayerLayerView(player: model.transitionPlayer).transition(.opacity) }
                else { StaticNoiseView().transition(.opacity) }
            }
            if model.screen == .player || model.screen == .guide { LiveOverlay(model: model).opacity(model.screen == .player ? 1 : 0) }
            if model.screen == .guide { GuideView(model: model).transition(.opacity) }
            if model.screen == .library { LibraryView(model: model).transition(.opacity) }
            if model.screen == .onDemand { OnDemandPlaybackView(model: model).transition(.opacity) }
            if model.screen == .settings { SettingsView(model: model).transition(.opacity) }
            if model.screen == .setup { ServerSetupView(model: model) }
            if model.screen == .connecting { ConnectingView(model: model) }
            if model.screen == .sleeping {
                VStack(spacing: 24) {
                    Text("Sleep timer ended").font(.title2).foregroundStyle(Theme.ink2)
                    Button("Open Guide") { model.openGuide() }
                }
                .onExitCommand { model.openGuide() }
            }
            if let entry = model.numberEntry {
                NumberEntryView(entry: entry, error: model.numberError, channels: model.channels)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
                    .padding(.trailing, 80).padding(.top, 52)
            }
            if let keypad = model.keypad {
                KeypadView(state: keypad, channels: model.channels, inGuide: model.screen == .guide)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomTrailing)
                    .padding(.trailing, 80).padding(.bottom, 72)
                    .transition(.opacity)
            }
            if model.screen != .sleeping, let toast = model.toast {
                ToastView(toast: toast)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .padding(.top, 150)
                    .transition(.opacity)
                    .zIndex(10)
            }
        }
        .frame(width: 1920, height: 1080)
        .ignoresSafeArea()
        .preferredColorScheme(.dark)
        .sheet(isPresented: Binding(get: { model.tracksPickerVisible }, set: { model.tracksPickerVisible = $0 })) {
            PlaybackTracksView(tracks: model.screen == .onDemand ? model.onDemand.tracks : model.live.tracks) {
                model.tracksPickerVisible = false
            }
        }
        .sheet(isPresented: Binding(get: { model.sleepTimerPickerVisible }, set: { model.sleepTimerPickerVisible = $0 })) {
            VStack(spacing: 28) {
                Text("Sleep Timer").font(.title)
                if let end = model.sleepTimerEndsAt {
                    Text("Playback stops at \(Format.time(end))").foregroundStyle(Theme.ink2)
                } else if model.sleepAtProgramEnd {
                    Text("Playback stops when the current program ends").foregroundStyle(Theme.ink2)
                }
                HStack(spacing: 20) {
                    ForEach([15, 30, 60, 90], id: \.self) { minutes in
                        Button("\(minutes) min") { model.setSleepTimer(.seconds(minutes * 60)) }
                    }
                }
                Button("End of Current Program") { model.setSleepTimerAtProgramEnd() }
                    .disabled(!model.canSleepAtProgramEnd)
                if !model.canSleepAtProgramEnd && !model.sleepAtProgramEnd {
                    Text("Available during a scheduled program or on-demand title").foregroundStyle(Theme.ink2)
                }
                HStack(spacing: 20) {
                    if model.sleepTimerActive { Button("Turn Off") { model.setSleepTimer(nil) } }
                    Button("Done") { model.sleepTimerPickerVisible = false }
                }
            }
            .padding(60)
            .onExitCommand { model.sleepTimerPickerVisible = false }
        }
        .animation(model.reduceMotion ? nil : .easeOut(duration: 0.3), value: model.screen)
        .animation(.easeOut(duration: 0.12), value: model.transitionVisible)
        .animation(.easeOut(duration: 0.3), value: model.toast)
    }
}
