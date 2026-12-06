import Foundation

/// A parsed rule. AND binds tighter than OR; NOT binds tightest.
indirect enum RuleNode: Sendable, Equatable {
    case and([RuleNode])
    case or([RuleNode])
    case not(RuleNode)
    case term(RuleRow)
}

struct RuleSyntaxError: Error, Equatable, CustomStringConvertible {
    var message: String
    /// 1-based character position.
    var position: Int
    var description: String { message }
}

enum RuleExpression {
    // MARK: Parsing

    private struct Token {
        enum Kind { case word, string, open, close }
        var kind: Kind
        var value: String
        var raw: String
        var position: Int
    }

    /// `allowRetired` reads saved WATCHED and UNWATCHED terms; only the upgrade capture evaluates them.
    static func parse(_ source: String, allowRetired: Bool = false) throws(RuleSyntaxError) -> RuleNode {
        guard !source.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw RuleSyntaxError(message: "Type an expression, for example GENRE \"Comedy\" AND YEAR \">=1980\".", position: 1)
        }
        let tokens = try tokenize(source)
        var parser = Parser(tokens: tokens, end: source.count + 1, allowRetired: allowRetired)
        let node = try parser.parseOr()
        if let extra = parser.peek {
            let shown = extra.raw
            throw RuleSyntaxError(
                message: extra.kind == .close ? "Unexpected ) at character \(extra.position)"
                    : "Expected AND or OR before “\(shown)” at character \(extra.position)",
                position: extra.position)
        }
        return node
    }

    private static func tokenize(_ source: String) throws(RuleSyntaxError) -> [Token] {
        var tokens: [Token] = []
        let characters = Array(source)
        var index = 0
        let quotes: Set<Character> = ["\"", "“", "”"]
        while index < characters.count {
            let character = characters[index]
            if character.isWhitespace { index += 1; continue }
            if character == "(" || character == ")" {
                tokens.append(Token(kind: character == "(" ? .open : .close, value: String(character), raw: String(character), position: index + 1))
                index += 1
                continue
            }
            if quotes.contains(character) {
                let start = index
                var value = ""
                index += 1
                while index < characters.count, !quotes.contains(characters[index]) {
                    if characters[index] == "\\", index + 1 < characters.count {
                        value.append(characters[index + 1])
                        index += 2
                        continue
                    }
                    value.append(characters[index])
                    index += 1
                }
                guard index < characters.count else {
                    throw RuleSyntaxError(message: "Missing closing quote for the value that starts at character \(start + 1)", position: start + 1)
                }
                index += 1
                tokens.append(Token(kind: .string, value: value, raw: "\"\(value)\"", position: start + 1))
                continue
            }
            if character.isLetter || character == "_" {
                let start = index
                while index < characters.count, characters[index].isLetter || characters[index] == "_" { index += 1 }
                let raw = String(characters[start..<index])
                tokens.append(Token(kind: .word, value: raw.uppercased(), raw: raw, position: start + 1))
                continue
            }
            throw RuleSyntaxError(message: "Unexpected character “\(character)” at character \(index + 1). Put values in double quotes.",
                                  position: index + 1)
        }
        return tokens
    }

    private struct Parser {
        var tokens: [Token]
        var index = 0
        let end: Int
        let allowRetired: Bool

        init(tokens: [Token], end: Int, allowRetired: Bool) {
            self.tokens = tokens
            self.end = end
            self.allowRetired = allowRetired
        }

        var peek: Token? { index < tokens.count ? tokens[index] : nil }

        func isWord(_ token: Token?, _ word: String) -> Bool { token?.kind == .word && token?.value == word }

        mutating func parseOr() throws(RuleSyntaxError) -> RuleNode {
            var nodes = [try parseAnd()]
            while isWord(peek, "OR") { index += 1; nodes.append(try parseAnd()) }
            return flatten(nodes, or: true)
        }

        mutating func parseAnd() throws(RuleSyntaxError) -> RuleNode {
            var nodes = [try parseNot()]
            while isWord(peek, "AND") { index += 1; nodes.append(try parseNot()) }
            return flatten(nodes, or: false)
        }

        mutating func parseNot() throws(RuleSyntaxError) -> RuleNode {
            if isWord(peek, "NOT") {
                index += 1
                return .not(try parseNot())
            }
            return try parseTerm()
        }

        func flatten(_ nodes: [RuleNode], or: Bool) -> RuleNode {
            var flat: [RuleNode] = []
            for node in nodes {
                switch node {
                case .or(let inner) where or: flat += inner
                case .and(let inner) where !or: flat += inner
                default: flat.append(node)
                }
            }
            return flat.count == 1 ? flat[0] : (or ? .or(flat) : .and(flat))
        }

        mutating func parseTerm() throws(RuleSyntaxError) -> RuleNode {
            guard let token = peek else {
                throw RuleSyntaxError(message: "Expected a field such as GENRE or YEAR at character \(end)", position: end)
            }
            switch token.kind {
            case .open:
                index += 1
                let inner = try parseOr()
                guard let close = peek, close.kind == .close else {
                    let found = peek.map { ", found “\($0.raw)” at character \($0.position)" } ?? ""
                    throw RuleSyntaxError(message: "Expected ) to close the ( at character \(token.position)\(found)",
                                          position: peek?.position ?? end)
                }
                _ = close
                index += 1
                return inner
            case .close:
                throw RuleSyntaxError(message: "Unexpected ) at character \(token.position)", position: token.position)
            case .string:
                throw RuleSyntaxError(message: "Expected a field name before the value at character \(token.position) (for example GENRE \(token.raw))",
                                      position: token.position)
            case .word:
                break
            }
            if token.value == "AND" || token.value == "OR" {
                throw RuleSyntaxError(message: "Expected a condition before \(token.value) at character \(token.position)", position: token.position)
            }
            index += 1
            let next = peek
            if let category = RuleField.bareCategories[token.value], !(token.value == "EPISODE" && next?.kind == .string) {
                return .term(RuleRow(field: "category", op: "any", value: .list([category])))
            }
            if RetiredRules.keywords.contains(token.value) {
                guard allowRetired else {
                    throw RuleSyntaxError(message: "\(token.raw) was removed: PrimeTime no longer filters by watch history. Remove it at character \(token.position)",
                                          position: token.position)
                }
                if let next, next.kind == .string {
                    throw RuleSyntaxError(message: "\(token.value) takes no value; remove the quoted text at character \(next.position)",
                                          position: next.position)
                }
                let negative = ["UNWATCHED", "UNPLAYED"].contains(token.value)
                return .term(RuleRow(field: "watched", op: negative ? "isNot" : "is", value: .bool(true)))
            }
            if RuleField.unsupported.contains(token.value) {
                throw RuleSyntaxError(message: "\(token.raw) isn't available in PrimeTime (Jellyfin doesn't send it in the sync) at character \(token.position)",
                                      position: token.position)
            }
            guard let key = RuleField.keywords[token.value], let field = RuleField.byKey[key] else {
                throw RuleSyntaxError(message: "Unknown field \(token.raw) at character \(token.position)", position: token.position)
            }
            if field.kind == .bool {
                if let next, next.kind == .string {
                    throw RuleSyntaxError(message: "\(token.value) takes no value; remove the quoted text at character \(next.position)",
                                          position: next.position)
                }
                return .term(RuleRow(field: key, op: "is", value: .bool(true)))
            }
            guard let value = next, value.kind == .string else {
                throw RuleSyntaxError(message: "Expected a quoted value after \(token.value) at character \(next?.position ?? end)",
                                      position: next?.position ?? end)
            }
            index += 1
            let raw = value.value
            switch field.kind {
            case .list:
                let trimmed = raw.trimmingCharacters(in: .whitespaces)
                guard !trimmed.isEmpty else {
                    throw RuleSyntaxError(message: "Empty value after \(token.value) at character \(value.position)", position: value.position)
                }
                return .term(RuleRow(field: key, op: "any", value: .list([trimmed])))
            case .text:
                var op = "contains", text = raw
                if raw.hasPrefix("=") { op = "is"; text = String(raw.dropFirst()) }
                else if raw.hasPrefix("^") { op = "startsWith"; text = String(raw.dropFirst()) }
                guard !text.trimmingCharacters(in: .whitespaces).isEmpty else {
                    throw RuleSyntaxError(message: "Empty value after \(token.value) at character \(value.position)", position: value.position)
                }
                return .term(RuleRow(field: key, op: op, value: .text(text)))
            case .number, .days:
                guard let (op, number) = comparison(raw) else {
                    let example = field.kind == .days ? "<=30" : key == "year" ? ">=1980" : ">=7"
                    throw RuleSyntaxError(message: "\(token.value) needs a number such as \"\(example)\" at character \(value.position)",
                                          position: value.position)
                }
                if field.kind == .days {
                    // Days back from today: "<=30" is recent, ">30" is older.
                    switch op {
                    case "<=", "<", "=": return .term(RuleRow(field: key, op: "withinDays", value: .number(number)))
                    case ">", ">=": return .term(RuleRow(field: key, op: "olderThanDays", value: .number(number)))
                    default:
                        throw RuleSyntaxError(message: "\(token.value) counts days back from today; use \"<=30\" or \">30\" at character \(value.position)",
                                              position: value.position)
                    }
                }
                return .term(RuleRow(field: key, op: op, value: .number(number)))
            case .bool:
                fatalError("handled above")
            }
        }

        func comparison(_ raw: String) -> (String, Double)? {
            var text = raw.trimmingCharacters(in: .whitespaces)
            var op = "="
            for candidate in [">=", "<=", "!=", "=", ">", "<"] where text.hasPrefix(candidate) {
                op = candidate
                text = String(text.dropFirst(candidate.count)).trimmingCharacters(in: .whitespaces)
                break
            }
            guard let number = Double(text), number.isFinite else { return nil }
            return (op, number)
        }
    }

    // MARK: Rows

    static func isComplete(_ row: RuleRow) -> Bool {
        guard let field = RuleField.byKey[row.field] else { return false }
        switch field.kind {
        case .list: return !row.value.list.isEmpty
        case .number, .days: return row.value.number != nil
        case .text: return !row.value.text.trimmingCharacters(in: .whitespaces).isEmpty
        case .bool: return true
        }
    }

    /// The rule as a tree, or nil when it has no complete condition (which matches nothing). A retired condition is an
    /// error unless `allowRetired`, so a saved rule that uses one is never evaluated without it.
    static func node(for rule: SmartRule, allowRetired: Bool = false) throws(RuleSyntaxError) -> RuleNode? {
        if rule.hasExpression { return try parse(rule.expr!, allowRetired: allowRetired) }
        let rows = rule.rows.filter(isComplete)
        guard !rows.isEmpty else { return nil }
        if !allowRetired, rows.contains(where: { RetiredRules.fieldKeys.contains($0.field) }) {
            throw RuleSyntaxError(message: "The Watched condition was removed: PrimeTime no longer filters by watch history. Remove the condition.",
                                  position: 1)
        }
        let terms = rows.map { RuleNode.term($0) }
        return terms.count == 1 ? terms[0] : (rule.match == .any ? .or(terms) : .and(terms))
    }

    /// Whether a saved rule uses a retired condition anywhere, nested terms included. Text inside quotes doesn't count.
    static func usesRetiredTerms(_ rule: SmartRule) -> Bool {
        if rule.hasExpression {
            guard let node = try? parse(rule.expr!, allowRetired: true) else { return false }
            return containsRetired(node)
        }
        return rule.rows.contains { RetiredRules.fieldKeys.contains($0.field) && isComplete($0) }
    }

    private static func containsRetired(_ node: RuleNode) -> Bool {
        switch node {
        case .and(let nodes), .or(let nodes): nodes.contains(where: containsRetired)
        case .not(let inner): containsRetired(inner)
        case .term(let row): RetiredRules.fieldKeys.contains(row.field)
        }
    }

    // MARK: Rows to expression

    private static func quoted(_ text: String) -> String {
        "\"" + text.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    private static func atom(_ field: RuleField, _ value: String) -> String {
        if field.key == "category", let bare = ["Movie": "MOVIE", "Show": "SHOW", "Episode": "EPISODE", "Video": "VIDEO"][value] {
            return bare
        }
        return field.keyword + " " + quoted(value)
    }

    static func expression(for row: RuleRow) -> String {
        guard let field = RuleField.byKey[row.field] else { return "" }
        switch field.kind {
        case .list:
            let parts = row.value.list.map { atom(field, $0) }
            if row.op == "all" { return parts.count > 1 ? "(" + parts.joined(separator: " AND ") + ")" : parts.first ?? "" }
            let any = parts.count > 1 ? "(" + parts.joined(separator: " OR ") + ")" : parts.first ?? ""
            return row.op == "not" ? "NOT " + any : any
        case .number:
            return field.keyword + " " + quoted(row.op + RuleField.format(row.value.number ?? 0))
        case .text:
            let text = row.value.text
            switch row.op {
            case "notContains": return "NOT " + field.keyword + " " + quoted(text)
            case "is": return field.keyword + " " + quoted("=" + text)
            case "startsWith": return field.keyword + " " + quoted("^" + text)
            default: return field.keyword + " " + quoted(text)
            }
        case .bool:
            let positive = row.op != "isNot"
            if field.key == "watched" { return positive ? "WATCHED" : "UNWATCHED" }
            return positive ? field.keyword : "NOT " + field.keyword
        case .days:
            let days = RuleField.format(row.value.number ?? 0)
            return field.keyword + " " + quoted((row.op == "olderThanDays" ? ">" : "<=") + days)
        }
    }

    static func expression(for rule: SmartRule) -> String {
        rule.rows.filter(isComplete).map(expression(for:)).joined(separator: rule.match == .any ? " OR " : " AND ")
    }

    // MARK: Expression to rows

    /// Rows for a flat AND or OR of simple conditions; nil when the expression needs Advanced Mode.
    static func rows(for node: RuleNode) -> (match: SmartRule.Match, rows: [RuleRow])? {
        var match = SmartRule.Match.all
        var children = [node]
        switch node {
        case .and(let inner): children = inner
        case .or(let inner): match = .any; children = inner
        default: break
        }
        var rows: [RuleRow] = []
        for child in children {
            guard let row = row(for: child) else { return nil }
            rows.append(row)
        }
        return (match, rows)
    }

    private static func allowed(_ row: RuleRow) -> Bool {
        guard let field = RuleField.byKey[row.field] else { return false }
        return RuleField.operators[field.kind]?.contains { $0.0 == row.op } ?? false
    }

    private static func row(for node: RuleNode) -> RuleRow? {
        switch node {
        case .term(let row):
            return allowed(row) ? row : nil
        case .not(let inner):
            switch inner {
            case .term(let row):
                guard let field = RuleField.byKey[row.field] else { return nil }
                switch (field.kind, row.op) {
                case (.list, "any"): return RuleRow(field: row.field, op: "not", value: row.value)
                case (.number, "="): return RuleRow(field: row.field, op: "!=", value: row.value)
                case (.number, "!="): return RuleRow(field: row.field, op: "=", value: row.value)
                case (.text, "contains"): return RuleRow(field: row.field, op: "notContains", value: row.value)
                case (.bool, _): return RuleRow(field: row.field, op: row.op == "is" ? "isNot" : "is", value: .bool(true))
                default: return nil
                }
            case .or(let inner):
                return sameList(inner).map { RuleRow(field: $0.field, op: "not", value: .list($0.values)) }
            default:
                return nil
            }
        case .or(let inner):
            return sameList(inner).map { RuleRow(field: $0.field, op: "any", value: .list($0.values)) }
        case .and(let inner):
            return sameList(inner).map { RuleRow(field: $0.field, op: "all", value: .list($0.values)) }
        }
    }

    /// "GENRE "A" OR GENRE "B"" (one list field throughout) as one row's values.
    private static func sameList(_ nodes: [RuleNode]) -> (field: String, values: [String])? {
        var field: String?
        var values: [String] = []
        for node in nodes {
            guard case .term(let row) = node, RuleField.byKey[row.field]?.kind == .list, row.op == "any",
                  field == nil || field == row.field else { return nil }
            field = row.field
            values += row.value.list
        }
        return field.map { ($0, values) }
    }

    // MARK: Summaries

    static func summary(for rule: SmartRule?) -> String {
        guard let rule else { return "No rule" }
        if rule.hasExpression { return rule.expr!.trimmingCharacters(in: .whitespacesAndNewlines) }
        let rows = rule.rows.filter(isComplete)
        guard !rows.isEmpty else { return "No conditions yet" }
        return rows.map(summary(for:)).joined(separator: rule.match == .any ? " or " : " · ")
    }

    private static func joined(_ values: [String], _ word: String) -> String {
        values.count < 2 ? values.first ?? "" : values.dropLast().joined(separator: ", ") + " \(word) " + values.last!
    }

    static func summary(for row: RuleRow) -> String {
        guard let field = RuleField.byKey[row.field] else { return "?" }
        switch field.kind {
        case .list:
            switch row.op {
            case "all": return "\(field.one) is \(joined(row.value.list, "and"))"
            case "not": return "\(field.one) is not \(joined(row.value.list, "or"))"
            default: return "\(field.one) is \(joined(row.value.list, "or"))"
            }
        case .number:
            let number = RuleField.format(row.value.number ?? 0), unit = field.unit.map { " " + $0 } ?? ""
            if field.key == "year" {
                switch row.op {
                case ">=": return "Year \(number) or later"
                case "<=": return "Year \(number) or earlier"
                case ">": return "Year after \(number)"
                case "<": return "Year before \(number)"
                case "!=": return "Year not \(number)"
                default: return "Year \(number)"
                }
            }
            switch row.op {
            case ">=": return "\(field.one) \(number)\(unit) or more"
            case "<=": return "\(field.one) \(number)\(unit) or less"
            case ">": return "\(field.one) over \(number)\(unit)"
            case "<": return "\(field.one) under \(number)\(unit)"
            case "!=": return "\(field.one) not \(number)\(unit)"
            default: return "\(field.one) \(number)\(unit)"
            }
        case .text:
            let verb = ["contains": "contains", "notContains": "does not contain", "is": "is", "startsWith": "starts with"][row.op] ?? row.op
            return "\(field.one) \(verb) “\(row.value.text)”"
        case .bool:
            if field.key == "watched" { return row.op == "isNot" ? "Unwatched" : "Watched" }
            return row.op == "isNot" ? "Not favorited" : "Favorited"
        case .days:
            let days = Int(row.value.number ?? 0)
            let span = days == 1 ? "1 day" : "\(days) days"
            return row.op == "olderThanDays" ? "\(field.one) over \(span) ago" : "\(field.one) in the last \(span)"
        }
    }
}
