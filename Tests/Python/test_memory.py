"""Python-only: the memory-saving paths (packed sync items, page-by-page library reads, shared values in the rule
index, the summary stored as UTF-8) produce exactly what the straightforward code they replace produced."""
from __future__ import annotations

import dataclasses
import gc
import unittest
import weakref

from primetime.providers.jellyfin_client import JellyfinClient
from primetime.providers.library_provider import (
    ProviderItem,
    ProviderItemKind,
    ProviderLibrary,
    ProviderPerson,
    ProviderStream,
    ProviderUserData,
)
from primetime.rules.rule_engine import RuleIndex
from primetime.rules.smart_rule import RuleRow, RuleValue
from primetime.sync.library_sync import LibrarySync
from primetime.sync.library_writer import LibraryWriter, PackedItem
from primetime.util import release_memory
from support import test_database
from support_library import MOVIES, SHOWS, VIDEOS, FakeProvider, query_items, result, sample_library
from test_sync import personal

def full_item() -> ProviderItem:
    """An item with every field set, including the awkward values: non-ASCII and surrogate-free emoji text, floats,
    zero, False, None inside nested values, a large integer and an empty list."""
    return ProviderItem(
        id="e9", kind=ProviderItemKind.episode, title="Café “Night” \U0001f319", sort_title="cafe night",
        path="/media/Shows/Café/S01/E01.mkv", overview="It’s late.\nVery late.", year=2001,
        premiere_date="2001-02-03T00:00:00.0000000Z", official_rating="TV-14", community_rating=7.25,
        critic_rating=0.0, series_id="s1", season_id="se1", season_number=0, episode_number=12,
        runtime_ticks=26_000_000_000, file_size=2**40 + 7, container="mkv",
        streams=[ProviderStream(type="Video", codec="hevc", codecTag="hvc1", profile="Main 10", width=3840,
                                height=2160, bitRate=40_000_000, isDefault=True),
                 ProviderStream(type="Audio", codec="eac3", language="eng", title="Surround 5.1", channels=6,
                                channelLayout="5.1", isDefault=False),
                 ProviderStream(type="Subtitle", codec="subrip", language="fre")],
        people=[ProviderPerson(name="Ann Example", role="Self", type="Actor"),
                ProviderPerson(name="Böb", type="Director")],
        genres=["Drama", "Comedy"], tags=[], studios=["Net"], provider_ids={"Tvdb": "1", "Imdb": "tt2"},
        image_tag="abc", date_added="2020-01-01T00:00:00.0000000Z",
        user_data=ProviderUserData(played=True, favorite=False, play_count=3, position_ticks=0,
                                   last_played="2024-05-06T07:08:09.0000000Z"))


def with_episode(provider: FakeProvider, episode: ProviderItem) -> None:
    """Adds `episode` to the sample library's Shows."""
    libraries = provider.libraries()
    items = {library.id: provider.items_in(library) for library in libraries}
    items[SHOWS.id].append(episode)
    provider.set(libraries=libraries, items=items, collections=provider.collections())


def rows(db, table: str) -> list[tuple]:
    return db.query_values(f"SELECT * FROM {table} ORDER BY rowid")


class PackedItemTests(unittest.TestCase):
    def test_unpack_returns_an_equal_item(self) -> None:
        for item in [full_item(), ProviderItem(id="s1", kind=ProviderItemKind.series, title="Lost")]:
            unpacked = PackedItem(item).unpack()
            self.assertEqual(unpacked, item)
            self.assertEqual((PackedItem(item).id, PackedItem(item).kind), (item.id, item.kind))
            # Field types survive too (an int is not turned into a float or a bool into an int).
            for field in dataclasses.fields(ProviderItem):
                self.assertIs(type(getattr(unpacked, field.name)), type(getattr(item, field.name)), field.name)
            for before, after in zip(item.streams, unpacked.streams):
                for field in dataclasses.fields(ProviderStream):
                    self.assertIs(type(getattr(after, field.name)), type(getattr(before, field.name)), field.name)

    def test_writing_packed_items_matches_writing_provider_items(self) -> None:
        provider = FakeProvider()
        sample_library(provider)
        with_episode(provider, full_item())
        libraries = [library for library in provider.libraries() if LibraryWriter.is_supported(library)]
        written, summaries = [], []
        for pack in (False, True):
            db = test_database()
            writer = LibraryWriter(db, "stamp")
            fetched = [(library, [PackedItem(item) if pack else item for item in provider.items_in(library)])
                       for library in libraries]
            db.transaction(lambda writer=writer, fetched=fetched: writer.write_full(fetched, provider.collections()))
            written.append({table: rows(db, table) for table in
                            ("libraries", "items", "video_groups", "provider_collections",
                             "provider_collection_items")})
            summaries.append(writer.summary)
        self.assertEqual(written[0], written[1])
        self.assertEqual(summaries[0], summaries[1])
        self.assertTrue(written[1]["items"])

    def test_full_sync_reads_libraries_through_the_page_iterator(self) -> None:
        provider = FakeProvider()
        sample_library(provider)
        read: list[str] = []
        original = provider.iter_items_in

        def iter_items_in(library: ProviderLibrary):
            read.append(library.id)
            return original(library)

        provider.iter_items_in = iter_items_in  # type: ignore[method-assign]
        db = test_database()
        LibrarySync(db, provider).run_full("test")
        self.assertEqual(read, [MOVIES.id, SHOWS.id, VIDEOS.id])
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM items WHERE missing = 0")[0].int("n"), 9)


