import Foundation

@main struct DiscoveryProbe {
    @MainActor static func main() throws {
        let name = "PrimeTime test " + UUID().uuidString
        let service = NetService(domain: "local.", type: "_primetime._tcp.", name: name, port: 18093)
        let discovery = ServerDiscovery()
        service.publish(); discovery.start()
        defer { discovery.stop(); service.stop() }
        let deadline = Date().addingTimeInterval(15)
        while Date() < deadline && !discovery.servers.contains(where: { $0.name == name }) {
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        guard let found = discovery.servers.first(where: { $0.name == name }),
              URLComponents(string: found.address)?.port == 18093 else {
            throw NSError(domain: "Discovery probe", code: 1, userInfo: [NSLocalizedDescriptionKey: "Local Bonjour advertisement was not resolved."])
        }
        service.stop()
        let removalDeadline = Date().addingTimeInterval(5)
        while Date() < removalDeadline && discovery.servers.contains(where: { $0.name == name }) {
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        guard !discovery.servers.contains(where: { $0.name == name }) else {
            throw NSError(domain: "Discovery probe", code: 2, userInfo: [NSLocalizedDescriptionKey: "Removed service remained in discovery results."])
        }
        discovery.stop()
        guard discovery.servers.isEmpty else { fatalError("Discovery did not clear on stop") }
        print("PASS: real Bonjour browse, resolve, service removal and lifecycle cleanup")
    }
}
