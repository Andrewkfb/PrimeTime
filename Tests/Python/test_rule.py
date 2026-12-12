"""Port of `RuleTests.swift`, with the Swift `String`/Foundation behaviors the rule engine depends on."""
from __future__ import annotations

import math
import unittest

from primetime import swiftjson
from primetime.rules import swift_text
from primetime.rules.rule_expression import RuleExpression, RuleNode, RuleSyntaxError
from primetime.rules.smart_rule import Match, RuleField, RuleItemType, RuleRow, RuleValue, SmartRule
from support import test_database
from support_rules import CORE, INDEX, index_of, requires, rule_item


def parsed(text: str) -> RuleNode:
    return RuleExpression.parse(text)


def parse_error(text: str) -> RuleSyntaxError | None:
    try:
        RuleExpression.parse(text)
    except RuleSyntaxError as error:
        return error
    return None


def term(field: str, op: str, value: RuleValue) -> RuleNode:
    return RuleNode.term(RuleRow(field, op, value))


#: The expression examples from the Auto Collections plugin's USAGE.md (MIT) that use data PrimeTime syncs.
AUTO_COLLECTIONS_EXAMPLES = [
    'GENRE "Action" AND COMMUNITYRATING ">7.0"',
    'STUDIO "Pixar" OR DIRECTOR "Hayao Miyazaki"',
    '(GENRE "Comedy" AND YEAR ">=2020") OR (GENRE "Drama" AND CRITICSRATING ">80")',
    'MOVIE AND COMMUNITYRATING ">8.0" AND NOT GENRE "Documentary"',
    'FILENAME "REMUX" OR (FILENAME "2160p" AND (FILENAME "DV" OR FILENAME "HDR"))',
    'LANG "French" AND NOT SUB "English"',
    'TAG "Family" AND LIBRARY "Movies"',
    'LIBRARY "4K Movies" AND RESOLUTION "4K"',
    'NOT RESOLUTION "4K"',
    'MOVIE AND RUNTIME "<45"',
    'MOVIE AND RUNTIME "<=100" AND GENRE "Comedy"',
    'CHANNELS ">=6" AND AUDIOCODEC "atmos"',
    'WRITER "George Carlin" AND TAG "Stand-Up"',
    'ADDEDDATE "<=7"',
    'RELEASEDATE "<=1825"',
    'RELEASEDATE ">30"',
    'PARENTALRATING "PG-13" OR RATING "PG"',
]


