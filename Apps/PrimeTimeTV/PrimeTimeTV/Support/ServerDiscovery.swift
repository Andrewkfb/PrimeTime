import Foundation
import Observation

/// LAN discovery is an optional shortcut; saved/manual Tailscale endpoints work independently.
@MainActor @Observable final class ServerDiscovery: NSObject, @preconcurrency NetServiceBrowserDelegate, @preconcurrency NetServiceDelegate {
    struct Server { var name: String; var address: String }
    var servers: [Server] = []
    var message = "Looking for nearby servers. You can also enter a LAN or Tailscale address."
    private var browser: NetServiceBrowser?
    private var services: [NetService] = []
    private var resolved: [ObjectIdentifier: Server] = [:]

    func start() {
        stop()
        message = "Looking for nearby servers. You can also enter a LAN or Tailscale address."
        let browser = NetServiceBrowser()
        self.browser = browser; browser.delegate = self
        browser.searchForServices(ofType: "_primetime._tcp.", inDomain: "local.")
    }
    func stop() {
        browser?.stop(); browser?.delegate = nil; browser = nil
        services.forEach { $0.stop(); $0.delegate = nil }
        services = []; resolved = [:]; servers = []
    }
    func netServiceBrowser(_ browser: NetServiceBrowser, didFind service: NetService, moreComing: Bool) {
        guard self.browser === browser else { return }
        services.append(service); service.delegate = self; service.resolve(withTimeout: 5)
    }
    func netServiceBrowser(_ browser: NetServiceBrowser, didRemove service: NetService, moreComing: Bool) {
        services.filter { $0 == service }.forEach { resolved.removeValue(forKey: ObjectIdentifier($0)); $0.stop(); $0.delegate = nil }
        services.removeAll { $0 == service }; refresh()
    }
    func netServiceBrowser(_ browser: NetServiceBrowser, didNotSearch errorDict: [String: NSNumber]) {
        guard self.browser === browser else { return }
        message = "Discovery is unavailable. Enter the server address manually."
    }
    func netServiceDidResolveAddress(_ sender: NetService) {
        guard services.contains(where: { $0 === sender }), let host = sender.hostName,
              (1...65535).contains(sender.port) else { return }
        var parts = URLComponents(); parts.scheme = "http"; parts.host = host; parts.port = sender.port
        guard let address = parts.url?.absoluteString else { return }
        resolved[ObjectIdentifier(sender)] = Server(name: sender.name, address: address); refresh()
    }
    private func refresh() { servers = resolved.values.sorted { $0.name < $1.name } }
}
