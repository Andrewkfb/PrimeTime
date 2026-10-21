import SwiftUI
import UIKit

/// A remote, keyboard or IR button, after mapping.
enum RemoteKey: Hashable, Sendable {
    case up, down, left, right, select, menu, playPause
    case digit(Int)
    // Keyboard shortcuts (the Siri Remote reaches these through the banner and guide).
    case favorite, lastChannel, guide, startOver

    var isArrow: Bool { [.up, .down, .left, .right].contains(self) }

    @MainActor init?(_ press: UIPress) {
        if let key = press.key {
            switch key.keyCode {
            case .keyboardUpArrow: self = .up; return
            case .keyboardDownArrow: self = .down; return
            case .keyboardLeftArrow: self = .left; return
            case .keyboardRightArrow: self = .right; return
            case .keyboardReturnOrEnter, .keyboardSpacebar: self = .select; return
            case .keyboardEscape, .keyboardDeleteOrBackspace: self = .menu; return
            default: break
            }
            let characters = key.charactersIgnoringModifiers.lowercased()
            if let digit = Int(characters), (0...9).contains(digit) { self = .digit(digit); return }
            switch characters {
            case "f": self = .favorite; return
            case "l": self = .lastChannel; return
            case "g": self = .guide; return
            case "s": self = .startOver; return
            case "p", "k": self = .playPause; return
            default: break
            }
        }
        switch press.type {
        case .upArrow: self = .up
        case .downArrow: self = .down
        case .leftArrow: self = .left
        case .rightArrow: self = .right
        case .select: self = .select
        case .menu: self = .menu
        case .playPause: self = .playPause
        default: return nil
        }
    }
}

/// The root controller. While the player, guide or keypad is up, it takes every press itself
/// (press began and ended, for holds and long presses) and every swipe; the server and settings
/// screens use the native focus engine instead.
final class RemoteHostingController: UIHostingController<RootView> {
    private let model: AppModel
    private var held: [ObjectIdentifier: RemoteKey] = [:]

    init(model: AppModel) {
        self.model = model
        super.init(rootView: RootView(model: model))
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        for direction: UISwipeGestureRecognizer.Direction in [.up, .down, .left, .right] {
            let swipe = UISwipeGestureRecognizer(target: self, action: #selector(swiped(_:)))
            swipe.direction = direction
            view.addGestureRecognizer(swipe)
        }
    }

    @objc private func swiped(_ recognizer: UISwipeGestureRecognizer) {
        guard model.capturesRemote else { return }
        let key: RemoteKey = switch recognizer.direction {
        case .up: .up
        case .down: .down
        case .left: .left
        default: .right
        }
        model.input.swipe(key)
    }

    override func pressesBegan(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        var passOn = Set<UIPress>()
        for press in presses {
            if model.capturesRemote, let key = RemoteKey(press) {
                held[ObjectIdentifier(press)] = key
                model.input.began(key)
            } else {
                passOn.insert(press)
            }
        }
        if !passOn.isEmpty { super.pressesBegan(passOn, with: event) }
    }

    override func pressesEnded(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        finish(presses, event: event, cancelled: false)
    }

    override func pressesCancelled(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        finish(presses, event: event, cancelled: true)
    }

    private func finish(_ presses: Set<UIPress>, event: UIPressesEvent?, cancelled: Bool) {
        var passOn = Set<UIPress>()
        for press in presses {
            if let key = held.removeValue(forKey: ObjectIdentifier(press)) {
                model.input.ended(key, cancelled: cancelled)
            } else {
                passOn.insert(press)
            }
        }
        guard !passOn.isEmpty else { return }
        if cancelled { super.pressesCancelled(passOn, with: event) } else { super.pressesEnded(passOn, with: event) }
    }
}