class RuleExpressionTests(unittest.TestCase):
    def test_auto_collections_expressions_parse(self):
        for example in AUTO_COLLECTIONS_EXAMPLES:
            self.assertIsNone(parse_error(example), example)
        # Keywords whose data PrimeTime doesn't sync say so, with the position.
        tagline = parse_error('OVERVIEW "heist" OR TAGLINE "one last job"')
        self.assertEqual(tagline.position, 21)
        self.assertIn("isn't available", tagline.message)
        self.assertEqual(parse_error('RESOLUTION "4K" AND HDR "DOVI"').position, 21)
        # Watch-history examples were retired from PrimeTime (2026-12-04).
        self.assertEqual(parse_error('MOVIE AND UNPLAYED AND COMMUNITYRATING ">7.5"').position, 11)
        self.assertIn("was removed", parse_error('SHOW AND WATCHED AND GENRE "Drama"').message)

    def test_expression_structure_and_errors(self):
        # AND binds before OR; NOT binds tightest; flat chains flatten.
        node = parsed('GENRE "A" OR GENRE "B" AND NOT YEAR ">=1980"')
        self.assertEqual(node.kind, "or")
        self.assertEqual(len(node.nodes), 2)
        self.assertEqual(node.nodes[1].kind, "and")
        self.assertEqual(node.nodes[1].nodes[1].kind, "not")
        self.assertEqual(RuleExpression.parse("MOVIE AND (WATCHED)", allow_retired=True), RuleNode.and_([
            term("category", "any", RuleValue.of_list(["Movie"])),
            term("watched", "is", RuleValue.of_bool(True)),
        ]))
        # EPISODE followed by a value is the episode number, not the category.
        self.assertEqual(parsed('EPISODE "3"'), term("episode", "=", RuleValue.of_number(3)))
        self.assertEqual(parsed('title "=Pilot"'), term("title", "is", RuleValue.of_text("Pilot")))

        self.assertEqual(parse_error('GENRE "Comedy').position, 7)
        self.assertEqual(parse_error('GENRE "Comedy" YEAR "1980"').message,
                         "Expected AND or OR before “YEAR” at character 16")
        self.assertEqual(parse_error('(GENRE "A"').position, 11)
        self.assertEqual(parse_error('YEAR "recent"').position, 6)
        self.assertEqual(parse_error('BOGUS "x"').message, "Unknown field BOGUS at character 1")
        self.assertEqual(parse_error('FAVORITE "yes"').position, 10)
        self.assertEqual(parse_error("GENRE Comedy").position, 7)
        self.assertEqual(parse_error("  ").position, 1)

    def test_rows_and_expressions_convert(self):
        rule = SmartRule(match=Match.all, rows=[
            RuleRow("genre", "any", RuleValue.of_list(["Comedy", "Drama"])),
            RuleRow("year", ">=", RuleValue.of_number(1980)),
            RuleRow("label", "not", RuleValue.of_list(["Kids OK"])),
            RuleRow("favorite", "isNot", RuleValue.of_bool(True)),
            RuleRow("title", "startsWith", RuleValue.of_text("The")),
            RuleRow("added", "withinDays", RuleValue.of_number(30)),
            RuleRow("category", "any", RuleValue.of_list(["Movie"])),
        ])
        expression = RuleExpression.expression(rule)
        self.assertEqual(expression, '(GENRE "Comedy" OR GENRE "Drama") AND YEAR ">=1980" AND NOT LABEL "Kids OK" AND '
                                     'NOT FAVORITE AND TITLE "^The" AND ADDED "<=30" AND MOVIE')
        back = RuleExpression.rows(parsed(expression))
        self.assertIsNotNone(back)
        self.assertEqual(back[0], Match.all)
        self.assertEqual(back[1], rule.rows)
        # Nested expressions stay in Advanced Mode.
        self.assertIsNone(RuleExpression.rows(parsed('(GENRE "A" AND YEAR "1990") OR TITLE "x"')))
        self.assertTrue(RuleExpression.summary(rule).startswith(
            "Genre is Comedy or Drama · Year 1980 or later · Label is not Kids OK · Not favorited"))
        # Incomplete rows don't count; no conditions match nothing.
        self.assertIsNone(RuleExpression.node(SmartRule(rows=[RuleRow("genre", "any", RuleValue.of_list([]))])))

    def test_messages_count_characters_like_swift(self):
        # A decomposed é is one Character, so positions after it match the editor's count.
        self.assertEqual(parse_error('TITLE "e\u0301" YEAR "1"').position, 11)
        self.assertEqual(parse_error('TITLE "e\u0301" YEAR "1"').message,
                         "Expected AND or OR before “YEAR” at character 11")
        self.assertEqual(parse_error('TITLE "\U0001F468‍\U0001F469" BOGUS').message,
                         "Expected AND or OR before “BOGUS” at character 11")
        self.assertEqual(parse_error('GENRE "x" & YEAR').message,
                         "Unexpected character “&” at character 11. Put values in double quotes.")
        # Curly quotes and escapes; unquoted text is an error with its position.
        self.assertEqual(parsed('TITLE “say \\"hi\\"”'), term("title", "contains", RuleValue.of_text('say "hi"')))
        self.assertEqual(parse_error('GENRE ""').message, "Empty value after GENRE at character 7")
        self.assertEqual(parse_error('ADDED "!=3"').message,
                         'ADDED counts days back from today; use "<=30" or ">30" at character 7')
        self.assertEqual(parse_error('YEAR "inf"').message, 'YEAR needs a number such as ">=1980" at character 6')
        self.assertEqual(parsed('YEAR "0x7C6"'), term("year", "=", RuleValue.of_number(1990)))
        self.assertEqual(parse_error('YEAR " 1990"'), None)
        self.assertEqual(parse_error('YEAR "1_990"').position, 6)
        # Words take letters (Swift `isLetter`), including letter numbers and other scripts.
        self.assertEqual(parse_error("ⅫX").message, "Unknown field ⅫX at character 1")
        self.assertEqual(parse_error('genre_x "a"').message, "Unknown field genre_x at character 1")
        self.assertEqual(parse_error('ÉPISODE "a"').message, "Unknown field ÉPISODE at character 1")

    def test_summaries_and_number_formatting(self):
        self.assertEqual(RuleField.format(7.0), "7")
        self.assertEqual(RuleField.format(7.25), "7.25")
        self.assertEqual(RuleField.format(7.255), "7.26")
        self.assertEqual(RuleField.format(-2.5), "-2.5")
        self.assertEqual(RuleField.format(0.001), "0.0")
        self.assertEqual(RuleField.format(-0.001), "-0.0")
        self.assertEqual(RuleField.format(1e-7 + 3), "3.0")
        self.assertEqual(RuleField.format(123456.789), "123456.79")
        with self.assertRaises(OverflowError):
            RuleField.format(math.inf)
        rows = [RuleRow("score", "<", RuleValue.of_number(7.5)), RuleRow("duration", ">=", RuleValue.of_text("90")),
                RuleRow("year", "!=", RuleValue.of_number(2000)), RuleRow("released", "olderThanDays", RuleValue.of_number(1)),
                RuleRow("added", "withinDays", RuleValue.of_number(2.9)), RuleRow("cast", "is", RuleValue.of_text("Kim")),
                RuleRow("tag", "all", RuleValue.of_list(["A", "B", "C"]))]
        self.assertEqual([RuleExpression.summary(row) for row in rows], [
            "Quality rating under 7.5", "Duration 90 min or more", "Year not 2000", "Released over 1 day ago",
            "Added in the last 2 days", "Cast is “Kim”", "Tag is A, B and C"])
        self.assertEqual(RuleExpression.summary(SmartRule(match=Match.any, rows=rows[:2])),
                         "Quality rating under 7.5 or Duration 90 min or more")
        self.assertEqual(RuleExpression.summary(None), "No rule")
        self.assertEqual(RuleExpression.summary(SmartRule()), "No conditions yet")
        self.assertEqual(RuleExpression.summary(SmartRule(expr="  MOVIE \n")), "MOVIE")
        self.assertEqual(RuleExpression.expression(RuleRow("title", "is", RuleValue.of_text('a"b\\c'))),
                         'TITLE "=a\\"b\\\\c"')
        self.assertEqual(RuleExpression.expression(RuleRow("year", ">=", RuleValue.of_number(1980.5))), 'YEAR ">=1980.5"')
        self.assertEqual(RuleExpression.expression(RuleRow("bogus", "is", RuleValue.of_text("x"))), "")

    def test_rule_json_matches_swift(self):
        rule = swiftjson.decode(SmartRule, swiftjson.loads(
            '{"rows":[{"field":"year","op":">=","value":1980},{"field":"genre","op":"any","value":["A/B"]},'
            '{"field":"favorite","op":"is","value":true},{"field":"title","op":"is","value":"x"}],"match":null}'))
        self.assertEqual(rule.match, Match.all)
        self.assertEqual([row.value for row in rule.rows], [RuleValue.of_number(1980), RuleValue.of_list(["A/B"]),
                                                             RuleValue.of_bool(True), RuleValue.of_text("x")])
        self.assertEqual(swiftjson.encode(rule, sorted_keys=True),
                         '{"match":"all","rows":[{"field":"year","op":">=","value":1980},'
                         '{"field":"genre","op":"any","value":["A\\/B"]},{"field":"favorite","op":"is","value":true},'
                         '{"field":"title","op":"is","value":"x"}]}')
        self.assertEqual(swiftjson.encode(SmartRule(expr="MOVIE", rows=[RuleRow("score", "=", RuleValue.of_number(7.5))])),
                         '{"match":"all","rows":[{"field":"score","op":"=","value":7.5}],"expr":"MOVIE"}')
        self.assertEqual(swiftjson.decode(SmartRule, {}), SmartRule())
        with self.assertRaises(swiftjson.DecodeError) as caught:
            swiftjson.decode(SmartRule, {"rows": [{"field": "x", "op": "y", "value": [1]}]})
        self.assertEqual(str(caught.exception), "Type mismatch for `rows.0.value` key, expected `String` type.")
        with self.assertRaises(swiftjson.DecodeError) as caught:
            swiftjson.decode(SmartRule, {"match": "some"})
        self.assertEqual(caught.exception.kind, "dataCorrupted")
        self.assertEqual(RuleValue.of_text("12.5").number, 12.5)
        self.assertIsNone(RuleValue.of_text(" 12").number)
        self.assertEqual(RuleValue.of_list(["a", "b"]).text, "a, b")
        self.assertEqual(RuleValue.of_number(2).text, "2")
        self.assertEqual(RuleValue.of_bool(False).text, "no")
        self.assertEqual([RuleItemType(t).item_kind for t in ("movie", "show")], ["movie", "series"])
        self.assertEqual(RuleField.keywords["COMMUNITYRATING"], "score")
        self.assertEqual(RuleField.keywords["RATING"], "contentRating")


