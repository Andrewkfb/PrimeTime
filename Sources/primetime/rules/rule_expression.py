"""Port of `Rules/RuleExpression.swift`: the Advanced Mode parser, rows ⇄ expression conversion and summaries.

Positions in messages count Swift `Character`s (grapheme clusters), 1-based, as the admin's editor shows them.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from primetime.rules.smart_rule import (
    RETIRED_FIELD_KEYS,
    RETIRED_KEYWORDS,
    Kind,
    Match,
    RuleField,
    RuleRow,
    RuleValue,
    SmartRule,
)
from primetime.rules.swift_text import (
    drop_first,
    graphemes,
    has_prefix,
    int_from_double,
    is_letter,
    is_whitespace,
    swift_double,
    swift_upper,
    trim_whitespaces,
)
from primetime.util import trim_whitespace


@dataclass(eq=True)
class RuleNode:
    """A parsed rule (Swift indirect enum `RuleNode`). AND binds tighter than OR; NOT binds tightest.

    `kind` is `and`, `or`, `not` or `term`: `nodes` holds the children of `and`/`or` and the single operand of
    `not`; `row` holds a term's condition. Build nodes with `RuleNode.and_`, `or_`, `not_` and `term`."""

    kind: str
    nodes: list[RuleNode] = field(default_factory=list)
    row: RuleRow | None = None

    @classmethod
    def and_(cls, nodes: list[RuleNode]) -> RuleNode:
        return cls("and", list(nodes))

    @classmethod
    def or_(cls, nodes: list[RuleNode]) -> RuleNode:
        return cls("or", list(nodes))

    @classmethod
    def not_(cls, inner: RuleNode) -> RuleNode:
        return cls("not", [inner])

    @classmethod
    def term(cls, row: RuleRow) -> RuleNode:
        return cls("term", [], row)

    @property
    def inner(self) -> RuleNode:
        """The operand of a `not` node."""
        return self.nodes[0]

    def __repr__(self) -> str:
        if self.kind == "term":
            return f"term({self.row!r})"
        return f"{self.kind}({self.nodes!r})"


class RuleSyntaxError(Exception):
    """A rule that can't be parsed: the message and its 1-based character position."""

    def __init__(self, message: str, position: int):
        super().__init__(message)
        self.message = message
        self.position = position

    def __str__(self) -> str:
        return self.message

    def __eq__(self, other: object) -> bool:
        return isinstance(other, RuleSyntaxError) and (self.message, self.position) == (other.message, other.position)

    __hash__ = Exception.__hash__


@dataclass
class _Token:
    kind: str  # word, string, open or close
    value: str
    raw: str
    position: int


_QUOTES = ('"', "“", "”")


