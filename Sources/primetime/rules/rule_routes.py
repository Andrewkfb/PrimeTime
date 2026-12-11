"""Port of `Rules/RuleRoutes.swift`: the rule editor's field list, suggestions and previews."""
from __future__ import annotations

from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

from primetime.rules.rule_engine import RuleIndex
from primetime.rules.rule_expression import RuleExpression, RuleNode, RuleSyntaxError
from primetime.rules.smart_rule import Match, RuleField, RuleItemType, RuleRow, SmartRule
from primetime.web import HTTPError, Request, RouterGroup


@dataclass
class RuleFieldInfo:
    key: str
    label: str
    kind: str
    keyword: str
    unit: str | None
    operators: list[list[str]]


@dataclass
class RuleFieldList:
    fields: list[RuleFieldInfo]
    itemTypes: list[list[str]]
    #: Fields saved rules may still name but new rules can't use.
    retired: list[RuleFieldInfo]


@dataclass
class RulePreviewRequest:
    rule: SmartRule
    types: list[RuleItemType] | None = None
    limit: int | None = None


@dataclass
class RuleMatch:
    kind: Any  # EntryKind
    id: int
    title: str
    subtitle: str | None
    imageURL: str | None
    playable: bool


@dataclass
class RulePreview:
    #: A syntax error in the Advanced Mode text, with its 1-based character position.
    error: str | None
    position: int | None
    #: The rows as an expression (for switching to Advanced Mode).
    expression: str
    #: For an expression: whether it's a flat list the visual editor can show, and those rows.
    convertible: bool
    match: Match | None
    rows: list[RuleRow] | None
    summary: str
    count: int
    #: movie, show, episode and video counts.
    byKind: dict[str, int]
    items: list[RuleMatch]
    #: The rule uses a removed Watched or Unwatched condition. It matches nothing new until that is replaced.
    retired: bool = False

    def to_json(self) -> dict[str, Any]:
        """Swift's field order (`retired` third)."""
        result: dict[str, Any] = {}
        for key in ("error", "position", "retired", "expression", "convertible", "match", "rows", "summary", "count",
                    "byKind", "items"):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        return result


@dataclass
class SuggestionList:
    values: list[str] = field(default_factory=list)


def _info(rule_field: RuleField) -> RuleFieldInfo:
    return RuleFieldInfo(key=rule_field.key, label=rule_field.label, kind=rule_field.kind.value,
                         keyword=rule_field.keyword, unit=rule_field.unit,
                         operators=[[op, label] for op, label in RuleField.operators.get(rule_field.kind, [])])


def add_rule_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addRuleRoutes(_:services:)`. Uses `services.db`."""
    db = services.db

    def fields(_: Request) -> RuleFieldList:
        return RuleFieldList(fields=[_info(rule_field) for rule_field in RuleField.all],
                             itemTypes=[["movie", "Movies"], ["show", "Shows"], ["episode", "Episodes"],
                                        ["video", "Videos"]],
                             retired=[_info(rule_field) for rule_field in RuleField.retired])

    def suggestions(request: Request) -> SuggestionList:
        key = request.query.get("field")
        if key is None or key not in RuleField.byKey:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Unknown field.")
        query = request.query.get("q") or ""
        return SuggestionList(values=RuleIndex.load(db).suggestions(key, query=query))

    def preview(request: Request) -> RulePreview:
        body = request.decode(RulePreviewRequest)
        types = body.types if body.types is not None else list(RuleItemType.channelDefault)
        limit = min(200, body.limit if body.limit is not None else 24)
        return rule_preview(body.rule, types, limit, RuleIndex.load(db))

    api.get("rules/fields", fields)
    api.get("rules/suggestions", suggestions)
    api.post("rules/preview", preview)


def rule_preview(rule: SmartRule, types: list[RuleItemType], limit: int, index: RuleIndex) -> RulePreview:
    from primetime.collections.collection_store import CollectionStore

    preview = RulePreview(error=None, position=None, expression=RuleExpression.expression(rule), convertible=True,
                          match=None, rows=None, summary=RuleExpression.summary(rule), count=0, byKind={}, items=[])
    preview.retired = RuleExpression.uses_retired_terms(rule)
    node: RuleNode | None
    try:
        node = RuleExpression.node(rule)
    except RuleSyntaxError as error:
        preview.error = error.message
        preview.position = error.position
        preview.convertible = False
        return preview
    if rule.has_expression:
        preview.expression = rule.expr or ""
        rows = RuleExpression.rows(node) if node is not None else None
        if rows is not None:
            preview.match, preview.rows = rows
        else:
            preview.convertible = False
    matches = index.evaluate(node, types)
    preview.count = len(matches)
    for item in matches:
        kind = "show" if item.kind == "series" else item.kind
        preview.byKind[kind] = preview.byKind.get(kind, 0) + 1
    if limit < 0:
        # SWIFT-PARITY: Swift's `prefix(_:)` traps on a negative length, which stops the server; here it is a 500.
        raise ValueError("Can't take a prefix of negative length from a collection")
    items = []
    for item in matches[:limit]:
        episodes = index.episodes_by_series.get(item.id, [])
        if item.kind == "episode":
            subtitle = CollectionStore.display_title(item) + " · " + CollectionStore.play_subtitle(item)
        elif item.kind == "series":
            subtitle = f"{len(episodes)} episodes"
        else:
            subtitle = CollectionStore.play_subtitle(item)
        items.append(RuleMatch(kind=CollectionStore.entry_kind(item), id=item.id, title=item.title, subtitle=subtitle,
                               imageURL=f"/api/images/items/{item.id}",
                               playable=bool(episodes) if item.kind == "series" else item.playable))
    preview.items = items
    return preview