class RuleEvaluationTests(unittest.TestCase):
    def test_evaluation_covers_shows_and_respects_types(self):
        now = 1_800_000_000.0
        items = [
            rule_item(1, "movie", "Airplane!", genres=["Comedy"], year=1980, minutes=88, cast=["Leslie Nielsen"],
                      added=now - 86_400 * 3),
            rule_item(2, "movie", "Alien", genres=["Sci-Fi", "Horror"], year=1979, minutes=117, played=True),
            rule_item(3, "series", "Cheers", genres=["Comedy"], year=1982),
            rule_item(4, "episode", "Give Me a Ring Sometime", series=3, genres=["Comedy"], minutes=24, season=1, episode=1),
            rule_item(5, "episode", "Christmas Cheers", series=3, genres=["Comedy"], minutes=24, labels=["Holiday"],
                      season=6, episode=12),
        ]
        index = index_of(items, episodes_by_series={3: [4, 5]})
        comedy = parsed('GENRE "comedy"')
        movie, show, episode = RuleItemType.movie, RuleItemType.show, RuleItemType.episode
        self.assertEqual([i.id for i in index.evaluate(comedy, [movie, show, episode], now)], [1, 3])
        self.assertEqual([i.id for i in index.evaluate(comedy, [episode], now)], [4, 5])
        self.assertEqual([i.id for i in index.evaluate(parsed('EPISODETITLE "Christmas" OR LABEL "Holiday"'), [episode],
                                                        now)], [5])
        self.assertEqual([i.id for i in index.evaluate(parsed('YEAR ">=1980" AND NOT GENRE "Horror"'), [movie], now)], [1])
        # The retired filter's old meaning, as the upgrade capture reads it.
        self.assertEqual([i.id for i in index.evaluate(RuleExpression.parse("UNWATCHED", allow_retired=True), [movie],
                                                        now)], [1])
        self.assertEqual([i.id for i in index.evaluate(parsed('ADDED "<=7"'), [movie], now)], [1])
        self.assertEqual(len(index.evaluate(parsed('RUNTIME "<=30"'), [episode], now)), 2)
        self.assertEqual([i.id for i in index.evaluate(parsed('ACTOR "nielsen"'), [movie], now)], [1])
        self.assertEqual(len(index.evaluate(parsed('TAG "HD" AND LANG "English"'), [movie], now)), 2)
        self.assertEqual(index.evaluate(None, [movie], now), [])
        self.assertEqual(index.leaves(items[2]), [4, 5])

    def test_unknown_personal_data_and_number_rounding(self):
        items = [rule_item(1, "movie", "A", year=2000, minutes=90.004), rule_item(2, "movie", "B")]
        items[0].favorite = True
        index = index_of(items)
        movie = [RuleItemType.movie]
        self.assertEqual([i.id for i in index.evaluate(parsed('RUNTIME "90"'), movie)], [1])
        self.assertEqual([i.id for i in index.evaluate(parsed('RUNTIME "90.005"'), movie)], [])
        self.assertEqual([i.id for i in index.evaluate(parsed('RUNTIME "!=90"'), movie)], [2])
        self.assertEqual([i.id for i in index.evaluate(parsed('YEAR "<2001"'), movie)], [1])
        index.personal_data_available = False
        self.assertEqual(index.evaluate(parsed("FAVORITE"), movie), [])
        self.assertEqual(index.evaluate(parsed("NOT FAVORITE"), movie), [])
        self.assertEqual([i.id for i in index.evaluate(parsed('NOT FAVORITE OR TITLE "=a"'), movie)], [1])
        self.assertEqual(index.evaluate(parsed('FAVORITE AND TITLE "=a"'), movie), [])
        self.assertEqual(index.evaluate(parsed('FAVORITE AND TITLE "=z"'), movie), [])

    def test_text_matching_follows_swift_strings(self):
        items = [rule_item(1, "movie", "Café Society"), rule_item(2, "movie", "ΟΔΟΣ"),
                 rule_item(3, "movie", "Straße"), rule_item(4, "movie", "Ǫ́x")]
        index = index_of(items)
        movie = [RuleItemType.movie]

        def ids(text: str) -> list[int]:
            return [item.id for item in index.evaluate(parsed(text), movie)]

        self.assertEqual(ids('TITLE "café"'), [1])  # canonical equivalence
        self.assertEqual(ids('TITLE "cafe"'), [])  # whole characters only
        self.assertEqual(ids('TITLE "=café society"'), [1])
        self.assertEqual(ids('TITLE "^CAFÉ"'), [1])
        self.assertEqual(ids('TITLE "οδοσ"'), [2])  # no final sigma in Swift's lowercased()
        self.assertEqual(ids('TITLE "οδος"'), [])
        self.assertEqual(ids('TITLE "strasse"'), [])  # lowercased, not case-folded
        self.assertEqual(ids('TITLE "^ǫ"'), [])
        self.assertEqual(ids('GENRE "x" OR TITLE "x"'), [4])

    def test_display_order_uses_swift_string_comparison(self):
        items = [rule_item(1, "movie", "B"), rule_item(2, "movie", "Å"), rule_item(3, "movie", "Å"),
                 rule_item(4, "movie", "a")]
        index = index_of(items)
        # Sort titles are lowercased by the helper: "b", "å" (NFC), "å" (decomposed), "a". Swift orders by NFC scalars,
        # so both å sort after b and tie on the title (then the ID).
        self.assertEqual([i.id for i in index.evaluate(parsed("MOVIE"),
                                                        [RuleItemType.movie])], [4, 1, 2, 3])

    def test_jellyfin_labels_search_can_find_tags_beyond_the_suggestion_cap_and_match_exactly(self):
        from primetime.rules.rule_routes import rule_preview

        filler = [f"Tag {n}" for n in range(405)]
        items = [
            rule_item(1, "movie", "Two tags", labels=["Family", "Retro"]),
            rule_item(2, "series", "One tag", labels=["retro", "Family Holidays"]),
            rule_item(3, "episode", "Only an episode", labels=["Retro"]),
            rule_item(4, "movie", "Many tags", labels=filler + ["Zoo"]),
            rule_item(5, "movie", "No exact tag", labels=["Retro Rewind"]),
        ]
        index = index_of(items)
        self.assertNotIn("Zoo", index.suggestions("label"))
        self.assertEqual(index.suggestions("label", query=" zOO "), ["Zoo"])
        self.assertEqual(index.suggestions("label", query="stereo"), [])
        for op, expected in (("any", [1, 2]), ("all", [1])):
            rule = SmartRule(rows=[RuleRow("label", op, RuleValue.of_list(["Family", "Retro"]))])
            preview = rule_preview(rule, [RuleItemType.movie, RuleItemType.show], 12, index)
            self.assertEqual([item.id for item in preview.items], expected)

    def test_suggestions_dedupe_trim_and_sort(self):
        items = [rule_item(1, "movie", "A", genres=[" sci-fi ", "Sci-Fi", "drama", "Éclair", "Eclair", "#1", "10", "2"])]
        index = index_of(items)
        self.assertEqual(index.suggestions("genre"), ["#1", "10", "2", "drama", "Eclair", "Éclair", "sci-fi"])
        self.assertEqual(index.suggestions("genre", limit=2), ["#1", "10"])
        self.assertEqual(index.suggestions("category", query="o"), ["Movie", "Show", "Episode", "Video"])
        self.assertEqual(index.suggestions("resolution", query="P"), ["1440p", "1080p", "720p"])
        self.assertEqual(index.suggestions("tag")[:3], ["4K", "5.1", "7.1"])
        self.assertEqual(index.suggestions("genre", query="ECLA"), ["Eclair"])


