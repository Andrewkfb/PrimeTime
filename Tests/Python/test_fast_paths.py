"""Python-only: the performance fast paths (guide rows as tuples, XMLTV escaping and times, per-class JSON encoders,
chunked backups and XMLTV bodies) produce exactly what the straightforward code they replace produced."""
from __future__ import annotations

import base64
import dataclasses
import math
import os
import random
import unittest
from datetime import datetime, timedelta, timezone

from primetime import swiftjson
from primetime.app import AppServices, make_router
from primetime.channels import guide_queries
from primetime.channels.guide_queries import GuideQueries
from primetime.channels.xmltv import XMLTV, _trunc_div, _trunc_mod
from primetime.core.channels import Airing, ChannelSummary, GuideChannel, GuideResponse, OrderMode
from primetime.database.sqlite import Row
from primetime.library.library_queries import LibraryQueries, LibraryTab
from primetime.operations.backup import _BASE64_PIECE, BackupArchive, BackupFile, Backups
from primetime.web import Request
from support import RunningServer, scratch, test_database
from test_hardening import populated_database, write

_COLUMNS = ["airing_id", "channel_id", "start", "end", "item_id", "kind", "title", "year", "official_rating", "overview",
            "season_number", "episode_number", "series_title", "group_name", "airing_kind", "in_point", "out_point",
            "guide_group", "guide_title", "guide_hidden", "loop"]


def reference_text(value: str) -> str:
    """The original character-by-character `XMLTV.text`."""
    out = []
    for scalar in value:
        code = ord(scalar)
        if code in (0x9, 0xA, 0xD) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF:
            out.append({"&": "&amp;", "<": "&lt;", ">": "&gt;"}.get(scalar, scalar))
    return "".join(out)


def reference_time(seconds: int) -> str:
    """The civil-from-days path of `XMLTV.time`, which the fast path skips for 1970 through 9999."""
    days = int(math.floor(float(seconds) / 86_400))
    second_of_day = seconds - days * 86_400
    z = days + 719_468
    era = _trunc_div(z if z >= 0 else z - 146_096, 146_097)
    doe = z - era * 146_097
    yoe = _trunc_div(doe - _trunc_div(doe, 1_460) + _trunc_div(doe, 36_524) - _trunc_div(doe, 146_096), 365)
    doy = doe - (365 * yoe + _trunc_div(yoe, 4) - _trunc_div(yoe, 100))
    mp = _trunc_div(5 * doy + 2, 153)
    day = doy - _trunc_div(153 * mp + 2, 5) + 1
    month = mp + 3 if mp < 10 else mp - 9
    year = yoe + era * 400 + (1 if month <= 2 else 0)
    return (f"{year:04d}{month:02d}{day:02d}{_trunc_div(second_of_day, 3600):02d}"
            f"{_trunc_div(_trunc_mod(second_of_day, 3600), 60):02d}{_trunc_mod(second_of_day, 60):02d} +0000")


class XMLTVFastPathTests(unittest.TestCase):
    def test_escaping_matches_the_character_loop(self) -> None:
        rng = random.Random(7)
        alphabet = ("abc &<>\"'\t\n\r\x00\x01\x08\x0b\x0c\x1f\x7f퟿𐏿�￾￿"
                    "\U00010000\U0001F600\U0010FFFF·é")
        for _ in range(3000):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 24)))
            self.assertEqual(XMLTV.text(value), reference_text(value))
            self.assertEqual(XMLTV.attribute(value),
                             reference_text(value).replace('"', "&quot;").replace("'", "&apos;"))

    def test_fast_times_match_civil_from_days(self) -> None:
        rng = random.Random(11)
        samples = [0, 1, 59, 86_399, 86_400, 951_782_400, 4_107_542_399, 253_402_300_799, 253_402_300_800,
                   -1, -86_401, 1_800_000_000]
        samples += [rng.randrange(-10**10, 3 * 10**11) for _ in range(5000)]
        for seconds in samples:
            self.assertEqual(XMLTV.time(float(seconds)), reference_time(seconds), seconds)
            self.assertEqual(XMLTV.time(seconds + 0.75), reference_time(seconds), seconds)

    def test_chunks_join_into_the_rendered_document(self) -> None:
        start = datetime.fromtimestamp(1_800_000_000, timezone.utc)
        channels = []
        for id in (1, 2, 3):  # noqa: A001
            summary = ChannelSummary(id=id, number=100 + id, name=f"C{id} & é", logoURL=f"/api/channels/{id}/logo",
                                     favorite=False, groupIDs=[], orderMode=OrderMode.custom, entryCount=1)
            airings = [Airing(id=id * 10 + n, channelID=id, start=start + timedelta(hours=n),
                              end=start + timedelta(hours=n + (0 if id == 3 else 1)), itemID=n, kind="movie",
                              title=f"T{n} \U0001F600", overview="<x>") for n in range(3)]
            channels.append(GuideChannel(channel=summary, airings=airings))
        guide = GuideResponse(from_=start, to=start + timedelta(hours=3), totalChannels=3, channels=channels)
        chunks = XMLTV.render_chunks(guide, "http://nas:8080")
        self.assertTrue(all(isinstance(chunk, bytes) for chunk in chunks))
        self.assertEqual(b"".join(chunks).decode("utf-8"), XMLTV.render(guide, "http://nas:8080"))
        self.assertEqual(XMLTV.render(guide, None).count("<programme "), 6)  # channel 3's airings are zero-length


