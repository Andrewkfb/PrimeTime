import Foundation
import Testing
@testable import PrimeTimeServer

private func parsed(_ text: String) throws -> RuleNode { try RuleExpression.parse(text) }

private func parseError(_ text: String) -> RuleSyntaxError? {
    do {
        _ = try RuleExpression.parse(text)
        return nil
    } catch {
        return error
    }
}

/// The expression examples from the Auto Collections plugin's USAGE.md (MIT) that use data PrimeTime syncs.
private let autoCollectionsExamples = [
    #"GENRE "Action" AND COMMUNITYRATING ">7.0""#,
    #"STUDIO "Pixar" OR DIRECTOR "Hayao Miyazaki""#,
    #"(GENRE "Comedy" AND YEAR ">=2020") OR (GENRE "Drama" AND CRITICSRATING ">80")"#,
    #"MOVIE AND COMMUNITYRATING ">8.0" AND NOT GENRE "Documentary""#,
    #"FILENAME "REMUX" OR (FILENAME "2160p" AND (FILENAME "DV" OR FILENAME "HDR"))"#,
    #"LANG "French" AND NOT SUB "English""#,
    #"TAG "Family" AND LIBRARY "Movies""#,
    #"LIBRARY "4K Movies" AND RESOLUTION "4K""#,
    #"NOT RESOLUTION "4K""#,
    #"MOVIE AND RUNTIME "<45""#,
    #"MOVIE AND RUNTIME "<=100" AND GENRE "Comedy""#,
    #"CHANNELS ">=6" AND AUDIOCODEC "atmos""#,
    #"WRITER "George Carlin" AND TAG "Stand-Up""#,
    #"ADDEDDATE "<=7""#,
    #"RELEASEDATE "<=1825""#,
    #"RELEASEDATE ">30""#,
    #"PARENTALRATING "PG-13" OR RATING "PG""#,
]

@Test func autoCollectionsExpressionsParse() throws {
    for example in autoCollectionsExamples {
        #expect(parseError(example) == nil, "\(example): \(parseError(example)?.message ?? "")")
    }
    // Keywords whose data PrimeTime doesn't sync say so, with the position.
    let tagline = parseError(#"OVERVIEW "heist" OR TAGLINE "one last job""#)
    #expect(tagline?.position == 21 && tagline?.message.contains("isn't available") == true)
    #expect(parseError(#"RESOLUTION "4K" AND HDR "DOVI""#)?.position == 21)
    // Watch-history examples were retired from PrimeTime (2026-12-04).
    #expect(parseError(#"MOVIE AND UNPLAYED AND COMMUNITYRATING ">7.5""#)?.position == 11)
    #expect(parseError(#"SHOW AND WATCHED AND GENRE "Drama""#)?.message.contains("was removed") == true)
}

@Test func expressionStructureAndErrors() throws {
    // AND binds before OR; NOT binds tightest; flat chains flatten.
    let node = try parsed(#"GENRE "A" OR GENRE "B" AND NOT YEAR ">=1980""#)
    guard case .or(let parts) = node, parts.count == 2, case .and(let right) = parts[1], case .not = right[1] else {
        Issue.record("unexpected tree \(node)")
        return
    }
    #expect(try RuleExpression.parse(#"MOVIE AND (WATCHED)"#, allowRetired: true) == .and([
        .term(RuleRow(field: "category", op: "any", value: .list(["Movie"]))),
        .term(RuleRow(field: "watched", op: "is", value: .bool(true))),
    ]))
    // EPISODE followed by a value is the episode number, not the category.
    #expect(try parsed(#"EPISODE "3""#) == .term(RuleRow(field: "episode", op: "=", value: .number(3))))
    #expect(try parsed(#"title "=Pilot""#) == .term(RuleRow(field: "title", op: "is", value: .text("Pilot"))))

    #expect(parseError(#"GENRE "Comedy"#)?.position == 7)
    #expect(parseError(#"GENRE "Comedy" YEAR "1980""#)?.message == "Expected AND or OR before “YEAR” at character 16")
    #expect(parseError(#"(GENRE "A""#)?.position == 11)
    #expect(parseError(#"YEAR "recent""#)?.position == 6)
    #expect(parseError(#"BOGUS "x""#)?.message == "Unknown field BOGUS at character 1")
    #expect(parseError(#"FAVORITE "yes""#)?.position == 10)
    #expect(parseError("GENRE Comedy")?.position == 7)
    #expect(parseError("  ")?.position == 1)
}