def _tokenize(source: str) -> list[_Token]:
    tokens: list[_Token] = []
    characters = graphemes(source)
    index = 0
    count = len(characters)
    while index < count:
        character = characters[index]
        if is_whitespace(character):
            index += 1
            continue
        if character in ("(", ")"):
            tokens.append(_Token("open" if character == "(" else "close", character, character, index + 1))
            index += 1
            continue
        if character in _QUOTES:
            start = index
            value = []
            index += 1
            while index < count and characters[index] not in _QUOTES:
                if characters[index] == "\\" and index + 1 < count:
                    value.append(characters[index + 1])
                    index += 2
                    continue
                value.append(characters[index])
                index += 1
            if index >= count:
                raise RuleSyntaxError(f"Missing closing quote for the value that starts at character {start + 1}",
                                      start + 1)
            index += 1
            text = "".join(value)
            tokens.append(_Token("string", text, f'"{text}"', start + 1))
            continue
        if is_letter(character) or character == "_":
            start = index
            while index < count and (is_letter(characters[index]) or characters[index] == "_"):
                index += 1
            raw = "".join(characters[start:index])
            tokens.append(_Token("word", swift_upper(raw), raw, start + 1))
            continue
        raise RuleSyntaxError(f"Unexpected character “{character}” at character {index + 1}. Put values in double quotes.",
                              index + 1)
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Token], end: int, allow_retired: bool):
        self.tokens = tokens
        self.index = 0
        self.end = end
        self.allow_retired = allow_retired

    @property
    def peek(self) -> _Token | None:
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    @staticmethod
    def is_word(token: _Token | None, word: str) -> bool:
        return token is not None and token.kind == "word" and token.value == word

    def parse_or(self) -> RuleNode:
        nodes = [self.parse_and()]
        while self.is_word(self.peek, "OR"):
            self.index += 1
            nodes.append(self.parse_and())
        return self.flatten(nodes, True)

    def parse_and(self) -> RuleNode:
        nodes = [self.parse_not()]
        while self.is_word(self.peek, "AND"):
            self.index += 1
            nodes.append(self.parse_not())
        return self.flatten(nodes, False)

    def parse_not(self) -> RuleNode:
        if self.is_word(self.peek, "NOT"):
            self.index += 1
            return RuleNode.not_(self.parse_not())
        return self.parse_term()

    @staticmethod
    def flatten(nodes: list[RuleNode], is_or: bool) -> RuleNode:
        flat: list[RuleNode] = []
        for node in nodes:
            if node.kind == ("or" if is_or else "and"):
                flat += node.nodes
            else:
                flat.append(node)
        if len(flat) == 1:
            return flat[0]
        return RuleNode.or_(flat) if is_or else RuleNode.and_(flat)

    def parse_term(self) -> RuleNode:
        token = self.peek
        if token is None:
            raise RuleSyntaxError(f"Expected a field such as GENRE or YEAR at character {self.end}", self.end)
        if token.kind == "open":
            self.index += 1
            inner = self.parse_or()
            close = self.peek
            if close is None or close.kind != "close":
                found = f", found “{close.raw}” at character {close.position}" if close is not None else ""
                raise RuleSyntaxError(f"Expected ) to close the ( at character {token.position}{found}",
                                      close.position if close is not None else self.end)
            self.index += 1
            return inner
        if token.kind == "close":
            raise RuleSyntaxError(f"Unexpected ) at character {token.position}", token.position)
        if token.kind == "string":
            raise RuleSyntaxError(
                f"Expected a field name before the value at character {token.position} (for example GENRE {token.raw})",
                token.position)
        if token.value in ("AND", "OR"):
            raise RuleSyntaxError(f"Expected a condition before {token.value} at character {token.position}",
                                  token.position)
        self.index += 1
        following = self.peek
        category = RuleField.bareCategories.get(token.value)
        if category is not None and not (token.value == "EPISODE" and following is not None
                                         and following.kind == "string"):
            return RuleNode.term(RuleRow("category", "any", RuleValue.of_list([category])))
        if token.value in RETIRED_KEYWORDS:
            if not self.allow_retired:
                raise RuleSyntaxError(
                    f"{token.raw} was removed: PrimeTime no longer filters by watch history. "
                    f"Remove it at character {token.position}", token.position)
            if following is not None and following.kind == "string":
                raise RuleSyntaxError(
                    f"{token.value} takes no value; remove the quoted text at character {following.position}",
                    following.position)
            negative = token.value in ("UNWATCHED", "UNPLAYED")
            return RuleNode.term(RuleRow("watched", "isNot" if negative else "is", RuleValue.of_bool(True)))
        if token.value in RuleField.unsupported:
            raise RuleSyntaxError(
                f"{token.raw} isn't available in PrimeTime (Jellyfin doesn't send it in the sync) "
                f"at character {token.position}", token.position)
        key = RuleField.keywords.get(token.value)
        rule_field = RuleField.byKey.get(key) if key is not None else None
        if key is None or rule_field is None:
            raise RuleSyntaxError(f"Unknown field {token.raw} at character {token.position}", token.position)
        if rule_field.kind == Kind.bool:
            if following is not None and following.kind == "string":
                raise RuleSyntaxError(
                    f"{token.value} takes no value; remove the quoted text at character {following.position}",
                    following.position)
            return RuleNode.term(RuleRow(key, "is", RuleValue.of_bool(True)))
        if following is None or following.kind != "string":
            position = following.position if following is not None else self.end
            raise RuleSyntaxError(f"Expected a quoted value after {token.value} at character {position}", position)
        value = following
        self.index += 1
        raw = value.value
        if rule_field.kind == Kind.list:
            trimmed = trim_whitespaces(raw)
            if not trimmed:
                raise RuleSyntaxError(f"Empty value after {token.value} at character {value.position}", value.position)
            return RuleNode.term(RuleRow(key, "any", RuleValue.of_list([trimmed])))
        if rule_field.kind == Kind.text:
            op, text = "contains", raw
            if has_prefix(raw, "="):
                op, text = "is", drop_first(raw)
            elif has_prefix(raw, "^"):
                op, text = "startsWith", drop_first(raw)
            if not trim_whitespaces(text):
                raise RuleSyntaxError(f"Empty value after {token.value} at character {value.position}", value.position)
            return RuleNode.term(RuleRow(key, op, RuleValue.of_text(text)))
        # number and days
        compared = self.comparison(raw)
        if compared is None:
            example = "<=30" if rule_field.kind == Kind.days else ">=1980" if key == "year" else ">=7"
            raise RuleSyntaxError(f'{token.value} needs a number such as "{example}" at character {value.position}',
                                  value.position)
        op, number = compared
        if rule_field.kind == Kind.days:
            # Days back from today: "<=30" is recent, ">30" is older.
            if op in ("<=", "<", "="):
                return RuleNode.term(RuleRow(key, "withinDays", RuleValue.of_number(number)))
            if op in (">", ">="):
                return RuleNode.term(RuleRow(key, "olderThanDays", RuleValue.of_number(number)))
            raise RuleSyntaxError(
                f'{token.value} counts days back from today; use "<=30" or ">30" at character {value.position}',
                value.position)
        return RuleNode.term(RuleRow(key, op, RuleValue.of_number(number)))

    @staticmethod
    def comparison(raw: str) -> tuple[str, float] | None:
        text = trim_whitespaces(raw)
        op = "="
        for candidate in (">=", "<=", "!=", "=", ">", "<"):
            if has_prefix(text, candidate):
                op = candidate
                text = trim_whitespaces(drop_first(text, len(candidate)))
                break
        number = swift_double(text)
        if number is None or number != number or number in (float("inf"), float("-inf")):
            return None
        return op, number


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _atom(rule_field: RuleField, value: str) -> str:
    if rule_field.key == "category":
        bare = {"Movie": "MOVIE", "Show": "SHOW", "Episode": "EPISODE", "Video": "VIDEO"}.get(value)
        if bare is not None:
            return bare
    return rule_field.keyword + " " + _quoted(value)