class GuideRowTests(unittest.TestCase):
    def test_tuple_rows_build_the_same_airings_as_rows(self) -> None:
        rng = random.Random(3)
        choices = {
            "airing_id": [1, 2.0, None], "channel_id": [5, 5.9], "start": [100, 100.5], "end": [200, 200.0],
            "item_id": [9, None, 9.5, "9", b"9"], "kind": ["movie", "episode", "video", "", None, 3],
            "title": ["Heat", None, "", 4, b"x"], "year": [1995, None, 1995.7, "1995"],
            "official_rating": ["R", None, "", 1], "overview": ["text", None, "", b"blob"],
            "season_number": [1, 0, None, 2.5, "1"], "episode_number": [2, None, 3.0],
            "series_title": ["Lost", None, 5], "group_name": ["Course", None, b"g"],
            "airing_kind": ["program", "filler", "", None], "in_point": [0, 1.5, None, "1"],
            "out_point": [None, 30, 30.25, b"z"], "guide_group": ["g1", None, 2], "guide_title": ["Block", None],
            "guide_hidden": [0, 1, None, 2.0, "1"], "loop": [0, 1, None, 0.0],
        }
        queries = GuideQueries(None)  # type: ignore[arg-type]
        for _ in range(4000):
            values = tuple(rng.choice(choices[name]) for name in _COLUMNS)
            expected = queries.airing(Row._from_tuple(_COLUMNS, values))
            actual = guide_queries._airing_from_values(values, {})
            self.assertEqual(dataclasses.asdict(actual), dataclasses.asdict(expected))
            self.assertEqual(list(vars(actual)), [field.name for field in dataclasses.fields(Airing)])
            self.assertEqual(swiftjson.encode(actual), swiftjson.encode(expected))

    def test_merged_copies_match_dataclasses_replace(self) -> None:
        start = datetime.fromtimestamp(0, timezone.utc)
        airing = Airing(id=1, channelID=1, start=start, end=start, itemID=1, kind="movie", title="A", overview="o")
        copy = guide_queries._replacing(airing, end=start + timedelta(seconds=5), title="B")
        self.assertEqual(copy, dataclasses.replace(airing, end=start + timedelta(seconds=5), title="B"))
        self.assertEqual(airing.title, "A")


@dataclasses.dataclass
class _Inner:
    value: float
    tags: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class _Outer:
    from_: datetime = swiftjson.json_field("from")
    name: str | None = None
    hidden: str = swiftjson.json_field(omit=True, default="x")
    flag: bool | None = None
    count: int = 0
    inner: _Inner | None = None
    items: list[_Inner] = dataclasses.field(default_factory=list)


class SwiftJSONEncoderTests(unittest.TestCase):
    def test_generated_dataclass_encoders_match_the_generic_path(self) -> None:
        moment = datetime.fromtimestamp(1_800_000_000.9, timezone.utc)
        for value in [_Outer(from_=moment), _Outer(from_=moment, name="a/b", flag=False, count=-3,
                                                   inner=_Inner(1.0, ["x"]), items=[_Inner(-0.0), _Inner(1e16)])]:
            generic = swiftjson._prepare_generic(value, [])
            raws: list[str] = []
            fast = swiftjson._prepare(value, raws)
            self.assertEqual(list(fast), list(generic))
            self.assertEqual(swiftjson.encode(value),
                             '{"from":"2027-01-15T08:00:00Z"' + (',"count":0,"items":[]}' if value.name is None else
                             ',"name":"a\\/b","flag":false,"count":-3,"inner":{"value":1,"tags":["x"]},'
                             '"items":[{"value":-0,"tags":[]},{"value":1e+16,"tags":[]}]}'))

    def test_naive_and_aware_dates_are_cached_separately(self) -> None:
        aware = datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)
        naive = datetime(2026, 3, 8, 7, 0)
        self.assertEqual(swiftjson.encode([aware, naive, aware.astimezone(timezone(timedelta(hours=-5)))]),
                         '["2026-03-08T07:00:00Z","2026-03-08T07:00:00Z","2026-03-08T07:00:00Z"]')