@requires(*INDEX, *CORE)
class RuleIndexDatabaseTests(unittest.TestCase):
    def test_shared_rule_index_invalidates_on_writes_and_rollback(self):
        from primetime.rules.rule_engine import RuleIndex

        db = test_database()
        self.assertEqual(RuleIndex.load(db).items, [])
        db.run("INSERT INTO items (provider_id, kind, title, sort_title, synced_at) "
               "VALUES ('cache-test', 'movie', 'Before', 'before', 'test')")
        self.assertEqual(RuleIndex.load(db).items[0].title, "Before")

        class Rollback(Exception):
            pass

        def body():
            db.run("UPDATE items SET title = 'During'")
            self.assertEqual(RuleIndex.load(db).items[0].title, "During")
            raise Rollback

        with self.assertRaises(Rollback):
            db.transaction(body)
        self.assertEqual(RuleIndex.load(db).items[0].title, "Before")
        db.run("UPDATE items SET favorite = 1")
        self.assertTrue(RuleIndex.load(db).items[0].favorite)

    def test_index_reads_series_people_streams_dates_and_folders(self):
        from primetime.rules.rule_engine import RuleIndex

        db = test_database()
        db.execute("""
INSERT INTO libraries (id, provider_id, name) VALUES (1, 'lib', 'Shows');
INSERT INTO video_groups (id, library_id, name, path, root_id) VALUES (1, 1, 'Course', '/c', 1);
INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, genres, tags, people, official_rating,
                   community_rating, overview, synced_at)
  VALUES (1, 's', 'series', 1, 'Show', 'show', '["Drama"]', '["Kept"]',
          '[{"name":"Lead","type":"Actor"},{"name":"Boss","type":"Director","role":null}]', 'TV-14', 8.5, 'About', 't');
INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, series_id, season_number, episode_number, path,
                   runtime_ticks, height, video_codec, audio_channels, streams, people, tags, premiere_date, date_added,
                   problems, synced_at)
  VALUES (2, 'e', 'episode', 1, 'Ep', 'ep', 1, 2, 3, '/s/S02/Ep.mkv', 27000000000, 1080, 'HEVC', 6,
          '[{"type":"Audio","language":"ger","isDefault":true},{"type":"Audio","language":"und","isDefault":false},
            {"type":"Subtitle","language":"xx","isDefault":false}]',
          '[{"name":"Guest","type":"GuestStar"},{"name":"Lead","type":"Actor"}]', '["Own"]',
          '2009-05-06T07:08:09.1234567Z', '2020-01-02T03:04:05+01:00', '', 't');
INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, video_group_id, relative_path, path, people,
                   streams, premiere_date, runtime_ticks, synced_at)
  VALUES (3, 'v', 'video', 1, 'Vid', 'vid', 1, 'Part 1/Sub//clip.mp4', '/c/Part 1/Sub/clip.mp4', 'not json',
          '[{"type":"Audio","language":"fre"}]', '1999-12-31', 5000000, 't');
""")
        index = RuleIndex.load(db)
        episode = index.item(2)
        self.assertEqual(episode.genres, ["Drama"])
        self.assertEqual(episode.labels, ["Own", "Kept"])
        self.assertEqual(episode.cast, ["Guest", "Lead"])
        self.assertEqual(episode.directors, ["Boss"])
        self.assertEqual(episode.content_rating, "TV-14")
        self.assertEqual(episode.score, 8.5)
        self.assertEqual(episode.overview, "About")
        self.assertEqual(episode.resolution, "1080p")
        self.assertEqual(episode.tech_tags, ["HD", "HEVC", "5.1"])
        self.assertEqual(episode.audio_languages, ["ger", "German"])
        self.assertEqual(episode.subtitle_languages, ["xx"])
        self.assertEqual(episode.year, 2009)
        self.assertEqual(episode.runtime_minutes, 45.0)
        self.assertEqual(episode.filename, "Ep.mkv")
        self.assertEqual(episode.released, 1241593689.0)
        self.assertEqual(episode.date_added, 1577934245.0)  # cut to 19 characters + Z: the offset is dropped
        self.assertEqual(episode.series_title, "Show")
        self.assertEqual((episode.season, episode.episode, episode.library), (2, 3, "Shows"))
        self.assertTrue(episode.playable)
        video = index.item(3)
        self.assertEqual(video.folders, ["Course", "Course/Part 1/Sub", "Part 1/Sub"])
        self.assertEqual((video.cast, video.audio_languages, video.year, video.released), ([], [], 1999, None))
        self.assertFalse(video.playable)  # under a second
        self.assertEqual(index.all_videos_by_group, {1: [3]})
        self.assertEqual(index.videos_by_group, {1: []})
        self.assertEqual(index.episodes_by_series, {1: [2]})
        self.assertIsNone(index.item(1).runtime_minutes)
        self.assertTrue(index.personal_data_available)
        db.run("INSERT INTO settings (key, value) VALUES ('jellyfinPersonalDataScope', 'none')")
        self.assertFalse(RuleIndex.load(db).personal_data_available)