def _joined(values: list[str], word: str) -> str:
    if len(values) < 2:
        return values[0] if values else ""
    return ", ".join(values[:-1]) + f" {word} " + values[-1]


class RuleExpression:
    """Swift `enum RuleExpression` (a namespace)."""

    # MARK: Parsing

    @staticmethod
    def parse(source: str, allow_retired: bool = False) -> RuleNode:
        """`allow_retired` reads saved WATCHED and UNWATCHED terms; only the upgrade capture evaluates them.
        Raises `RuleSyntaxError`."""
        if not trim_whitespace(source):
            raise RuleSyntaxError('Type an expression, for example GENRE "Comedy" AND YEAR ">=1980".', 1)
        tokens = _tokenize(source)
        parser = _Parser(tokens, len(graphemes(source)) + 1, allow_retired)
        node = parser.parse_or()
        extra = parser.peek
        if extra is not None:
            message = (f"Unexpected ) at character {extra.position}" if extra.kind == "close"
                       else f"Expected AND or OR before “{extra.raw}” at character {extra.position}")
            raise RuleSyntaxError(message, extra.position)
        return node

    # MARK: Rows

    @staticmethod
    def is_complete(row: RuleRow) -> bool:
        rule_field = RuleField.byKey.get(row.field)
        if rule_field is None:
            return False
        if rule_field.kind == Kind.list:
            return bool(row.value.list)
        if rule_field.kind in (Kind.number, Kind.days):
            return row.value.number is not None
        if rule_field.kind == Kind.text:
            return bool(trim_whitespaces(row.value.text))
        return True

    @staticmethod
    def node(rule: SmartRule, allow_retired: bool = False) -> RuleNode | None:
        """Swift `node(for:allowRetired:)`: the rule as a tree, or None when it has no complete condition (which
        matches nothing). A retired condition raises unless `allow_retired`, so a saved rule that uses one is never
        evaluated without it."""
        if rule.has_expression:
            return RuleExpression.parse(rule.expr or "", allow_retired)
        rows = [row for row in rule.rows if RuleExpression.is_complete(row)]
        if not rows:
            return None
        if not allow_retired and any(row.field in RETIRED_FIELD_KEYS for row in rows):
            raise RuleSyntaxError("The Watched condition was removed: PrimeTime no longer filters by watch history. "
                                  "Remove the condition.", 1)
        terms = [RuleNode.term(row) for row in rows]
        if len(terms) == 1:
            return terms[0]
        return RuleNode.or_(terms) if rule.match == Match.any else RuleNode.and_(terms)

    @staticmethod
    def uses_retired_terms(rule: SmartRule) -> bool:
        """Whether a saved rule uses a retired condition anywhere, nested terms included. Text inside quotes
        doesn't count."""
        if rule.has_expression:
            try:
                node = RuleExpression.parse(rule.expr or "", True)
            except RuleSyntaxError:
                return False
            return RuleExpression._contains_retired(node)
        return any(row.field in RETIRED_FIELD_KEYS and RuleExpression.is_complete(row) for row in rule.rows)

    @staticmethod
    def _contains_retired(node: RuleNode) -> bool:
        if node.kind == "term":
            return node.row is not None and node.row.field in RETIRED_FIELD_KEYS
        return any(RuleExpression._contains_retired(child) for child in node.nodes)

    # MARK: Rows to expression

    @staticmethod
    def row_expression(row: RuleRow) -> str:
        """Swift `expression(for: RuleRow)`."""
        rule_field = RuleField.byKey.get(row.field)
        if rule_field is None:
            return ""
        kind = rule_field.kind
        if kind == Kind.list:
            parts = [_atom(rule_field, value) for value in row.value.list]
            if row.op == "all":
                return "(" + " AND ".join(parts) + ")" if len(parts) > 1 else (parts[0] if parts else "")
            any_text = "(" + " OR ".join(parts) + ")" if len(parts) > 1 else (parts[0] if parts else "")
            return "NOT " + any_text if row.op == "not" else any_text
        if kind == Kind.number:
            number = row.value.number
            return rule_field.keyword + " " + _quoted(row.op + RuleField.format(number if number is not None else 0))
        if kind == Kind.text:
            text = row.value.text
            if row.op == "notContains":
                return "NOT " + rule_field.keyword + " " + _quoted(text)
            if row.op == "is":
                return rule_field.keyword + " " + _quoted("=" + text)
            if row.op == "startsWith":
                return rule_field.keyword + " " + _quoted("^" + text)
            return rule_field.keyword + " " + _quoted(text)
        if kind == Kind.bool:
            positive = row.op != "isNot"
            if rule_field.key == "watched":
                return "WATCHED" if positive else "UNWATCHED"
            return rule_field.keyword if positive else "NOT " + rule_field.keyword
        number = row.value.number
        days = RuleField.format(number if number is not None else 0)
        return rule_field.keyword + " " + _quoted((">" if row.op == "olderThanDays" else "<=") + days)

    @staticmethod
    def expression(rule: SmartRule | RuleRow) -> str:
        """Swift `expression(for: SmartRule)` (and, given a row, `expression(for: RuleRow)`)."""
        if isinstance(rule, RuleRow):
            return RuleExpression.row_expression(rule)
        separator = " OR " if rule.match == Match.any else " AND "
        return separator.join(RuleExpression.row_expression(row) for row in rule.rows if RuleExpression.is_complete(row))

    # MARK: Expression to rows

    @staticmethod
    def rows(node: RuleNode) -> tuple[Match, list[RuleRow]] | None:
        """Swift `rows(for:)`: rows for a flat AND or OR of simple conditions; None when the expression needs
        Advanced Mode."""
        match = Match.all
        children = [node]
        if node.kind == "and":
            children = node.nodes
        elif node.kind == "or":
            match = Match.any
            children = node.nodes
        rows: list[RuleRow] = []
        for child in children:
            row = RuleExpression._row(child)
            if row is None:
                return None
            rows.append(row)
        return match, rows

    @staticmethod
    def _allowed(row: RuleRow) -> bool:
        rule_field = RuleField.byKey.get(row.field)
        if rule_field is None:
            return False
        return any(op == row.op for op, _ in RuleField.operators.get(rule_field.kind, []))

    @staticmethod
    def _row(node: RuleNode) -> RuleRow | None:
        if node.kind == "term":
            assert node.row is not None
            return node.row if RuleExpression._allowed(node.row) else None
        if node.kind == "not":
            inner = node.inner
            if inner.kind == "term":
                row = inner.row
                assert row is not None
                rule_field = RuleField.byKey.get(row.field)
                if rule_field is None:
                    return None
                kind = rule_field.kind
                if kind == Kind.list and row.op == "any":
                    return RuleRow(row.field, "not", row.value)
                if kind == Kind.number and row.op == "=":
                    return RuleRow(row.field, "!=", row.value)
                if kind == Kind.number and row.op == "!=":
                    return RuleRow(row.field, "=", row.value)
                if kind == Kind.text and row.op == "contains":
                    return RuleRow(row.field, "notContains", row.value)
                if kind == Kind.bool:
                    return RuleRow(row.field, "isNot" if row.op == "is" else "is", RuleValue.of_bool(True))
                return None
            if inner.kind == "or":
                same = RuleExpression._same_list(inner.nodes)
                return RuleRow(same[0], "not", RuleValue.of_list(same[1])) if same is not None else None
            return None
        same = RuleExpression._same_list(node.nodes)
        if same is None:
            return None
        return RuleRow(same[0], "any" if node.kind == "or" else "all", RuleValue.of_list(same[1]))

    @staticmethod
    def _same_list(nodes: list[RuleNode]) -> tuple[str, list[str]] | None:
        """'GENRE "A" OR GENRE "B"' (one list field throughout) as one row's values."""
        found: str | None = None
        values: list[str] = []
        for node in nodes:
            row = node.row if node.kind == "term" else None
            if row is None:
                return None
            rule_field = RuleField.byKey.get(row.field)
            if rule_field is None or rule_field.kind != Kind.list or row.op != "any" \
                    or not (found is None or found == row.field):
                return None
            found = row.field
            values += row.value.list
        return (found, values) if found is not None else None

    # MARK: Summaries

    @staticmethod
    def summary(rule: SmartRule | RuleRow | None) -> str:
        """Swift `summary(for: SmartRule?)` (and, given a row, `summary(for: RuleRow)`)."""
        if isinstance(rule, RuleRow):
            return RuleExpression.row_summary(rule)
        if rule is None:
            return "No rule"
        if rule.has_expression:
            return trim_whitespace(rule.expr or "")
        rows = [row for row in rule.rows if RuleExpression.is_complete(row)]
        if not rows:
            return "No conditions yet"
        return (" or " if rule.match == Match.any else " · ").join(RuleExpression.row_summary(row) for row in rows)

    @staticmethod
    def row_summary(row: RuleRow) -> str:
        """Swift `summary(for: RuleRow)`."""
        rule_field = RuleField.byKey.get(row.field)
        if rule_field is None:
            return "?"
        kind = rule_field.kind
        if kind == Kind.list:
            values = row.value.list
            if row.op == "all":
                return f"{rule_field.one} is {_joined(values, 'and')}"
            if row.op == "not":
                return f"{rule_field.one} is not {_joined(values, 'or')}"
            return f"{rule_field.one} is {_joined(values, 'or')}"
        if kind == Kind.number:
            value = row.value.number
            number = RuleField.format(value if value is not None else 0)
            unit = " " + rule_field.unit if rule_field.unit is not None else ""
            if rule_field.key == "year":
                return {">=": f"Year {number} or later", "<=": f"Year {number} or earlier", ">": f"Year after {number}",
                        "<": f"Year before {number}", "!=": f"Year not {number}"}.get(row.op, f"Year {number}")
            one = rule_field.one
            return {">=": f"{one} {number}{unit} or more", "<=": f"{one} {number}{unit} or less",
                    ">": f"{one} over {number}{unit}", "<": f"{one} under {number}{unit}",
                    "!=": f"{one} not {number}{unit}"}.get(row.op, f"{one} {number}{unit}")
        if kind == Kind.text:
            verb = {"contains": "contains", "notContains": "does not contain", "is": "is",
                    "startsWith": "starts with"}.get(row.op, row.op)
            return f"{rule_field.one} {verb} “{row.value.text}”"
        if kind == Kind.bool:
            if rule_field.key == "watched":
                return "Unwatched" if row.op == "isNot" else "Watched"
            return "Not favorited" if row.op == "isNot" else "Favorited"
        value = row.value.number
        days = int_from_double(value if value is not None else 0)
        span = "1 day" if days == 1 else f"{days} days"
        return f"{rule_field.one} over {span} ago" if row.op == "olderThanDays" else f"{rule_field.one} in the last {span}"

    # Snake-case aliases matching the Swift labels.
    node_for = node
    expression_for = expression
    summary_for = summary