class ChunkedBackupTests(unittest.TestCase):
    def test_chunked_archive_equals_the_whole_encoding(self) -> None:
        root = scratch(self)
        db = populated_database(os.path.join(root, "primetime.sqlite"))
        # Larger than one base64 piece and not a multiple of 3, with bytes that encode to "/" and "+".
        artwork = random.Random(5).randbytes(_BASE64_PIECE * 2 + 1) + b"\xff\xfe\xfb"
        write(os.path.join(root, "logos", "test.png"), artwork)
        write(os.path.join(root, "images", "test.png"), b"")
        chunks = Backups.export_chunks(db, root)
        data = b"".join(chunks)
        archive = swiftjson.decode(BackupArchive, swiftjson.loads(data))
        self.assertEqual([file.path for file in archive.files], ["primetime.sqlite", "images/test.png", "logos/test.png"])
        self.assertEqual(archive.files[2].data, artwork)
        self.assertIn(b"\\/", data)
        rebuilt = BackupArchive(schemaVersion=archive.schemaVersion, createdAt=archive.createdAt,
                                files=[BackupFile.of(file.path, file.data) for file in archive.files])
        self.assertEqual(data, swiftjson.encode_bytes(rebuilt, sorted_keys=True))
        self.assertEqual(base64.b64decode(swiftjson.loads(data)["files"][2]["data"]), artwork)

    def test_backup_route_sends_the_chunks_with_a_length(self) -> None:
        root = scratch(self)
        db = populated_database(os.path.join(root, "primetime.sqlite"))
        for folder in ("logos", "images"):
            write(os.path.join(root, folder, "test.png"), b"\x89PNG/" * 1000)
        router = make_router(AppServices(db=db, config_directory=root))
        response = router.respond(Request("GET", "/api/system/backup"))
        self.assertIsInstance(response.body, list)
        self.assertEqual(response.header("Content-Length"), str(sum(map(len, response.body))))
        result = RunningServer(self, router).request("GET", "/api/system/backup")
        self.assertEqual(result.status, 200)
        self.assertEqual(result.header("Content-Length"), str(len(result.body)))
        archive = swiftjson.decode(BackupArchive, swiftjson.loads(result.body))
        self.assertEqual(archive.files[1].data, b"\x89PNG/" * 1000)


