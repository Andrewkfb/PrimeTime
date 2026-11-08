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
            if let toast = model.toast {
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
        .animation(model.reduceMotion ? nil : .easeOut(duration: 0.3), value: model.screen)
        .animation(.easeOut(duration: 0.12), value: model.transitionVisible)
        .animation(.easeOut(duration: 0.3), value: model.toast)
    }
}
