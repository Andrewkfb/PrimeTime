import Foundation

// Smart Rules: conditions over the synced library, used by collections and channels.
//
// Advanced Mode uses the expression syntax of the Jellyfin Auto Collections plugin
// (https://github.com/KeksBombe/jellyfin-plugin-auto-collections, MIT License): AND, OR, NOT,
// parentheses and KEYWORD "value", with comparisons inside the quotes (YEAR ">=1980"). PrimeTime adds
// its own keywords (SHOWNAME, EPISODETITLE, SEASON, EPISODE, FOLDER, FAVORITE, LABEL), "=x" for exact
// text and "^x" for starts-with. Only the syntax is borrowed; the parser and evaluator are PrimeTime's.

/// A rule as the admin edits it: rows combined with Match all/any, or an Advanced Mode expression.
struct SmartRule: Codable, Sendable, Equatable {
    enum Match: String, Codable, Sendable { case all, any }

    var match: Match = .all
    var rows: [RuleRow] = []
    /// Advanced Mode text. When present it wins over the rows (which mirror it when it's flat).
    var expr: String?

    init(match: Match = .all, rows: [RuleRow] = [], expr: String? = nil) {
        self.match = match
        self.rows = rows
        self.expr = expr
    }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        match = try container.decodeIfPresent(Match.self, forKey: .match) ?? .all
        rows = try container.decodeIfPresent([RuleRow].self, forKey: .rows) ?? []
        expr = try container.decodeIfPresent(String.self, forKey: .expr)
    }

    var hasExpression: Bool { !(expr ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
}

struct RuleRow: Codable, Sendable, Equatable {
    var field: String
    var op: String
    var value: RuleValue
}

/// A condition's value: a list of names, a number, text or a yes/no.
enum RuleValue: Codable, Sendable, Equatable {
    case list([String])
    case number(Double)
    case text(String)
    case bool(Bool)

    init(from decoder: any Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let list = try? container.decode([String].self) { self = .list(list) }
        else if let bool = try? container.decode(Bool.self) { self = .bool(bool) }
        else if let number = try? container.decode(Double.self) { self = .number(number) }
        else { self = .text(try container.decode(String.self)) }
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .list(let list): try container.encode(list)
        case .number(let number): try container.encode(number)
        case .text(let text): try container.encode(text)
        case .bool(let bool): try container.encode(bool)
        }
    }

    var list: [String] {
        switch self {
        case .list(let list): list
        case .text(let text): [text]
        default: []
        }
    }

    var number: Double? {
        switch self {
        case .number(let number): number
        case .text(let text): Double(text)
        default: nil
        }
    }

    var text: String {
        switch self {
        case .text(let text): text
        case .list(let list): list.joined(separator: ", ")
        case .number(let number): RuleField.format(number)
        case .bool(let bool): bool ? "yes" : "no"
        }
    }
}

/// The library item types a rule looks at. A matched show covers its episodes.
enum RuleItemType: String, Codable, Sendable, CaseIterable {
    case movie, show, episode, video

    static let channelDefault: [RuleItemType] = [.movie, .show, .episode, .video]
    static let collectionDefault: [RuleItemType] = [.movie, .show]

    var itemKind: String { self == .show ? "series" : rawValue }
}

struct RuleField: Sendable {
    enum Kind: String, Sendable { case list, number, text, bool, days }

    var key: String
    var label: String
    /// Singular, for summaries ("Genre is Comedy").
    var one: String
    var kind: Kind
    /// The keyword the expression form uses.
    var keyword: String
    var unit: String?

    static let operators: [Kind: [(String, String)]] = [
        .list: [("any", "is any of"), ("all", "is all of"), ("not", "is none of")],
        .number: [("=", "is"), ("!=", "is not"), (">=", "at least"), ("<=", "at most")],
        .text: [("contains", "contains"), ("notContains", "does not contain"), ("is", "is"), ("startsWith", "starts with")],
        .bool: [("is", "is"), ("isNot", "is not")],
        .days: [("withinDays", "in the last"), ("olderThanDays", "more than")],
    ]