class VideoGroupQueryTests(unittest.TestCase):
    """The video-groups page joins `video_group_members` instead of Swift's per-row `IN` subquery; the rows, totals
    and order must be what Swift's statement gives."""

    _SWIFT_SQL = """
        SELECT g.id, g.name, l.name AS library_name,
          COUNT(v.id) AS videos, SUM(v.runtime_ticks) AS runtime, MAX(v.date_added) AS added,
          SUM(CASE WHEN v.problems NOT IN ('', 'faststart') THEN 1 ELSE 0 END) AS flagged,
          SUM(CASE WHEN v.problems = 'faststart' THEN 1 ELSE 0 END) AS slow,
          (SELECT f.id FROM items f WHERE f.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id)
           AND f.missing = 0 ORDER BY f.group_order LIMIT 1) AS first_video
        FROM video_groups g JOIN libraries l ON l.id = g.library_id
        LEFT JOIN items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0
        WHERE g.missing = 0 GROUP BY g.id ORDER BY g.name COLLATE NOCASE LIMIT ? OFFSET ?
        """

    def test_joined_members_match_the_swift_statement(self) -> None:
        db = test_database()
        rng = random.Random(9)
        db.run("INSERT INTO libraries (id, provider_id, name) VALUES (1, 'lib', 'Videos')")
        names = ["Course", "course", "Extras", "Empty", "B"]
        for id in range(1, 13):  # noqa: A001
            root = None if id <= 6 else rng.randrange(1, 7)
            path = f"/v/{id}" if root is None else f"/v/{root}/sub{id}"
            db.run("INSERT INTO video_groups (id, library_id, name, path, root_id, missing) VALUES (?, 1, ?, ?, ?, ?)",
                   id, rng.choice(names), path, root, int(id == 5))
        for id in range(1, 120):  # noqa: A001
            group = rng.randrange(1, 13)
            root_rows = db.query("SELECT COALESCE(root_id, id) AS root, path FROM video_groups WHERE id = ?", group)
            db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, synced_at, video_group_id, "
                   "path, missing, runtime_ticks, date_added, problems, group_order) "
                   "VALUES (?, ?, 'video', 1, 't', 't', 'now', ?, ?, ?, ?, ?, ?, ?)",
                   id, f"p{id}", root_rows[0].int("root"), root_rows[0].string("path") + f"/f{id}.mp4",
                   int(rng.random() < 0.2), rng.choice([None, 10**7 * id]), rng.choice([None, f"2026-01-{id % 28 + 1:02d}"]),
                   rng.choice(["", "faststart", "codec"]), rng.randrange(0, 50))
        queries = LibraryQueries(db)
        for limit, offset in [(500, 0), (3, 0), (4, 2), (100, 11)]:
            expected = [row.as_dict() for row in db.query(self._SWIFT_SQL, limit, offset)]
            page = queries.page(LibraryTab.videos, None, None, None, offset, limit)
            self.assertEqual([entry.id for entry in page.entries], [row["id"] for row in expected])
            fast = [row.as_dict() for row in db.query(self._SWIFT_SQL.replace(
                "LEFT JOIN items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND "
                "v.missing = 0", "LEFT JOIN video_group_members m ON m.group_id = g.id LEFT JOIN items v ON "
                "v.id = m.item_id AND v.missing = 0"), limit, offset)]
            self.assertEqual(fast, expected)


class MergedGuideOrderTests(unittest.TestCase):
    def test_sorted_rows_match_sqlite_order_by_including_ties(self) -> None:
        db = test_database()
        db.run("INSERT INTO libraries (id, provider_id, name) VALUES (1, 'lib', 'Movies')")
        db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, synced_at, overview) "
               "VALUES (1, 'm1', 'movie', 1, 'Heat', 'Heat', 'now', 'x')")
        for channel in (3, 1, 2):
            db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (?, ?, 'C', 'now', 'now')",
                   channel, channel)
        rng = random.Random(4)
        rows = []
        for channel in (1, 2, 3):
            start = 1000
            for index in range(60):
                length = rng.choice([0, 0, 60, 300])  # zero-length airings tie with the next start
                group = rng.choice([None, f"g{index // 4}"])
                rows.append((channel, start, start + length, index, group, int(group is not None and rng.random() < 0.5)))
                start += length
        rng.shuffle(rows)  # IDs out of time order
        for channel, start, end, index, group, hidden in rows:
            db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index, guide_group, guide_hidden) "
                   "VALUES (?, ?, ?, 1, ?, ?, ?)", channel, start, end, index, group, hidden)
        captured: list = []
        original = db.query_values

        def capture(sql: str, *values: object) -> list:
            result = original(sql, *values)
            captured.append((sql, values, result))
            return result

        db.query_values = capture  # type: ignore[method-assign]
        queries = GuideQueries(db)
        for window in [(1000, 4000), (2000, 2600), (0, 100000), (5000, 5001)]:
            captured.clear()
            merged = queries.airings([1, 2, 3], *window, merged=True)
            (sql, values, result), = captured
            expected = original(sql + " ORDER BY a.channel_id, a.start", *values)
            self.assertEqual(result, expected)
            self.assertTrue(any(a[1:3] == b[1:3] for a, b in zip(result, result[1:])) or window == (5000, 5001))
            self.assertEqual(list(merged), sorted(merged))

    def test_for_each_row_reads_every_row_like_query(self) -> None:
        db = test_database()
        db.execute("CREATE TABLE t (a INTEGER, b BLOB, c TEXT)")
        for index in range(600):
            db.run("INSERT INTO t VALUES (?, ?, ?)", index, None, str(index))
        db.run("UPDATE t SET b = x'00ff' WHERE a = 5")
        seen: list[Row] = []
        db.for_each_row(seen.append, "SELECT * FROM t WHERE a >= ? ORDER BY a", 1)
        self.assertEqual(seen, db.query("SELECT * FROM t WHERE a >= ? ORDER BY a", 1))
        self.assertIsNone(seen[4]["b"])


if __name__ == "__main__":
    unittest.main()