@Test func rowsAndExpressionsConvert() throws {
    let rule = SmartRule(match: .all, rows: [
        RuleRow(field: "genre", op: "any", value: .list(["Comedy", "Drama"])),
        RuleRow(field: "year", op: ">=", value: .number(1980)),
        RuleRow(field: "label", op: "not", value: .list(["Kids OK"])),
        RuleRow(field: "favorite", op: "isNot", value: .bool(true)),
        RuleRow(field: "title", op: "startsWith", value: .text("The")),
        RuleRow(field: "added", op: "withinDays", value: .number(30)),
        RuleRow(field: "category", op: "any", value: .list(["Movie"])),
    ])
    let expression = RuleExpression.expression(for: rule)
    #expect(expression == #"(GENRE "Comedy" OR GENRE "Drama") AND YEAR ">=1980" AND NOT LABEL "Kids OK" AND NOT FAVORITE AND TITLE "^The" AND ADDED "<=30" AND MOVIE"#)
    let back = try #require(RuleExpression.rows(for: try parsed(expression)))
    #expect(back.match == .all && back.rows == rule.rows)
    // Nested expressions stay in Advanced Mode.
    #expect(RuleExpression.rows(for: try parsed(#"(GENRE "A" AND YEAR "1990") OR TITLE "x""#)) == nil)
    #expect(RuleExpression.summary(for: rule).hasPrefix("Genre is Comedy or Drama · Year 1980 or later · Label is not Kids OK · Not favorited"))
    // Incomplete rows don't count; no conditions match nothing.
    #expect(try RuleExpression.node(for: SmartRule(rows: [RuleRow(field: "genre", op: "any", value: .list([]))])) == nil)
}

private func item(_ id: Int, _ kind: String, _ title: String, series: Int? = nil, genres: [String] = [], year: Int? = nil,
                  minutes: Double? = nil, played: Bool = false, labels: [String] = [], cast: [String] = [], added: Date? = nil,
                  season: Int? = nil, episode: Int? = nil) -> RuleItem {
    RuleItem(id: id, kind: kind, title: title, sortTitle: title.lowercased(), seriesID: series,
             seriesTitle: kind == "series" ? title : series.map { _ in "Cheers" }, seriesSortTitle: "cheers", videoGroupID: nil,
             groupOrder: nil, season: season, episode: episode, year: year, runtimeMinutes: minutes, genres: genres, labels: labels,
             techTags: ["HD", "Stereo"], studios: [], contentRating: nil, score: nil, criticScore: nil, overview: "", cast: cast,
             directors: [], writers: [], producers: [], folders: [], library: "Movies", resolution: "1080p", audioChannels: 2,
             audioCodec: "aac", audioLanguages: ["eng", "English"], subtitleLanguages: [], filename: nil, favorite: false,
             played: played, dateAdded: added, released: nil, lastPlayed: nil, favoritedAt: nil, playable: kind != "series")
}