class JellyfinPageTests(unittest.TestCase):
    def test_items_are_yielded_page_by_page_with_the_same_requests(self) -> None:
        requests: list[tuple[str, str]] = []
        total = 120

        def transport(request):
            query = dict(query_items(request))
            start, limit = int(query["startIndex"]), int(query["limit"])
            requests.append((query["startIndex"], query["limit"]))
            items = ",".join(f'{{"Id":"m{n}","Name":"Film {n}","Type":"Movie"}}'
                             for n in range(start, min(start + limit, total)))
            return result(200, f'{{"Items":[{items}],"TotalRecordCount":{total}}}')

        provider = JellyfinClient(personal(), transport)
        library = ProviderLibrary(id="m", name="Movies", kind="movies", locations=[])
        iterator = provider.iter_items_in(library)
        self.assertEqual(next(iterator).id, "m0")
        self.assertEqual(requests, [("0", "50")])  # Only the first page has been read.
        self.assertEqual([item.id for item in iterator], [f"m{n}" for n in range(1, total)])
        self.assertEqual(requests, [("0", "50"), ("50", "50"), ("100", "50")])
        requests.clear()
        self.assertEqual([item.id for item in provider.items_in(library)], [f"m{n}" for n in range(total)])
        self.assertEqual(requests, [("0", "50"), ("50", "50"), ("100", "50")])

    def test_unsupported_library_kinds_yield_nothing(self) -> None:
        provider = JellyfinClient(personal(), lambda _: self.fail("no request expected"))
        library = ProviderLibrary(id="b", name="Books", kind="books", locations=[])
        self.assertEqual(list(provider.iter_items_in(library)), [])
        self.assertEqual(provider.items_in(library), [])


class RuleIndexSharingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        episode = full_item()
        episode.path = "/media/Shows/Lost/S01/Lost S01E02.mp4"
        episode.container = "mp4"
        episode.overview = "A “quoted” summary \U0001f319"
        with_episode(provider, episode)
        LibrarySync(self.db, provider).run_full("test")

    def test_non_ascii_summaries_read_back_and_match_rules(self) -> None:
        index = RuleIndex.load_fresh(self.db)
        stored = {row.int("id"): row.string("overview") for row in self.db.query("SELECT id, overview FROM items")}
        self.assertTrue(any(type(item.overview) is bytes for item in index.items))
        for item in index.items:
            self.assertIs(type(item.summary_text), str)
            if item.kind != "episode" or stored[item.id] is not None:
                self.assertEqual(item.summary_text, stored[item.id] or "")
        row = RuleRow(field="summary", op="contains", value=RuleValue.of_text("\u201cquoted\u201d"))
        matched = [item.title for item in index.items if index._test_row(item, row, 0)]
        self.assertEqual(matched, ["Café “Night” \U0001f319"])

    def test_shared_lists_and_strings_hold_the_same_values(self) -> None:
        index = RuleIndex.load_fresh(self.db)
        episodes = [item for item in index.items if item.kind == "episode"]
        self.assertEqual(len(episodes), 2)
        # Equal values are one object (the index is read-only), unequal ones stay separate.
        self.assertIs(episodes[0].series_title, episodes[1].series_title)
        self.assertIs(episodes[0].library, episodes[1].library)
        empty = [value for item in index.items for value in (item.labels, item.writers) if not value]
        self.assertTrue(all(value is empty[0] for value in empty))
        self.assertEqual(episodes[1].cast, ["Ann Example"])
        self.assertEqual(episodes[1].directors, ["Böb"])
        self.assertEqual(episodes[1].audio_languages, ["eng", "English"])
        self.assertEqual(episodes[1].subtitle_languages, ["fre", "French"])
        self.assertEqual(episodes[1].genres, ["Drama", "Comedy"])


class ReleaseMemoryTests(unittest.TestCase):
    def test_release_memory_collects_cycles(self) -> None:
        class Node:
            pass

        node = Node()
        node.self = node  # type: ignore[attr-defined]
        alive = weakref.ref(node)
        gc.disable()
        try:
            del node
            self.assertIsNotNone(alive())
            release_memory()
            self.assertIsNone(alive())
        finally:
            gc.enable()


if __name__ == "__main__":
    unittest.main()
