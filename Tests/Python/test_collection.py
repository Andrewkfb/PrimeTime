"""Port of `CollectionTests.swift` (collection, rule-entry and Jellyfin-collection cases), the collection cases of
`M9Tests.swift` (publishing, nested video groups) and of `HardeningTests.swift` (collection images).

Channel routes belong to the channels area and are not ported yet; the channel steps call `ChannelStore`, which is
what those routes use. Publishing runs against `StubProvider` (the Jellyfin mirror transport itself is tested in
`test_jellyfin_client.py`).
"""
from __future__ import annotations

import json
import os
import threading
import unittest

from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionStore
from primetime.rules.smart_rule import RuleItemType, SmartRule
from primetime.util import iso_now
from support import RunningServer, scratch, test_database
from support_rules import (
    CHANNELS,
    CORE,
    INDEX,
    Services,
    StubProvider,
    item_id,
    requires,
    router_for,
    sample_database,
)

PLAYOUT = ("primetime.programming.playout_builder", "primetime.programming.schedule_day")
HIERARCHY = ("primetime.sync.video_hierarchy",)


def group_id(db, name: str) -> int:
    return db.query("SELECT id FROM video_groups WHERE name = ?", name)[0].int("id")


@requires(*CORE, *INDEX, *CHANNELS)
class CollectionRouteTests(unittest.TestCase):
    def setUp(self):
        self.db = sample_database()
        self.services = Services(self.db, provider=StubProvider())
        self.server = RunningServer(self, router_for(self.services))

    def post(self, path: str, body) -> object:
        return self.server.request("POST", path, json.dumps(body))

    @requires(*PLAYOUT)
    def test_collections_resolve_sort_and_play(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.core.channels import OrderMode
        from primetime.programming.playout_builder import PlayoutBuilder
        from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramList
        from primetime.programming.schedule_day import Calendar

        db = self.db
        heat, alien, lost, pilot = (item_id(db, pid) for pid in ("m1", "m2", "s1", "e1"))
        course = group_id(db, "Course")

        # Hand-picked show and video group (live entries) plus a rule for every movie, sorted by hand.
        draft = {"title": "Mixed Bag",
                 "entries": [{"kind": "series", "refID": lost}, {"kind": "videoGroup", "refID": course},
                             {"kind": "episode", "refID": pilot}],
                 "rule": {"rows": [{"field": "category", "op": "any", "value": ["Movie"]}]},
                 "ruleTypes": ["movie"]}
        response = self.post("/api/collections", draft)
        self.assertEqual(response.status, 200)
        detail = response.json()
        collection = detail["id"]
        self.assertEqual(detail["summary"]["type"], "mixed")
        self.assertTrue(detail["summary"]["smart"])
        # Hand-picked entries keep their order; rule matches follow, A to Z. The episode is listed (it was picked by
        # hand) but plays once, inside its live show.
        self.assertEqual([item["refID"] for item in detail["items"]], [lost, course, pilot, alien, heat])
        self.assertEqual([item["live"] for item in detail["items"]], [True, True, False, False, False])
        self.assertEqual((detail["ruleMatches"], detail["fromRule"], detail["skipped"]), (2, 1, 1))  # Alien is skipped
        self.assertEqual(len(detail["plays"]), 5)  # Pilot, three course videos, Heat
        self.assertEqual(detail["live"], ["Lost", "Course"])

        # Sorted by duration, reversed: item by item, longest first.
        draft.update(sortBy="duration", direction="reverse")
        preview = self.post("/api/collections/preview", {"id": collection, "draft": draft}).json()
        self.assertGreaterEqual(preview["plays"][0]["seconds"], preview["plays"][-1]["seconds"])
        self.assertEqual(preview["id"], collection)

        # A bad rule is refused with its position.
        draft["rule"] = {"expr": 'GENRE "Crime" AND'}
        response = self.server.request("PUT", f"/api/collections/{collection}", json.dumps(draft))
        self.assertEqual(response.status, 400)
        self.assertIn("character 18", response.text)

        # On a channel, followed in its own order, the collection is one block: Random keeps it together.
        channels = ChannelStore(db)
        channel_id = channels.create(ChannelDraft(name="Shuffle", orderMode=OrderMode.random, entries=[
            ChannelEntry(EntryKind.primeCollection, collection), ChannelEntry(EntryKind.movie, heat)]), now=iso_now())
        channel = channels.detail(channel_id, "2026-10-20")
        self.assertTrue(channel.followCollectionOrder)
        self.assertTrue(channel.entries[0].subtitle.startswith("PrimeTime collection"))
        followed = ProgramList.expand(channels.entries(channel_id), db)
        self.assertEqual({program.block for program in followed if program.block is not None},
                         {f"collection:{collection}"})
        self.assertEqual(len(followed), 5)  # Heat plays once (inside the block)
        for day in ["2026-10-20", "2026-10-21", "2026-10-22"]:
            builder = PlayoutBuilder(channel_id=channel_id, mode=OrderMode.random, programs=followed,
                                     calendar=Calendar.current())
            self.assertEqual([program.item_id for program in builder.sequence(day)],
                             [program.item_id for program in followed])  # one block: nothing to shuffle against
        mixed = ProgramList.expand([ChannelEntry(EntryKind.primeCollection, collection),
                                    ChannelEntry(EntryKind.video, item_id(db, "vr"))], db, follow_collection_order=True)
        units = ProgramList.play_units(mixed, keep_parts=True)
        self.assertEqual((len(units), len(units[0])), (2, 5))
        loose = ProgramList.expand([ChannelEntry(EntryKind.primeCollection, collection)], db,
                                   follow_collection_order=False)
        self.assertTrue(all(program.block is None for program in loose))

        # Deleting the collection takes it off the channel and rebuilds it.
        response = self.server.request("DELETE", f"/api/collections/{collection}")
        self.assertEqual(response.json(), {"channels": [channel_id]})
        self.assertEqual([entry.kind for entry in channels.entries(channel_id)], [EntryKind.movie])
        self.assertEqual(self.services.playout.rebuilt[-1], [channel_id])
        self.assertEqual(self.server.request("GET", f"/api/collections/{collection}").status, 404)

    def test_rule_entries_and_preview(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore, ChannelValidationError
        from primetime.programming.program_list import ChannelEntry, EntryKind
        from primetime.rules.smart_rule import RuleRow, RuleValue

        preview = self.post("/api/rules/preview", {"rule": {"expr": 'VIDEO AND FOLDER "Course"'}}).json()
        self.assertIsNone(preview.get("error"))
        self.assertEqual((preview["count"], preview["byKind"]), (3, {"video": 3}))
        self.assertTrue(preview["convertible"])
        self.assertEqual((preview["match"], len(preview["rows"])), ("all", 2))
        bad = self.post("/api/rules/preview", {"rule": {"expr": '(GENRE "Crime"'}, "types": ["movie"]}).json()
        self.assertEqual(bad["position"], 15)
        self.assertFalse(bad["convertible"])
        rows = self.post("/api/rules/preview", {"rule": {"match": "any", "rows": [
            {"field": "genre", "op": "any", "value": ["Crime"]}, {"field": "watched", "op": "is", "value": True}]},
            "types": ["movie"]}).json()
        # Watched was retired: the rule is flagged and matches nothing.
        self.assertEqual((rows["expression"], rows["count"], rows["retired"]), ('GENRE "Crime" OR WATCHED', 0, True))
        folders = self.server.request("GET", "/api/rules/suggestions?field=folder").json()["values"]
        self.assertIn("Course/Extras", folders)

        # A channel's own rule: every video in the Course folder, in filename order.
        channels = ChannelStore(self.db)
        rule = SmartRule(rows=[RuleRow("folder", "any", RuleValue.of_list(["Course"]))])
        channel_id = channels.create(ChannelDraft(name="Lectures", entries=[
            ChannelEntry(EntryKind.rule, 0, rule=rule, ruleTypes=[RuleItemType.video])]), now=iso_now())
        entry = channels.detail(channel_id, "2026-10-20").entries[0]
        self.assertEqual((entry.subtitle, entry.playableCount), ("Folder is Course", 3))
        self.assertEqual(channels.entries(channel_id)[0].rule, rule)
        with self.assertRaises(ChannelValidationError):
            channels.create(ChannelDraft(name="Empty rule", entries=[ChannelEntry(EntryKind.rule, 0, rule=SmartRule())]),
                            now=iso_now())

    def test_jellyfin_collections_are_read_only_and_copyable(self):
        db = self.db
        favourites = db.query("SELECT id FROM provider_collections WHERE title = 'Favourites'")[0].int("id")
        listing = self.server.request("GET", "/api/collections").json()
        self.assertEqual([info["title"] for info in listing["jellyfin"]], ["Favourites"])
        self.assertEqual(listing["collections"], [])
        detail = self.server.request("GET", f"/api/jellyfin-collections/{favourites}").json()
        self.assertEqual([item["title"] for item in detail["items"]], ["Heat", "Lost"])
        self.assertTrue(detail["webURL"].startswith("http://fake/web/"))
        copy = self.server.request("POST", f"/api/collections/from-jellyfin/{favourites}").json()
        self.assertEqual(copy["draft"]["title"], "Favourites")
        self.assertEqual([entry["kind"] for entry in copy["draft"]["entries"]], ["movie", "series"])
        self.assertEqual(copy["summary"]["type"], "mixed")
        channel = self.server.request("POST", f"/api/collections/{favourites}/channel", '{"kind":"collection"}').json()
        self.assertEqual([entry["kind"] for entry in channel["entries"]], ["collection"])
        self.assertEqual(channel["channel"]["name"], "Favourites")
        self.assertEqual(self.server.request("GET", "/api/jellyfin-collections/999").status, 404)

    def test_jellyfin_bulk_import_keeps_ordered_snapshots_across_failures_and_concurrent_retries(self):
        db = self.db
        first = db.query("SELECT id FROM provider_collections WHERE provider_id = 'c1'")[0].int("id")
        second = db.insert("INSERT INTO provider_collections (provider_id, title, sort_title) "
                           "VALUES ('c2', 'Favourites', 'favourites')")
        invalid = db.insert("INSERT INTO provider_collections (provider_id, title, sort_title) VALUES ('c3', ?, 'invalid')",
                            "a" * 81)
        heat, alien, lost = (item_id(db, pid) for pid in ("m1", "m2", "s1"))
        db.run("UPDATE items SET missing = 1 WHERE id = ?", alien)
        for position, member in enumerate([lost, alien, heat]):
            db.run("INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (?, ?, ?)", second,
                   position, member)

        def import_ids(ids: list[int]) -> list[dict]:
            response = self.post("/api/collections/from-jellyfin", {"ids": ids})
            self.assertEqual(response.status, 200)
            return response.json()["results"]

        results = import_ids([first, invalid, second, first])
        self.assertEqual([result["jellyfinID"] for result in results], [first, invalid, second])
        self.assertEqual([result["status"] for result in results], ["imported", "failed", "imported"])
        self.assertIn("80 characters", results[1]["message"])
        first_copy, second_copy = results[0]["collectionID"], results[2]["collectionID"]
        self.assertNotEqual(first_copy, second_copy)
        store = CollectionStore(db)
        self.assertEqual([entry.refID for entry in store.draft(first_copy).entries], [heat, lost])
        edited = store.draft(second_copy)
        self.assertEqual([entry.refID for entry in edited.entries], [lost, heat])
        edited.title = "My own order"
        edited.entries.reverse()
        db.transaction(lambda: store.update(second_copy, edited, iso_now()))
        db.run("UPDATE provider_collections SET missing = 1 WHERE id = ?", second)
        self.assertEqual(import_ids([second])[0]["collectionID"], second_copy)
        self.assertEqual([entry.refID for entry in store.draft(second_copy).entries], [heat, lost])
        self.assertEqual(store.draft(second_copy).title, "My own order")

        db.run("UPDATE provider_collections SET title = 'Repaired' WHERE id = ?", invalid)
        outcomes: dict[str, list[dict]] = {}
        threads = [threading.Thread(target=lambda key=key, ids=ids: outcomes.__setitem__(key, import_ids(ids)))
                   for key, ids in (("retry", [first, invalid]), ("concurrent", [invalid]))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        retry, concurrent = outcomes["retry"], outcomes["concurrent"]
        self.assertEqual((retry[0]["status"], retry[0]["collectionID"]), ("skipped", first_copy))
        self.assertEqual([retry[1]["status"], concurrent[0]["status"]].count("imported"), 1)
        self.assertEqual(retry[1]["collectionID"], concurrent[0]["collectionID"])
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM collections")[0].int("n"), 3)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM provider_collection_items WHERE collection_id = ?",
                                  second)[0].int("n"), 3)
        listing = self.server.request("GET", "/api/collections").json()
        self.assertEqual(next(info for info in listing["jellyfin"] if info["id"] == first)["importedCollectionID"],
                         first_copy)

    def test_duplicate_and_image_validation(self):
        heat = item_id(self.db, "m1")
        created = self.post("/api/collections", {"title": "Shelf", "sortName": "shelf",
                                                 "entries": [{"kind": "movie", "refID": heat}]}).json()
        copy = self.post(f"/api/collections/{created['id']}/duplicate", {}).json()
        self.assertEqual((copy["draft"]["title"], copy["draft"]["sortName"]), ("Shelf (copy)", "shelf (copy)"))
        self.assertEqual(self.post("/api/collections/999/duplicate", {}).status, 404)
        path = f"/api/collections/{created['id']}/image"
        self.assertEqual(self.server.request("GET", path).status, 404)
        response = self.server.request("PUT", path, b"GIF89a", {"Content-Type": "image/gif"})
        self.assertEqual(response.status, 415)
        self.assertIn("PNG, JPEG or WebP", response.text)
        self.assertEqual(self.server.request("PUT", path, b"", {"Content-Type": "image/png"}).status, 400)
        self.assertEqual(self.server.request("PUT", "/api/collections/999/image", b"x",
                                             {"Content-Type": "image/png"}).status, 404)
        self.assertEqual(self.post("/api/collections", {"title": " "}).status, 400)


@requires(*CORE, *INDEX, *CHANNELS)
class PublicationTests(unittest.TestCase):
    def test_publications_are_opt_in_report_unsupported_and_keep_imports_separate(self):
        from primetime.collections.collection_publishing import CollectionPublisher
        from primetime.configuration import ConfigurationError

        db = sample_database()
        provider = StubProvider()
        publisher = CollectionPublisher(db, provider)
        store = CollectionStore(db)
        collection = store.create(CollectionDraft(title="Smart shelf", rule=SmartRule(expr="MOVIE OR EPISODE"),
                                                  ruleTypes=[RuleItemType.movie, RuleItemType.episode]), iso_now())
        publisher.refresh_all()
        self.assertEqual((provider.creates, provider.titles), (0, []))
        status = publisher.configure(collection, enabled=True)
        self.assertTrue(status.enabled)
        self.assertIsNotNone(status.lastPublished)
        self.assertIn("1 episode", status.message)
        self.assertEqual(provider.members, {"m1", "m2"})
        self.assertEqual([row.string("provider_id") for row in db.query("SELECT provider_id FROM provider_collections")],
                         ["c1"])
        calls = len(provider.titles)
        publisher.configure(collection, enabled=False)
        publisher.refresh_all()
        self.assertEqual(len(provider.titles), calls)
        publisher.configure(collection, enabled=True)
        provider.server_id = "different-server"
        publisher.refresh(collection)
        self.assertIn("identity changed", publisher.status(collection).message)
        # Arbitrary transport error descriptions must not leak into persisted status.
        other = CollectionPublisher(db, StubProvider(fail_with=ConfigurationError("secret-value")))
        other.refresh(collection)
        self.assertNotIn("secret-value", other.status(collection).message)
        self.assertIn("Publishing failed", other.status(collection).message)

    def test_publication_routes(self):
        db = sample_database()
        services = Services(db, provider=None)
        server = RunningServer(self, router_for(services, publications=True))
        manual = CollectionStore(db).create(CollectionDraft(title="Hand-picked"), iso_now())
        smart = CollectionStore(db).create(CollectionDraft(title="Smart", rule=SmartRule(expr="MOVIE")), iso_now())
        self.assertEqual(server.request("GET", f"/api/collections/{manual}/publication").json(),
                         {"enabled": False, "message": "Not published"})
        self.assertEqual(server.request("GET", "/api/collections/999/publication").status, 404)
        response = server.request("PUT", f"/api/collections/{manual}/publication", '{"enabled":true}')
        self.assertEqual(response.status, 400)
        self.assertIn("Save a Smart Rule", response.text)
        # Without Jellyfin, enabling is refused before anything is written.
        self.assertEqual(server.request("PUT", f"/api/collections/{smart}/publication", '{"enabled":true}').status, 503)
        self.assertEqual(db.query("SELECT * FROM collection_publications"), [])
        stopped = server.request("PUT", f"/api/collections/{smart}/publication", '{"enabled":false}').json()
        self.assertEqual(stopped, {"enabled": False, "message": "Not published"})


@requires(*CORE, *INDEX, *HIERARCHY)
class NestedVideoGroupTests(unittest.TestCase):
    """The collection and rule-index parts of `nestedMigrationPreservesReferencesAndSubtreeScheduling`, on a
    schema-12 database (the Python server refuses schema 7)."""

    def test_subfolders_index_and_play_once(self):
        from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramList
        from primetime.rules.rule_engine import RuleIndex
        from primetime.sync.video_hierarchy import VideoHierarchy

        db = test_database()
        db.run("INSERT INTO libraries (id, provider_id, name, kind, locations) "
               "VALUES (1, 'videos', 'Videos', 'homevideos', '[\"/videos\"]')")
        db.run("INSERT INTO video_groups (id, library_id, name, path, numbered_course, favorite, root_id) "
               "VALUES (42, 1, 'Course', '/videos/Course', 1, 1, 42)")
        for video, name in [(1, "2 Intro.mp4"), (2, "Part_A/10 End.mp4"), (3, "Part_A/3 More.mp4"),
                            (4, "PartXA/4 Other.mp4")]:
            db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, "
                   "relative_path, group_order, runtime_ticks, problems, synced_at) "
                   "VALUES (?, ?, 'video', 1, ?, ?, ?, 42, ?, ?, 600000000, '', 'fixture')",
                   video, f"v{video}", name, name, "/videos/Course/" + name, name, video)
        db.run("INSERT INTO video_groups (id, library_id, name, path, root_id) VALUES (43, 1, 'Loose Videos', '/videos', 43)")
        db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, "
               "relative_path, group_order, runtime_ticks, synced_at) VALUES (5, 'v5', 'video', 1, 'Loose', 'loose', "
               "'/videos/Loose.mp4', 43, 'Loose.mp4', 0, 600000000, 'fixture')")
        store = CollectionStore(db)
        collection = store.create(CollectionDraft(title="Lessons", entries=[CollectionEntry(EntryKind.videoGroup, 42)]),
                                  iso_now())
        db.transaction(lambda: VideoHierarchy.rebuild(db))
        self.assertEqual(store.draft(collection).entries[0].refID, 42)
        sub = db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'")[0].int("id")
        index = RuleIndex.load(db)
        self.assertEqual(index.videos_by_group[43], [5])
        self.assertEqual(index.videos_by_group[sub], [2, 3])
        self.assertEqual([p.item_id for p in ProgramList.expand([ChannelEntry(EntryKind.videoGroup, sub)], db)], [2, 3])
        self.assertEqual([p.item_id for p in ProgramList.expand([ChannelEntry(EntryKind.videoGroup, 42)], db)],
                         [1, 2, 3, 4])
        selected = CollectionDraft(title="Subfolder", entries=[CollectionEntry(EntryKind.videoGroup, sub),
                                                               CollectionEntry(EntryKind.videoGroup, 42)])
        self.assertEqual(set(store.play(selected, index=index).item_ids), {1, 2, 3, 4})