@Test func evaluationCoversShowsAndRespectsTypes() throws {
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    let items = [
        item(1, "movie", "Airplane!", genres: ["Comedy"], year: 1980, minutes: 88, cast: ["Leslie Nielsen"], added: now.addingTimeInterval(-86_400 * 3)),
        item(2, "movie", "Alien", genres: ["Sci-Fi", "Horror"], year: 1979, minutes: 117, played: true),
        item(3, "series", "Cheers", genres: ["Comedy"], year: 1982),
        item(4, "episode", "Give Me a Ring Sometime", series: 3, genres: ["Comedy"], minutes: 24, season: 1, episode: 1),
        item(5, "episode", "Christmas Cheers", series: 3, genres: ["Comedy"], minutes: 24, labels: ["Holiday"], season: 6, episode: 12),
    ]
    let index = RuleIndex(items: items, byID: Dictionary(uniqueKeysWithValues: items.enumerated().map { ($1.id, $0) }),
                          episodesBySeries: [3: [4, 5]], videosByGroup: [:])
    let comedy = try parsed(#"GENRE "comedy""#)
    #expect(index.evaluate(comedy, types: [.movie, .show, .episode], now: now).map(\.id) == [1, 3]) // the show covers its episodes
    #expect(index.evaluate(comedy, types: [.episode], now: now).map(\.id) == [4, 5])
    #expect(index.evaluate(try parsed(#"EPISODETITLE "Christmas" OR LABEL "Holiday""#), types: [.episode], now: now).map(\.id) == [5])
    #expect(index.evaluate(try parsed(#"YEAR ">=1980" AND NOT GENRE "Horror""#), types: [.movie], now: now).map(\.id) == [1])
    // The retired filter's old meaning, as the upgrade capture reads it.
    #expect(index.evaluate(try RuleExpression.parse("UNWATCHED", allowRetired: true), types: [.movie], now: now).map(\.id) == [1])
    #expect(index.evaluate(try parsed(#"ADDED "<=7""#), types: [.movie], now: now).map(\.id) == [1])
    #expect(index.evaluate(try parsed(#"RUNTIME "<=30""#), types: [.episode], now: now).count == 2)
    #expect(index.evaluate(try parsed(#"ACTOR "nielsen""#), types: [.movie], now: now).map(\.id) == [1])
    #expect(index.evaluate(try parsed(#"TAG "HD" AND LANG "English""#), types: [.movie], now: now).count == 2)
    #expect(index.evaluate(nil, types: [.movie], now: now).isEmpty)
    #expect(index.leaves(of: items[2]) == [4, 5])
}

@Test func sharedRuleIndexInvalidatesOnWritesAndRollback() throws {
    let db = try testDatabase()
    #expect(try RuleIndex.load(db).items.isEmpty)
    try db.run("INSERT INTO items (provider_id, kind, title, sort_title, synced_at) VALUES ('cache-test', 'movie', 'Before', 'before', 'test')")
    #expect(try RuleIndex.load(db).items.first?.title == "Before")
    enum Rollback: Error { case test }
    #expect(throws: Rollback.self) {
        try db.transaction {
            try db.run("UPDATE items SET title = 'During'")
            #expect(try RuleIndex.load(db).items.first?.title == "During")
            throw Rollback.test
        }
    }
    #expect(try RuleIndex.load(db).items.first?.title == "Before")
    try db.run("UPDATE items SET favorite = 1")
    #expect(try RuleIndex.load(db).items.first?.favorite == true)
}

@Test func jellyfinLabelsSearchCanFindTagsBeyondTheSuggestionCapAndMatchExactly() throws {
    let fillerTags = (0..<405).map { "Tag \($0)" }
    let items = [
        item(1, "movie", "Two tags", labels: ["Family", "Retro"]),
        item(2, "series", "One tag", labels: ["retro", "Family Holidays"]),
        item(3, "episode", "Only an episode", labels: ["Retro"]),
        item(4, "movie", "Many tags", labels: fillerTags + ["Zoo"]),
        item(5, "movie", "No exact tag", labels: ["Retro Rewind"]),
    ]
    let index = RuleIndex(items: items, byID: Dictionary(uniqueKeysWithValues: items.enumerated().map { ($1.id, $0) }),
                          episodesBySeries: [:], videosByGroup: [:])
    #expect(!index.suggestions(for: "label").contains("Zoo"))
    #expect(index.suggestions(for: "label", query: " zOO ") == ["Zoo"])
    #expect(index.suggestions(for: "label", query: "stereo").isEmpty)
    for (op, expected) in [("any", [1, 2]), ("all", [1])] {
        let rule = SmartRule(rows: [RuleRow(field: "label", op: op, value: .list(["Family", "Retro"]))])
        let preview = try rulePreview(rule, types: [.movie, .show], limit: 12, index: index)
        #expect(preview.items.map(\.id) == expected)
    }
}
