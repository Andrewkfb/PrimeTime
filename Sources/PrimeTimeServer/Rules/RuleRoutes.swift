import Foundation
import Hummingbird

struct RuleFieldInfo: Codable, Sendable {
    var key: String
    var label: String
    var kind: String
    var keyword: String
    var unit: String?
    var operators: [[String]]
}

struct RuleFieldList: ResponseCodable { var fields: [RuleFieldInfo]; var itemTypes: [[String]] }

struct RulePreviewRequest: Codable {
    var rule: SmartRule
    var types: [RuleItemType]?
    var limit: Int?
}

struct RuleMatch: Codable, Sendable {
    var kind: EntryKind
    var id: Int
    var title: String
    var subtitle: String?
    var imageURL: String?
    var playable: Bool
}

struct RulePreview: ResponseCodable {
    /// A syntax error in the Advanced Mode text, with its 1-based character position.
    var error: String?
    var position: Int?
    /// The rows as an expression (for switching to Advanced Mode).
    var expression: String
    /// For an expression: whether it's a flat list the visual editor can show, and those rows.
    var convertible: Bool
    var match: SmartRule.Match?
    var rows: [RuleRow]?
    var summary: String
    var count: Int
    /// movie, show, episode and video counts.
    var byKind: [String: Int]
    var items: [RuleMatch]
}

struct SuggestionList: ResponseCodable { var values: [String] }

func addRuleRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db

    api.get("rules/fields") { _, _ in
        RuleFieldList(
            fields: RuleField.all.map {
                RuleFieldInfo(key: $0.key, label: $0.label, kind: $0.kind.rawValue, keyword: $0.keyword, unit: $0.unit,
                              operators: (RuleField.operators[$0.kind] ?? []).map { [$0.0, $0.1] })
            },
            itemTypes: [["movie", "Movies"], ["show", "Shows"], ["episode", "Episodes"], ["video", "Videos"]])
    }

    api.get("rules/suggestions") { request, _ -> SuggestionList in
        guard let field = request.uri.queryParameters["field"].map(String.init), RuleField.byKey[field] != nil else {
            throw HTTPError(.badRequest, message: "Unknown field.")
        }
        let query = request.uri.queryParameters["q"].map(String.init) ?? ""
        return SuggestionList(values: try RuleIndex.load(db).suggestions(for: field, query: query))
    }

    api.post("rules/preview") { request, context -> RulePreview in
        let body = try await request.decode(as: RulePreviewRequest.self, context: context)
        return try rulePreview(body.rule, types: body.types ?? RuleItemType.channelDefault, limit: min(200, body.limit ?? 24),
                               index: try RuleIndex.load(db))
    }
}

func rulePreview(_ rule: SmartRule, types: [RuleItemType], limit: Int, index: RuleIndex) throws -> RulePreview {
    var preview = RulePreview(error: nil, position: nil, expression: RuleExpression.expression(for: rule), convertible: true,
                              match: nil, rows: nil, summary: RuleExpression.summary(for: rule), count: 0, byKind: [:], items: [])
    let node: RuleNode?
    do {
        node = try RuleExpression.node(for: rule)
    } catch {
        preview.error = error.message
        preview.position = error.position
        preview.convertible = false
        return preview
    }
    if rule.hasExpression {
        preview.expression = rule.expr!
        if let node, let rows = RuleExpression.rows(for: node) {
            preview.match = rows.match
            preview.rows = rows.rows
        } else {
            preview.convertible = false
        }
    }
    let matches = index.evaluate(node, types: types)
    preview.count = matches.count
    for item in matches {
        let kind = item.kind == "series" ? "show" : item.kind
        preview.byKind[kind, default: 0] += 1
    }
    preview.items = matches.prefix(limit).map { item in
        RuleMatch(kind: CollectionStore.entryKind(item), id: item.id, title: item.title,
                  subtitle: item.kind == "episode" ? CollectionStore.displayTitle(item) + " · " + CollectionStore.playSubtitle(item)
                      : item.kind == "series" ? "\(index.episodesBySeries[item.id]?.count ?? 0) episodes" : CollectionStore.playSubtitle(item),
                  imageURL: "/api/images/items/\(item.id)",
                  playable: item.kind == "series" ? !(index.episodesBySeries[item.id] ?? []).isEmpty : item.playable)
    }
    return preview
}
