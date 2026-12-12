"""Port of `ContractTests.swift`: the public lineup and guide contracts shared with the browser admin and tuner. The
fixtures in `Tests/Contracts/` are compared as parsed JSON objects, never edited."""
from __future__ import annotations

import json
import os
import unittest

from primetime.app import AppServices
from primetime.channels.channel_store import ChannelDraft, ChannelStore
from primetime.programming.playout_service import PlayoutService
from support import RunningServer, test_database
from support_channels import channel_router

CONTRACTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Contracts")


class ContractTests(unittest.TestCase):
    def test_public_golden_contracts_match_actual_routes(self) -> None:
        db = test_database()
        db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks, position_ticks, "
               "favorite) VALUES (100, 'contract-movie', 'movie', 'Contract Movie', 'Contract Movie', "
               "'2000-01-01T00:00:00Z', 36000000000, 300000000, 1)")
        channel = ChannelStore(db).create(ChannelDraft(name="Contract Channel", number=101), "2000-01-01T00:00:00Z")
        # Broad deterministic bounds keep /now independent of the day this test is run.
        db.run("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) "
               "VALUES (1, ?, 946684800, 4102444800, 100, 0)", channel)
        server = RunningServer(self, channel_router(AppServices(db=db, playout=PlayoutService(db))))
        for name, route in [("channels", "/api/channels"),
                            ("guide", "/api/guide?from=1800000000&to=1800003600&raw=1"),
                            ("now", f"/api/now?id={channel}")]:
            with self.subTest(name=name):
                response = server.request("GET", route)
                self.assertEqual(response.status, 200)
                with open(os.path.join(CONTRACTS, f"{name}.json"), encoding="utf-8") as handle:
                    expected = json.load(handle)
                self.assertEqual(json.loads(response.body), expected,
                                 f"Public contract changed: {name}. Review its consumers before updating fixtures.")


if __name__ == "__main__":
    unittest.main()
