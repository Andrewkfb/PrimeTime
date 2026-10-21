import Foundation

/// Turns press began/ended into actions: repeats while an arrow is held in the guide, the guide's
/// hold-to-jump (a hint after 1 s, the jump after the server's hold time), and holding Select in the
/// guide to toggle a favorite.
@MainActor
final class InputRouter {
    private unowned let model: AppModel
    private var repeatTask: Task<Void, Never>?
    private var repeatKey: RemoteKey?
    private var selectTask: Task<Void, Never>?
    private var selectFired = false
    private var selectDeferred = false

    static let repeatDelay: Duration = .milliseconds(450)
    static let repeatInterval: Duration = .milliseconds(140)
    static let longPress: Duration = .milliseconds(700)

    init(model: AppModel) {
        self.model = model
    }

    private var inGuideGrid: Bool { model.screen == .guide && model.keypad == nil }

    func began(_ key: RemoteKey) {
        switch key {
        case .select where inGuideGrid && [.programs, .channels].contains(model.guide.cursor.zone):
            // Decide on release: a short press tunes, a long one toggles the favorite.
            selectDeferred = true
            selectFired = false
            selectTask?.cancel()
            selectTask = Task { [weak self] in
                try? await Task.sleep(for: Self.longPress)
                guard !Task.isCancelled, let self else { return }
                self.selectFired = true
                self.model.handle(.favorite)
            }
        case .up, .down, .left, .right:
            model.handle(key)
            if inGuideGrid { startRepeat(key) }
        default:
            model.handle(key)
        }
    }

    func ended(_ key: RemoteKey, cancelled: Bool) {
        if key == .select, selectDeferred {
            selectDeferred = false
            selectTask?.cancel()
            if !selectFired, !cancelled { model.handle(.select) }
        }
        if key == repeatKey { stopRepeat() }
    }

    func swipe(_ key: RemoteKey) {
        model.handle(key)
    }

    private func startRepeat(_ key: RemoteKey) {
        stopRepeat()
        repeatKey = key
        let vertical = key == .up || key == .down
        repeatTask = Task { [weak self] in
            let start = ContinuousClock.now
            var hinted = false
            try? await Task.sleep(for: Self.repeatDelay)
            while !Task.isCancelled, let self {
                let held = ContinuousClock.now - start
                let hold = self.model.settings.holdToJumpSeconds
                if vertical, hold > 0, self.inGuideGrid {
                    if held >= .seconds(hold) {
                        self.model.guideJumpToEdge(top: key == .up)
                        return
                    }
                    if !hinted, held >= .seconds(1) {
                        hinted = true
                        self.model.show(Toast(text: key == .up ? "Keep holding to jump to the top" : "Keep holding to jump to the bottom",
                                              icon: .guide))
                    }
                }
                if !(key == .up && self.model.guideAtTopRow) { self.model.handle(key) }
                try? await Task.sleep(for: Self.repeatInterval)
            }
        }
    }

    private func stopRepeat() {
        repeatTask?.cancel()
        repeatTask = nil
        repeatKey = nil
    }

    #if DEBUG
    /// Simulator automation without the system's "Open in PrimeTime?" prompt: write one debug URL per
    /// line to `Documents/debug-commands` in the app's container (`xcrun simctl get_app_container booted
    /// com.andrewkfb.PrimeTime data`). The file is read and deleted.
    func watchDebugCommands() {
        guard let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first else { return }
        let file = documents.appendingPathComponent("debug-commands")
        Task { [weak self] in
            while !Task.isCancelled, let self {
                if let text = try? String(contentsOf: file, encoding: .utf8) {
                    try? FileManager.default.removeItem(at: file)
                    for line in text.split(whereSeparator: \.isNewline) {
                        if let url = URL(string: line.trimmingCharacters(in: .whitespaces)) { _ = self.handleDebugURL(url) }
                        try? await Task.sleep(for: .milliseconds(150))
                    }
                }
                try? await Task.sleep(for: .milliseconds(200))
            }
        }
    }

    /// Drives the app from the Simulator without a remote, e.g.
    /// `xcrun simctl openurl booted primetime://press/down`, `primetime://hold/down?seconds=2.5`,
    /// `primetime://digits/101`, `primetime://server?address=localhost:8090`.
    func handleDebugURL(_ url: URL) -> Bool {
        guard url.scheme == "primetime", let command = url.host() else { return false }
        let argument = url.pathComponents.dropFirst().first ?? ""
        let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        switch command {
        case "press":
            guard let key = Self.debugKey(argument) else { return false }
            began(key)
            ended(key, cancelled: false)
        case "hold":
            guard let key = Self.debugKey(argument) else { return false }
            let seconds = query.first { $0.name == "seconds" }?.value.flatMap(Double.init) ?? 1
            began(key)
            Task {
                try? await Task.sleep(for: .seconds(seconds))
                self.ended(key, cancelled: false)
            }
        case "digits":
            for character in argument { if let digit = Int(String(character)) { model.handle(.digit(digit)) } }
        case "wait":
            break
        case "server":
            guard let address = query.first(where: { $0.name == "address" })?.value else { return false }
            _ = model.connect(address: address)
        default:
            return false
        }
        return true
    }

    private static func debugKey(_ name: String) -> RemoteKey? {
        switch name {
        case "up": .up
        case "down": .down
        case "left": .left
        case "right": .right
        case "select": .select
        case "menu": .menu
        case "playpause": .playPause
        case "favorite": .favorite
        case "last": .lastChannel
        case "guide": .guide
        case "startover": .startOver
        default: Int(name).map { .digit($0) }
        }
    }
    #endif
}
