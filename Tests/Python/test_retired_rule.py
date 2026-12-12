"""Port of `RetiredRuleTests.swift`: retired Watched / Unwatched filters and the Date Watched sort.

The Python server never runs the upgrade capture itself (it refuses schema 1–11), so the upgrade tests put a
migrated database back into the state migration 11 leaves (the `retiredRuleCapture` marker, no results) and call
`RetiredRules.capture_if_pending` the way Swift's `migrate()` does. Channel routes belong to the channels area and
are not ported yet; the channel steps call the store and playout methods those routes use.
"""
from __future__ import annotations

import json
import unittest
from zoneinfo import ZoneInfo

from primetime import swiftjson
from primetime.rules.rule_expression import RuleExpression, RuleSyntaxError
from primetime.rules.smart_rule import Match, RuleField, RuleItemType, RuleRow, RuleValue, SmartRule
from primetime.util import iso_now
from support import RunningServer
from support_rules import CHANNELS, CORE, INDEX, Services, item_id, requires, router_for, sample_database

PLAYOUT = ("primetime.programming.playout_service",)


def capture_pending(db) -> None:
    """What migration 11 leaves behind for `RetiredRules.capture_if_pending` (Swift `rewindToBeforeRetirement`
    followed by `migrate()`)."""
    db.run("DELETE FROM retired_rule_results")
    db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('retiredRuleCapture', 'pending')")


def rule_json(rule: SmartRule) -> str:
    return swiftjson.encode(rule, sorted_keys=True)


def airings(db, channel: int, start: int) -> list[str]:
    return [f"{row.int('id')}:{row.int('start')}:{row.int('end')}:{row.int('item_id') or 0}" for row in
            db.query("SELECT id, start, end, item_id FROM airings WHERE channel_id = ? AND end > ? ORDER BY start",
                     channel, start)]


class Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


def playout_services(db):
    from primetime.programming.playout_service import PlayoutService
    from primetime.programming.schedule_day import Calendar

    clock = Clock(1_800_000_000 + 600)
    calendar = Calendar(ZoneInfo("America/New_York"))
    return Services(db, playout=PlayoutService(db, calendar=calendar, now=clock)), clock, calendar


class RetiredTermTests(unittest.TestCase):
    def test_retired_watch_terms_are_rejected_for_new_rules_including_nested_and_rows(self):
        for text, position in [("WATCHED", 1), ("MOVIE AND UNWATCHED", 11),
                               ('GENRE "A" AND NOT (YEAR "1990" OR UNPLAYED)', 35), ("(PLAYED)", 2)]:
            with self.assertRaises(RuleSyntaxError, msg=text) as caught:
                RuleExpression.parse(text)
            self.assertEqual(caught.exception.position, position, text)
            self.assertIn("was removed", caught.exception.message)
        # Saved rules are still read for the upgrade, and quoted text is just text.
        nested = SmartRule(expr='GENRE "A" AND NOT (YEAR "1990" OR UNWATCHED)')
        self.assertTrue(RuleExpression.uses_retired_terms(nested))
        self.assertFalse(RuleExpression.uses_retired_terms(SmartRule(expr='TITLE "Watched" OR GENRE "Unwatched"')))
        self.assertIsNotNone(RuleExpression.node(nested, allow_retired=True))
        with self.assertRaises(RuleSyntaxError):
            RuleExpression.node(nested)

        rows = SmartRule(rows=[RuleRow("genre", "any", RuleValue.of_list(["A"])),
                               RuleRow("watched", "isNot", RuleValue.of_bool(True))])
        self.assertTrue(RuleExpression.uses_retired_terms(rows))
        with self.assertRaises(RuleSyntaxError):
            RuleExpression.node(rows)
        # Summaries and Advanced Mode text still describe the saved rule.
        self.assertEqual(RuleExpression.summary(rows), "Genre is A · Unwatched")
        self.assertEqual(RuleExpression.expression(rows), 'GENRE "A" AND UNWATCHED')
        self.assertFalse(any(field.key == "watched" for field in RuleField.all))
        self.assertEqual([field.key for field in RuleField.retired], ["watched"])
        self.assertNotIn("WATCHED", RuleField.keywords)
        self.assertNotIn("UNPLAYED", RuleField.keywords)

    def test_status_messages(self):
        from primetime.rules.retired_rules import LegacyResult, LegacySnapshot, RetiredRules, RetiredSettingsStatus

        retained = RetiredSettingsStatus(LegacyResult(reasons=[RetiredRules.watchedFilter, RetiredRules.dateWatchedSort],
                                                      snapshot=LegacySnapshot(itemIDs=[3, 1]), captured_at="t"))
        self.assertEqual((retained.state, retained.itemCount, retained.capturedAt), ("retained", 2, "t"))
        self.assertEqual(retained.message, "The Watched filter and the Date Watched sort was removed. PrimeTime keeps "
                                           "the order it last resolved to until you choose a replacement.")
        repair = RetiredSettingsStatus(LegacyResult(reasons=[RetiredRules.dateWatchedSort], snapshot=None,
                                                    captured_at=None))
        self.assertEqual((repair.state, repair.itemCount), ("needsRepair", None))
        self.assertEqual(repair.message, "The Date Watched sort was removed and no earlier result was saved. Choose a "
                                         "replacement; scheduled airings stay as they are until then.")
        self.assertEqual(json.loads(swiftjson.encode(repair)), {
            "reasons": ["dateWatchedSort"], "state": "needsRepair", "message": repair.message})