    /// In the order the visual editor lists them: the plan's fields first, then the extra Auto Collections ones.
    static let all: [RuleField] = [
        RuleField(key: "category", label: "Categories", one: "Category", kind: .list, keyword: "CATEGORY"),
        RuleField(key: "genre", label: "Genres", one: "Genre", kind: .list, keyword: "GENRE"),
        RuleField(key: "tag", label: "Tags", one: "Tag", kind: .list, keyword: "TAG"),
        RuleField(key: "label", label: "Labels", one: "Label", kind: .list, keyword: "LABEL"),
        RuleField(key: "score", label: "Quality Rating", one: "Quality rating", kind: .number, keyword: "SCORE"),
        RuleField(key: "contentRating", label: "Content Rating", one: "Content rating", kind: .list, keyword: "RATING"),
        RuleField(key: "duration", label: "Duration", one: "Duration", kind: .number, keyword: "RUNTIME", unit: "min"),
        RuleField(key: "showName", label: "Show Name", one: "Show name", kind: .text, keyword: "SHOWNAME"),
        RuleField(key: "title", label: "Title", one: "Title", kind: .text, keyword: "TITLE"),
        RuleField(key: "episodeTitle", label: "Episode Title", one: "Episode title", kind: .text, keyword: "EPISODETITLE"),
        RuleField(key: "summary", label: "Summary", one: "Summary", kind: .text, keyword: "SUMMARY"),
        RuleField(key: "season", label: "Season Number", one: "Season", kind: .number, keyword: "SEASON"),
        RuleField(key: "episode", label: "Episode Number", one: "Episode", kind: .number, keyword: "EPISODE"),
        RuleField(key: "year", label: "Year", one: "Year", kind: .number, keyword: "YEAR"),
        RuleField(key: "cast", label: "Cast", one: "Cast", kind: .text, keyword: "ACTOR"),
        RuleField(key: "director", label: "Directors", one: "Director", kind: .text, keyword: "DIRECTOR"),
        RuleField(key: "folder", label: "Folder", one: "Folder", kind: .list, keyword: "FOLDER"),
        RuleField(key: "favorite", label: "Favorited", one: "Favorited", kind: .bool, keyword: "FAVORITE"),
        RuleField(key: "added", label: "Date Added", one: "Added", kind: .days, keyword: "ADDED", unit: "days"),
        RuleField(key: "released", label: "Date Released", one: "Released", kind: .days, keyword: "RELEASEDATE", unit: "days"),
        RuleField(key: "writer", label: "Writers", one: "Writer", kind: .text, keyword: "WRITER"),
        RuleField(key: "producer", label: "Producers", one: "Producer", kind: .text, keyword: "PRODUCER"),
        RuleField(key: "studio", label: "Studios", one: "Studio", kind: .list, keyword: "STUDIO"),
        RuleField(key: "criticScore", label: "Critic Rating", one: "Critic rating", kind: .number, keyword: "CRITICSRATING"),
        RuleField(key: "library", label: "Library", one: "Library", kind: .list, keyword: "LIBRARY"),
        RuleField(key: "resolution", label: "Resolution", one: "Resolution", kind: .list, keyword: "RESOLUTION"),
        RuleField(key: "audioChannels", label: "Audio Channels", one: "Audio channels", kind: .number, keyword: "CHANNELS"),
        RuleField(key: "audioCodec", label: "Audio Codec", one: "Audio codec", kind: .text, keyword: "AUDIOCODEC"),
        RuleField(key: "audioLanguage", label: "Audio Language", one: "Audio language", kind: .list, keyword: "LANG"),
        RuleField(key: "subtitleLanguage", label: "Subtitle Language", one: "Subtitle language", kind: .list, keyword: "SUB"),
        RuleField(key: "filename", label: "File Name", one: "File name", kind: .text, keyword: "FILENAME"),
    ]

    /// Fields new rules can't use. Saved rules that use them keep their last resolved result (see RetiredRules).
    static let retired: [RuleField] = [
        RuleField(key: "watched", label: "Watched", one: "Watched", kind: .bool, keyword: "WATCHED"),
    ]

    /// Every field, retired ones included, so saved rules still summarize and convert.
    static let byKey: [String: RuleField] = Dictionary(uniqueKeysWithValues: (all + retired).map { ($0.key, $0) })

    /// Keywords and aliases (Auto Collections spellings included) to field keys.
    static let keywords: [String: String] = {
        var map = Dictionary(uniqueKeysWithValues: all.map { ($0.keyword, $0.key) })
        let aliases = [
            "GENRES": "genre", "TAGS": "tag", "LABELS": "label", "COMMUNITYRATING": "score", "USERRATING": "score",
            "PARENTALRATING": "contentRating", "PARENTAL": "contentRating", "CONTENTRATING": "contentRating",
            "DURATION": "duration", "LENGTH": "duration", "OVERVIEW": "summary", "DESCRIPTION": "summary", "PLOT": "summary",
            "CAST": "cast", "ADDEDDATE": "added", "RELEASE": "released", "CRITICS": "criticScore",
            "QUALITY": "resolution", "AUDIOCHANNELS": "audioChannels", "ACODEC": "audioCodec",
        ]
        map.merge(aliases) { a, _ in a }
        for keyword in RetiredRules.keywords { map[keyword] = nil }
        return map
    }()

    /// Bare words that mean a category.
    static let bareCategories = ["MOVIE": "Movie", "MOVIES": "Movie", "SHOW": "Show", "SHOWS": "Show",
                                 "EPISODE": "Episode", "EPISODES": "Episode", "VIDEO": "Video", "VIDEOS": "Video"]

    /// Auto Collections keywords PrimeTime's cache can't answer, with why.
    static let unsupported = ["TAGLINE", "CUSTOMRATING", "CUSTOM", "PRODUCTIONLOCATION", "LOCATION", "COUNTRY", "HDR",
                              "VIDEORANGE", "DYNAMICRANGE", "EPISODEAIRDATE", "EPISODEAIR", "LASTAIR"]

    static func format(_ number: Double) -> String {
        number == number.rounded() ? String(Int(number)) : String((number * 100).rounded() / 100)
    }
}