@requires(*CORE, *INDEX, *CHANNELS)
class CollectionImageTests(unittest.TestCase):
    """The collection half of `artworkMutationsRemoveOnlyUnreferencedFilesAndBackupsKeepTheirCopy`."""

    def test_image_mutations_remove_only_unreferenced_files(self):
        root = scratch(self)
        db = test_database()
        collection = db.transaction(lambda: CollectionStore(db).create(CollectionDraft(title="Artwork"), iso_now()))
        server = RunningServer(self, router_for(Services(db, config_directory=root)))
        path, png = f"/api/collections/{collection}/image", bytes([137, 80, 78, 71])

        def current() -> str:
            return db.query("SELECT image_file AS file FROM collections WHERE id = ?", collection)[0].string("file")

        previous = None
        for _ in range(2):
            self.assertEqual(server.request("PUT", path, png, {"Content-Type": "image/png"}).status, 200)
            if previous is not None:
                self.assertFalse(os.path.exists(os.path.join(root, "images", previous)))
            previous = current()
        image = server.request("GET", path)
        self.assertEqual((image.status, image.body, image.header("Content-Type")), (200, png, "image/png"))
        self.assertEqual(server.request("DELETE", path).status, 200)
        self.assertFalse(os.path.exists(os.path.join(root, "images", previous)))
        self.assertEqual(server.request("PUT", path, png, {"Content-Type": "image/png"}).status, 200)
        file = current()
        self.assertEqual(server.request("DELETE", f"/api/collections/{collection}").status, 200)
        self.assertFalse(os.path.exists(os.path.join(root, "images", file)))


class FanartTests(unittest.TestCase):
    def test_fanart_logos_rank_english_and_likes(self):
        from primetime.channels.fanart import FanartClient
        from primetime.providers.jellyfin_client import HTTPResult
        body = (b'{"hdtvlogo":[{"url":"https://assets.fanart.tv/a.png","lang":"de","likes":"9"},'
                b'{"url":"https://assets.fanart.tv/b.png","lang":"en","likes":"2"},'
                b'{"url":"https://assets.fanart.tv/c.png","lang":"en","likes":"5"}]}')
        urls: list[str] = []

        def transport(request):
            urls.append(request.full_url)
            return HTTPResult(status=200, data=body)

        client = FanartClient("test", transport)
        logos = client.logos(movie_tmdb=None, show_tvdb="123", title="Lost")
        self.assertEqual(urls, ["https://webservice.fanart.tv/v3/tv/123?api_key=test"])
        self.assertEqual([logo.url for logo in logos], ["https://assets.fanart.tv/c.png", "https://assets.fanart.tv/b.png"])
        self.assertEqual(client.logos(movie_tmdb=None, show_tvdb=None, title="Nothing"), [])
        self.assertNotIn("test", repr(client))


if __name__ == "__main__":
    unittest.main()