@requires(*CORE)
class FingerprintTests(unittest.TestCase):
    """Canonical JSON and hashes printed by Swift's `JSONEncoder(.sortedKeys)` and `stableHash` (swiftc probe)."""

    def test_fingerprints_match_swift(self):
        from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionSort
        from primetime.programming.program_list import EntryKind
        from primetime.rules.retired_rules import RetiredRules, _CollectionKey, _RuleKey

        rule = SmartRule(expr='VIDEO AND NOT (FOLDER "Extras" OR UNWATCHED)')
        self.assertEqual(RetiredRules.canonical(_RuleKey(rule=rule, types=[RuleItemType.video])),
                         '{"rule":{"expr":"VIDEO AND NOT (FOLDER \\"Extras\\" OR UNWATCHED)","match":"all","rows":[]},'
                         '"types":["video"]}')
        self.assertEqual(RetiredRules.fingerprint(rule, [RuleItemType.video]), "3bcbeeaa5e24a8c")  # no zero padding
        rows = SmartRule(rows=[RuleRow("watched", "is", RuleValue.of_bool(True)),
                               RuleRow("score", ">=", RuleValue.of_number(7.5)),
                               RuleRow("title", "contains", RuleValue.of_text('Café "x" /é'))])
        self.assertEqual(RetiredRules.canonical(_RuleKey(rule=rows, types=list(RuleItemType.channelDefault))),
                         '{"rule":{"match":"all","rows":[{"field":"watched","op":"is","value":true},{"field":"score",'
                         '"op":">=","value":7.5},{"field":"title","op":"contains","value":"Café \\"x\\" \\/é"}]},'
                         '"types":["movie","show","episode","video"]}')
        self.assertEqual(RetiredRules.fingerprint(rows, None), "8f36cd7dd7b98c91")

        shelf = CollectionDraft(title="Ignored", entries=[CollectionEntry(EntryKind.movie, 1),
                                                          CollectionEntry(EntryKind.videoGroup, 9)],
                                sortBy=CollectionSort.watched, playback="order", imageURL="http://x/y.png")
        self.assertEqual(RetiredRules.canonical(_CollectionKey(entries=shelf.entries, rule=None, ruleTypes=shelf.ruleTypes,
                                                               sortBy="watched", direction="forward")),
                         '{"direction":"forward","entries":[{"kind":"movie","refID":1},{"kind":"videoGroup","refID":9}],'
                         '"ruleTypes":["movie","show"],"sortBy":"watched"}')
        self.assertEqual(RetiredRules.fingerprint(collection=shelf), "3a157dd2d5a333c0")
        smart = CollectionDraft(title="Crime", rule=SmartRule(match=Match.any, rows=[
            RuleRow("genre", "any", RuleValue.of_list(["Crime", "Ünï"]))]),
            ruleTypes=[RuleItemType.movie, RuleItemType.episode], sortBy=CollectionSort.alpha, direction="reverse")
        self.assertEqual(RetiredRules.fingerprint(collection=smart), "c6649cba6a1dfb1d")


