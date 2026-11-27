import SwiftUI

struct OnDemandPlaybackView: View {
    let model: AppModel
    @State private var controlsVisible = true

    var body: some View {
        ZStack(alignment: .bottom) {
            Color.clear
            if controlsVisible || model.onDemand.playing == nil {
                LinearGradient(colors: [.clear, .black.opacity(0.85)], startPoint: .center, endPoint: .bottom)
                VStack(alignment: .leading, spacing: 25) {
                    if let error = model.onDemand.error {
                        Text(error).font(.system(size: 24)).foregroundStyle(.yellow)
                    }
                    if let playing = model.onDemand.playing {
                        Text(playing.item.title).font(.system(size: 46, weight: .bold))
                        if let subtitle = playing.item.subtitle { Text(subtitle).font(.system(size: 28)).foregroundStyle(Theme.ink2) }
                        if let duration = playing.item.runtimeTicks, duration > 0 {
                            ProgressView(value: min(1, max(0, model.onDemand.positionSeconds * 10_000_000 / Double(duration))))
                        }
                        HStack(spacing: 22) {
                            Button(model.onDemand.paused ? "Play" : "Pause") { model.onDemand.togglePause() }
                            Button("Restart") { model.onDemand.restart() }
                            Button("Audio / Subtitles") { model.tracksPickerVisible = true }
                            Button(model.sleepTimerActive ? "Sleep Timer · On" : "Sleep Timer") { model.sleepTimerPickerVisible = true }
                            Button("Back to Library") { model.backToLibrary() }
                        }
                        if let next = model.onDemand.upNext {
                            Text("Up Next: \(next.title)").foregroundStyle(Theme.ink2)
                        }
                    } else if model.onDemand.showNextPrompt, let next = model.onDemand.upNext {
                        Text("Play Next?").font(.system(size: 48, weight: .bold))
                        Text(next.title).font(.system(size: 30))
                        HStack(spacing: 22) {
                            Button("Play Next") { Task { await model.onDemand.playNext() } }
                            Button("Back to Library") { model.backToLibrary() }
                        }
                    } else {
                        Text("Finished").font(.system(size: 48, weight: .bold))
                        Button("Back to Library") { model.backToLibrary() }
                    }
                    Text("Left / right: skip 10 / 30 seconds · Play/Pause: pause · Menu: library")
                        .font(.system(size: 22)).foregroundStyle(Theme.ink3)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 100).padding(.bottom, 80)
                .foregroundStyle(Theme.ink)
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { controlsVisible.toggle() }
        .onExitCommand { model.backToLibrary() }
        .onPlayPauseCommand { model.onDemand.togglePause(); controlsVisible = true }
        .onMoveCommand { direction in
            if direction == .left { model.onDemand.skip(-10) }
            if direction == .right { model.onDemand.skip(30) }
            controlsVisible = true
        }
    }
}
