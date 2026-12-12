"""Port of `XMLTVTests.swift`."""
from __future__ import annotations

import unittest
import xml.dom.minidom
from datetime import datetime, timedelta, timezone

from primetime.channels.xmltv import XMLTV
from primetime.core.channels import Airing, ChannelSummary, GuideChannel, GuideResponse, OrderMode


def at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


class XMLTVTests(unittest.TestCase):
    def test_times_are_utc_across_epoch_boundaries(self) -> None:
        self.assertEqual(XMLTV.time(at(0)), "19700101000000 +0000")
        self.assertEqual(XMLTV.time(at(1_800_000_000)), "20270115080000 +0000")
        self.assertEqual(XMLTV.time(at(951_782_400)), "20000229000000 +0000")  # leap day
        self.assertEqual(XMLTV.time(at(-1)), "19691231235959 +0000")

    def test_escapes_and_drops_invalid_characters(self) -> None:
        self.assertEqual(XMLTV.text("Heat & <Lost> \x00\x08ok\U0001F600"), "Heat &amp; &lt;Lost&gt; ok\U0001F600")
        self.assertEqual(XMLTV.attribute('a"b\'c&d'), "a&quot;b&apos;c&amp;d")

    def test_renders_channels_programmes_and_episode_numbers(self) -> None:
        start = at(1_800_000_000)
        channel = ChannelSummary(id=7, number=101, name="Heat & Lost", logoURL="/api/channels/7/logo", favorite=False,
                                 groupIDs=[], orderMode=OrderMode.custom, entryCount=2)
        movie = Airing(id=1, channelID=7, start=start, end=start + timedelta(hours=1), itemID=1, kind="movie",
                       title="Heat", year=1995, officialRating="R", overview="A <heist> & more.",
                       imageURL="/api/images/items/1")
        episode = Airing(id=2, channelID=7, start=start + timedelta(hours=1), end=start + timedelta(hours=2), itemID=2,
                         kind="episode", title="Lost", subtitle="S1 E2 · Pilot", seasonNumber=1, episodeNumber=2)
        empty = Airing(id=3, channelID=7, start=start, end=start, itemID=3, kind="movie", title="Zero")
        guide = GuideResponse(from_=start, to=start + timedelta(hours=2), totalChannels=1,
                              channels=[GuideChannel(channel=channel, airings=[movie, episode, empty])])
        text = XMLTV.render(guide, "http://nas:8080")
        self.assertTrue(text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        for fragment in ['<channel id="primetime.7">', "<display-name>Heat &amp; Lost</display-name>",
                         "<display-name>101</display-name>", '<icon src="http://nas:8080/api/channels/7/logo"/>',
                         '<programme start="20270115080000 +0000" stop="20270115090000 +0000" channel="primetime.7">',
                         "<desc>A &lt;heist&gt; &amp; more.</desc>", "<date>1995</date>", "<category>Movie</category>",
                         "<rating><value>R</value></rating>", '<episode-num system="xmltv_ns">0.1.</episode-num>',
                         '<episode-num system="onscreen">S1E2</episode-num>']:
            self.assertIn(fragment, text)
        self.assertNotIn("Zero", text)  # zero-length airings are skipped
        self.assertTrue(text.endswith("</tv>\n"))
        # Without a trustworthy base URL, relative icons are omitted rather than emitted as broken links.
        self.assertNotIn("<icon", XMLTV.render(guide, None))
        xml.dom.minidom.parseString(text.encode("utf-8"))  # well-formed


if __name__ == "__main__":
    unittest.main()
