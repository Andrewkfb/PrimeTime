import AVFoundation
import UIKit

@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    /// One model for the app's single window scene.
    @MainActor static let model = AppModel()

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
        return true
    }
}

/// tvOS requires the scene lifecycle. The window's root controller takes the remote while the player or guide is up.
final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    private var started = false

    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options connectionOptions: UIScene.ConnectionOptions) {
        guard let scene = scene as? UIWindowScene else { return }
        let window = UIWindow(windowScene: scene)
        window.rootViewController = RemoteHostingController(model: AppDelegate.model)
        window.makeKeyAndVisible()
        self.window = window
        if !started {
            started = true
            AppDelegate.model.start()
            #if DEBUG
            AppDelegate.model.input.watchDebugCommands()
            #endif
        }
        self.scene(scene, openURLContexts: connectionOptions.urlContexts)
    }

    func sceneWillEnterForeground(_ scene: UIScene) {
        AppDelegate.model.refresh()
        AppDelegate.model.live.resumeAfterBackground()
    }

    func scene(_ scene: UIScene, openURLContexts contexts: Set<UIOpenURLContext>) {
        #if DEBUG
        for context in contexts { _ = AppDelegate.model.input.handleDebugURL(context.url) }
        #endif
    }
}