@requires(*CORE, *INDEX, *CHANNELS)
class NewSaveTests(unittest.TestCase):
    def test_new_saves_refuse_retired_filters_and_date_watched_sort(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore, ChannelValidationError
        from primetime.programming.program_list import ChannelEntry, EntryKind

        db = sample_database()
        heat = item_id(db, "m1")
        server = RunningServer(self, router_for(Services(db)))
        fields = server.request("GET", "/api/rules/fields").json()
        self.assertFalse(any(field["key"] == "watched" for field in fields["fields"]))
        self.assertEqual([field["key"] for field in fields["retired"]], ["watched"])

        response = server.request("POST", "/api/collections", json.dumps(
            {"title": "Unseen", "rule": {"expr": "MOVIE AND UNWATCHED"}}))
        self.assertEqual(response.status, 400)
        response = server.request("POST", "/api/collections", json.dumps(
            {"title": "Unseen", "entries": [{"kind": "movie", "refID": heat}], "sortBy": "watched"}))
        self.assertEqual(response.status, 400)
        self.assertIn("Date Watched", response.text)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM collections")[0].int("n"), 0)

        # POST /api/channels validates with the channel store.
        rule = SmartRule(rows=[RuleRow("watched", "is", RuleValue.of_bool(True))])
        with self.assertRaises(ChannelValidationError):
            ChannelStore(db).create(ChannelDraft(name="Seen", entries=[ChannelEntry(EntryKind.rule, 0, rule=rule)]),
                                    now=iso_now())

        # Previews flag the rule and match nothing.
        preview = server.request("POST", "/api/rules/preview", json.dumps({
            "rule": {"match": "any", "rows": [{"field": "genre", "op": "any", "value": ["Crime"]},
                                              {"field": "watched", "op": "is", "value": True}]},
            "types": ["movie"], "limit": None})).json()
        self.assertTrue(preview["retired"])
        self.assertIsNotNone(preview.get("error"))
        self.assertEqual(preview["count"], 0)
        self.assertEqual(preview["expression"], 'GENRE "Crime" OR WATCHED')


@requires(*CORE, *INDEX, *CHANNELS, *PLAYOUT)
class UpgradeTests(unittest.TestCase):
    def test_upgrade_keeps_last_resolved_order_through_sync_restart_and_unrelated_edits(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionSort, \
            CollectionStore
        from primetime.programming.playout_service import PlayoutService
        from primetime.programming.program_list import ChannelEntry, EntryKind
        from primetime.rules.retired_rules import RetiredRules
        from primetime.rules.rule_engine import RuleIndex

        db = sample_database()
        services, clock, calendar = playout_services(db)
        heat, root, two, ten, one = (item_id(db, pid) for pid in ("m1", "vr", "v2", "v10", "v1"))

        # A tester's schema-10 install with a Date Watched collection and a channel rule that nests UNWATCHED.
        capture_pending(db)
        collections = CollectionStore(db)
        collection = collections.create(CollectionDraft(title="Recently watched", entries=[
            CollectionEntry(EntryKind.movie, heat), CollectionEntry(EntryKind.video, root),
            CollectionEntry(EntryKind.video, two)], sortBy=CollectionSort.alpha), now=iso_now())
        db.run("UPDATE collections SET sort_by = 'watched' WHERE id = ?", collection)
        legacy_rule = SmartRule(expr='VIDEO AND NOT (FOLDER "Extras" OR UNWATCHED)')
        channels = ChannelStore(db)
        channel = channels.create(ChannelDraft(name="Rewatch", entries=[
            ChannelEntry(EntryKind.rule, 0, rule=SmartRule(expr="VIDEO"), ruleTypes=[RuleItemType.video]),
            ChannelEntry(EntryKind.primeCollection, collection)]), now=iso_now())
        db.run("UPDATE channel_entries SET rule = ? WHERE channel_id = ? AND kind = 'rule'", rule_json(legacy_rule),
               channel)
        db.run("UPDATE items SET played = 1 WHERE id IN (?, ?, ?)", ten, two, one)
        db.run("UPDATE items SET last_played = '2026-11-30T20:00:00Z' WHERE id = ?", root)
        db.run("UPDATE items SET last_played = '2026-11-01T20:00:00Z' WHERE id = ?", heat)

        RetiredRules.capture_if_pending(db)
        self.assertEqual(db.query("SELECT value FROM settings WHERE key = 'retiredRuleCapture'"), [])
        captured = db.query("SELECT scope, captured_at, original, result FROM retired_rule_results ORDER BY scope")
        self.assertEqual([row.string("scope") for row in captured], ["collection", "rule"])
        self.assertIn('"sortBy":"watched"', captured[0].string("original"))
        self.assertEqual(json.loads(captured[1].string("original")),
                         {"rule": json.loads(rule_json(legacy_rule)), "ruleTypes": ["video"]})

        # Date Watched kept its order, newest first; the rule kept its watched, non-Extras videos.
        saved_draft = collections.draft(collection)
        self.assertEqual(saved_draft.legacy.snapshot.itemIDs, [root, heat, two])
        rule_entry = channels.entries(channel)[0]
        self.assertEqual(sorted(RetiredRules.rule_entry(rule_entry, db).snapshot.itemIDs), sorted([two, ten]))

        services.playout.rebuild(channel)
        now = int(clock.now)
        before = airings(db, channel, now)
        program_hash = db.query("SELECT program_hash FROM channels WHERE id = ?", channel)[0].string("program_hash")
        self.assertTrue(before)

        # A full sync replaces the watch data (Swift runs `sync.runFull`); the saved order doesn't move.
        db.run("UPDATE items SET played = 0, last_played = NULL")
        self.assertEqual(collections.draft(collection).legacy.snapshot.itemIDs, [root, heat, two])
        index = RuleIndex.load(db)
        self.assertEqual(collections.play(collections.draft(collection), index=index).item_ids, [root, heat, two])

        # Restart: migrations again and a new playout service. Nothing is recaptured or rebuilt.
        db.migrate()
        RetiredRules.capture_if_pending(db)
        self.assertEqual([row.string("captured_at") for row in
                          db.query("SELECT captured_at FROM retired_rule_results ORDER BY scope")],
                         [row.string("captured_at") for row in captured])
        PlayoutService(db, calendar=calendar, now=clock).refresh_all()
        self.assertEqual(airings(db, channel, now), before)
        self.assertEqual(db.query("SELECT program_hash FROM channels WHERE id = ?", channel)[0].string("program_hash"),
                         program_hash)

        server = RunningServer(self, router_for(services))
        # Readback flags.
        detail = server.request("GET", f"/api/collections/{collection}").json()
        self.assertEqual(detail["retired"]["state"], "retained")
        self.assertEqual(detail["retired"]["reasons"], [RetiredRules.dateWatchedSort])
        self.assertEqual(detail["summary"]["repair"], "retained")
        self.assertEqual([row["itemID"] for row in detail["plays"]], [root, heat, two])
        self.assertEqual(detail["draft"]["sortBy"], "watched")  # the original configuration is unchanged
        self.assertEqual(detail["sortError"], detail["retired"]["message"])
        self.assertIsNone(detail.get("ruleError"))
        infos = [channels.describe(entry) for entry in channels.entries(channel)]
        self.assertEqual([info.retired.state for info in infos], ["retained", "retained"])
        self.assertEqual(infos[0].playableCount, 2)
        self.assertIn("Watched filter", infos[0].ruleError)
        self.assertIsNone(infos[1].ruleError)

        # An unchanged retired channel rule can be saved with other edits; a new one can't (PUT /api/channels/:id).
        from primetime.channels.channel_store import ChannelValidationError
        channel_draft = channels.draft(channel)
        channel_draft.name = "Rewatch Classics"
        services.playout.save_channel(channel, channel_draft, updated_at=iso_now())
        self.assertEqual(airings(db, channel, now), before)
        channel_draft.entries[0].rule = SmartRule(expr="VIDEO AND WATCHED")
        with self.assertRaises(ChannelValidationError):
            services.playout.save_channel(channel, channel_draft, updated_at=iso_now())

        # Renaming keeps the saved order; changing the items or order while the retired sort stays is refused.
        draft = json.loads(swiftjson.encode(saved_draft))
        self.assertNotIn("legacy", draft)
        draft["title"] = "Recently watched (old)"
        response = server.request("PUT", f"/api/collections/{collection}", json.dumps(draft))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["retired"]["state"], "retained")
        changed = dict(draft, entries=draft["entries"][:-1])
        response = server.request("PUT", f"/api/collections/{collection}", json.dumps(changed))
        self.assertEqual(response.status, 400)
        self.assertIn("only its name, artwork and playback settings can change", response.text)

        # A supported replacement clears the flag and the saved result.
        draft["sortBy"] = "added"
        response = server.request("PUT", f"/api/collections/{collection}", json.dumps(draft))
        self.assertEqual(response.status, 200)
        self.assertIsNone(response.json().get("retired"))
        self.assertEqual(db.query("SELECT key FROM retired_rule_results WHERE scope = 'collection'"), [])

    def test_retired_settings_without_a_saved_result_need_repair_and_keep_committed_airings(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionStore
        from primetime.programming.playout_builder import PlayoutBuilder
        from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramList
        from primetime.rules.retired_rules import RetiredRules
        from primetime.rules.rule_engine import RuleIndex

        db = sample_database()
        services, clock, _ = playout_services(db)
        playout = services.playout
        heat, root = item_id(db, "m1"), item_id(db, "vr")
        channels, collections = ChannelStore(db), CollectionStore(db)

        # Unknown personal data at the upgrade captures nothing.
        capture_pending(db)
        collection = collections.create(CollectionDraft(title="Watched recently", entries=[
            CollectionEntry(EntryKind.movie, heat), CollectionEntry(EntryKind.video, root)]), now=iso_now())
        db.run("UPDATE collections SET sort_by = 'watched' WHERE id = ?", collection)
        db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('jellyfinPersonalDataScope', 'none')")
        RetiredRules.capture_if_pending(db)
        row = db.query("SELECT result FROM retired_rule_results WHERE scope = 'collection'")[0]
        self.assertIsNone(row.string("result"))
        legacy = collections.draft(collection).legacy
        self.assertEqual(legacy.reasons, [RetiredRules.dateWatchedSort])
        self.assertIsNone(legacy.snapshot)
        self.assertIsNotNone(legacy.captured_at)
        self.assertEqual(collections.play(collections.draft(collection), index=RuleIndex.load(db)).item_ids, [])

        # A channel with committed airings whose rule turns out to be retired, with nothing saved for it.
        rule = SmartRule(rows=[RuleRow("folder", "any", RuleValue.of_list(["Course"]))])
        channel = channels.create(ChannelDraft(name="Lectures", entries=[
            ChannelEntry(EntryKind.rule, 0, rule=rule, ruleTypes=[RuleItemType.video])]), now=iso_now())
        playout.rebuild(channel)
        now = int(clock.now)
        before = airings(db, channel, now)
        self.assertTrue(before)
        partial = SmartRule(expr='FOLDER "Course" AND UNWATCHED')
        db.run("UPDATE channel_entries SET rule = ? WHERE channel_id = ?", rule_json(partial), channel)

        # FOLDER "Course" alone would match three videos; the retired rule is never evaluated in part.
        entries = channels.entries(channel)
        self.assertEqual(ProgramList.expand(entries, db), [])
        playout.refresh(channel)
        playout.rebuild(channel)
        playout.refresh_all()
        clock.now += 86_400
        playout.refresh(channel)
        self.assertEqual(airings(db, channel, now), before)

        info = channels.describe(entries[0])
        self.assertEqual(info.retired.state, "needsRepair")
        self.assertEqual(info.retired.reasons, [RetiredRules.watchedFilter])
        self.assertIn("Choose a replacement", info.retired.message)
        self.assertEqual(collections.detail(collection, RuleIndex.load(db)).retired.state, "needsRepair")

        # Saving the channel unchanged keeps the airings; a supported replacement rebuilds after the current airing.
        saved = channels.draft(channel)
        playout.save_channel(channel, saved, updated_at=iso_now())
        self.assertEqual(airings(db, channel, now), before)
        repaired = channels.draft(channel)
        repaired.entries = [ChannelEntry(EntryKind.rule, 0, rule=rule, ruleTypes=[RuleItemType.video])]
        playout.save_channel(channel, repaired, updated_at=iso_now())
        playout.refresh(channel)
        horizon = db.query("SELECT MAX(end) AS e FROM airings WHERE channel_id = ?", channel)[0].int("e") or 0
        self.assertGreaterEqual(horizon, int(clock.now) + PlayoutBuilder.horizon)
        self.assertIsNone(channels.describe(channels.entries(channel)[0]).retired)


if __name__ == "__main__":
    unittest.main()
