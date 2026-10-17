import CSQLite
import Hummingbird
import PrimeTimeCore

struct HealthResponse: ResponseCodable {
    let status: String
    let milestone: String
    let sqliteVersion: String
    let jellyfinConfigured: Bool
}

struct PingResponse: ResponseCodable {
    let libraries: [MediaLibrary]
}

func makeRouter(provider: (any LibraryProvider)?) -> Router<BasicRequestContext> {
    let router = Router()
    router.get("health") { _, _ in
        HealthResponse(status: "ok", milestone: "M0", sqliteVersion: String(cString: sqlite3_libversion()),
                       jellyfinConfigured: provider != nil)
    }
    router.get("jellyfin/ping") { _, _ -> PingResponse in
        guard let provider else {
            throw HTTPError(.serviceUnavailable, message: "Jellyfin is not configured. Set JELLYFIN_URL and JELLYFIN_API_KEY.")
        }
        do {
            return PingResponse(libraries: try await provider.libraries())
        } catch {
            // Upstream errors may contain credentials, URLs or media paths. Do not expose them.
            throw HTTPError(.badGateway, message: "Jellyfin connection failed. Check its address, API key and availability.")
        }
    }
    return router
}

@main
enum PrimeTimeServer {
    static func main() async throws {
        let configuration = try ServerConfiguration()
        let provider = configuration.jellyfin.map { JellyfinClient(configuration: $0) }
        let app = Application(
            router: makeRouter(provider: provider),
            configuration: .init(address: .hostname(configuration.host, port: configuration.port))
        )
        try await app.runService()
    }
}