class SwiftTextTests(unittest.TestCase):
    """Behaviors checked against Swift 6.3 with `swiftc` (see `primetime/rules/swift_text.py`)."""

    def test_doubles_parse_like_swift(self):
        cases = {"5": 5.0, "+5": 5.0, ".5": 0.5, "5.": 5.0, "1E+3": 1000.0, "0x10": 16.0, "0x1P4": 16.0, "0x.8": 0.5,
                 "0x1.8p1": 3.0, "00012": 12.0, "1e-400": 0.0, "-0": -0.0, "nan()": None, "Infinity": math.inf,
                 "-INF": -math.inf, "1e400": math.inf}
        for text, expected in cases.items():
            value = swift_text.swift_double(text)
            if text == "nan()":
                self.assertTrue(math.isnan(value))
            else:
                self.assertEqual(value, expected, text)
        for text in (" 5", "5 ", "1_0", "", "+", "e5", "5e", "0x", "0X10", "0x1p", "infx", "nan(abc)", "١٢", "1.5e"):
            self.assertIsNone(swift_text.swift_double(text), text)
        self.assertTrue(math.isnan(swift_text.swift_double("nAn")))

    def test_rounding_and_descriptions(self):
        self.assertEqual(swift_text.swift_round(2.5), 3.0)
        self.assertEqual(swift_text.swift_round(-2.5), -3.0)
        self.assertEqual(swift_text.swift_round(0.49999999999999994), 0.0)
        self.assertEqual(swift_text.describe_double(0.07), "0.07")
        self.assertEqual(swift_text.describe_double(1e-5), "1e-05")
        self.assertEqual(swift_text.describe_double(123456789.12), "123456789.12")

    def test_characters(self):
        text = "á̂b\r\nc\U0001F1FA\U0001F1F8\U0001F1FAd\U0001F468‍\U0001F469e각f"
        self.assertEqual(swift_text.character_count(text), 11)
        for character, letter in (("a", True), ("ª", True), ("Ⅻ", True), ("Ⓐ", True), ("1", False), ("_", False),
                                  ("ـ", True), ("々", True), ("〇", True), ("ั", True), ("ʰ", True),
                                  ("\U0001F600", False)):
            self.assertEqual(swift_text.is_letter(character), letter, repr(character))
        for character, space in ((" ", True), (" ", True), ("​", False), ("\x1c", False)):
            self.assertEqual(swift_text.is_whitespace(character), space, repr(character))
        self.assertEqual(swift_text.swift_lower("ΟΔΟΣ ΑΒ"), "οδοσ αβ")
        self.assertEqual(swift_text.swift_lower("İ"), "i̇")
        self.assertFalse(swift_text.contains("café", "cafe"))
        self.assertTrue(swift_text.contains("café", "café"))
        self.assertFalse(swift_text.contains("q́x", "q"))
        self.assertFalse(swift_text.has_prefix("éx", "e"))
        self.assertFalse(swift_text.has_prefix("a\r\n", "a\r"))
        self.assertEqual(swift_text.last_path_component("/a/b/"), "b")
        self.assertEqual(swift_text.last_path_component("///"), "/")
        self.assertEqual(swift_text.last_path_component("file"), "file")
        self.assertLess(swift_text.string_key("B"), swift_text.string_key("Å"))
        self.assertEqual(swift_text.string_key("é"), swift_text.string_key("é"))

    def test_localized_comparison_and_search(self):
        words = ["b", "B", "a", "_x", "1", "10", "2", "é", "e", "f", " a", "Z", "ä", "-", "(", "Æ", "ae", "af", "Ab",
                 "aB", "a b", "a-b", "ab", "AB", "#1", "x", "Ω", "я", "日本", "ß", "ss", "st", "é", "Ö", "o",
                 "p", "Sci-Fi", "SciFi", "Science", "Sci Fi", "4K", "720p", "1080p", "Ø", "Ł", "l", "m"]
        # Swift's `localizedCaseInsensitiveCompare` order for these words (macOS Foundation, en_US).
        expected = [" a", "_x", "-", "(", "#1", "1", "10", "1080p", "2", "4K", "720p", "a", "ä", "a b", "a-b", "Ab", "aB",
                    "ab", "AB", "ae", "Æ", "af", "b", "B", "e", "é", "é", "f", "l", "Ł", "m", "o", "Ö", "Ø", "p",
                    "Sci Fi", "Sci-Fi", "Science", "SciFi", "ß", "ss", "st", "x", "Z", "Ω", "я", "日本"]
        self.assertEqual(sorted(words, key=swift_text.localized_compare_key), expected)
        contains = swift_text.localized_case_insensitive_contains
        self.assertEqual([contains("café", "cafe"), contains("CAFÉ", "é"), contains("Straße", "SS"), contains("ﬁne", "fi"),
                          contains("ΟΔΟΣ", "ς"), contains("café", "CAFÉ"), contains("café", "cafe")],
                         [False, True, True, True, True, True, False])


if __name__ == "__main__":
    unittest.main()
