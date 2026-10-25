import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird

/// fanart.tv logos for a channel's movies and shows (optional; needs FANART_API_KEY). fanart.tv has no
/// network-logo endpoint, so suggestions come from what the channel plays: each show's and movie's clear logo.
struct FanartClient: Sendable {
    typealias Transport = @Sendable (URLRequest) async throws -> HTTPResult
    let apiKey: String
    let transport: Transport

    init(apiKey: String, transport: Transport? = nil) {
        self.apiKey = apiKey
        if let transport {
            self.transport = transport
        } else {
            let configuration = URLSessionConfiguration.ephemeral
            configuration.timeoutIntervalForRequest = 8
            let session = URLSession(configuration: configuration)
            self.transport = { request in
                let (data, response) = try await session.data(for: request)
                return HTTPResult(status: (response as? HTTPURLResponse)?.statusCode ?? 0, headers: [:], data: data)
            }
        }
    }

    struct Logo: Codable, Sendable, Equatable {
        var url: String
        /// The movie or show it belongs to.
        var source: String
        var language: String?
        var likes: Int
    }

    private struct Image: Decodable {
        let url: String
        let lang: String?
        let likes: String?
    }

    /// Movie logos by TMDB ID (`hdmovielogo`, then `movielogo`), show logos by TVDB ID (`hdtvlogo`, then `clearlogo`).
    func logos(movieTMDB: String?, showTVDB: String?, title: String) async -> [Logo] {
        let path: String, keys: [String]
        if let showTVDB { path = "tv/\(showTVDB)"; keys = ["hdtvlogo", "clearlogo"] }
        else if let movieTMDB { path = "movies/\(movieTMDB)"; keys = ["hdmovielogo", "movielogo"] }
        else { return [] }
        guard var components = URLComponents(string: "https://webservice.fanart.tv/v3/" + path) else { return [] }
        components.queryItems = [URLQueryItem(name: "api_key", value: apiKey)]
        guard let url = components.url, let result = try? await transport(URLRequest(url: url)), result.status == 200,
              let object = try? JSONSerialization.jsonObject(with: result.data) as? [String: Any] else { return [] }
        var logos: [Logo] = []
        for key in keys {
            guard let list = object[key], let data = try? JSONSerialization.data(withJSONObject: list),
                  let images = try? JSONDecoder().decode([Image].self, from: data) else { continue }
            logos += images.filter { $0.url.hasPrefix("https://") }.map {
                Logo(url: $0.url, source: title, language: $0.lang, likes: Int($0.likes ?? "") ?? 0)
            }
        }
        // English and language-neutral logos first, most liked first; two per title is plenty.
        let ranked = logos.sorted { a, b in
            let la = ["en", "00", nil].contains(a.language), lb = ["en", "00", nil].contains(b.language)
            return la != lb ? la : a.likes > b.likes
        }
        return Array(ranked.prefix(2))
    }
}

struct LogoSuggestions: ResponseCodable {
    var configured: Bool
    var logos: [FanartClient.Logo]
}

func addLogoSuggestionRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db

    // Up to eight of the channel's movies and shows, in content order.
    api.get("channels/:id/logo-suggestions") { _, context -> LogoSuggestions in
        let id = try context.parameters.require("id", as: Int.self)
        guard let fanart = services.fanart else { return LogoSuggestions(configured: false, logos: []) }
        let entries = try ChannelStore(db: db).entries(channelID: id)
        let programs = try ProgramList.expand(entries, db: db, followCollectionOrder: false)
        var titles: [(title: String, tmdb: String?, tvdb: String?)] = []
        var seen: Set<Int> = []
        let decoder = JSONDecoder()
        for program in programs where titles.count < 8 {
            guard let row = try db.query("""
                SELECT i.kind, i.title, i.provider_ids, i.series_id, s.title AS s_title, s.provider_ids AS s_ids FROM items i
                LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ?
                """, program.itemID).first else { continue }
            let key = row.int("series_id") ?? program.itemID
            guard row.string("kind") != "video", seen.insert(key).inserted else { continue }
            let isEpisode = row.string("kind") == "episode"
            let ids = (isEpisode ? row.string("s_ids") : row.string("provider_ids"))
                .flatMap { try? decoder.decode([String: String].self, from: Data($0.utf8)) } ?? [:]
            titles.append((isEpisode ? row.string("s_title") ?? "" : row.string("title") ?? "",
                           isEpisode ? nil : ids["Tmdb"], isEpisode ? ids["Tvdb"] : nil))
        }
        var logos: [FanartClient.Logo] = []
        for title in titles {
            logos += await fanart.logos(movieTMDB: title.tmdb, showTVDB: title.tvdb, title: title.title)
        }
        return LogoSuggestions(configured: true, logos: logos)
    }
}
