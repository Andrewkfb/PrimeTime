"""Port of `batchEditPreviewsThenApplies` (CollectionTests.swift) and `batchUndoUsesFreshMetadataAndProtectsLaterChanges`
(HardeningTests.swift). Swift builds these on `playoutFixture()`; the batch code only needs the synced sample
library, so these use it directly."""
from __future__ import annotations

import json
import unittest

from primetime.library.batch_edit import BatchItem, MetadataEdit, MetadataField
from support import RunningServer, test_database
from support_library import FakeProvider, library_router, library_services, sample_library


def item_id(db, provider_id: str) -> int:
    return db.query("SELECT id FROM items WHERE provider_id = ?", provider_id)[0].int("id")


def fixture():
    db = test_database()
    provider = FakeProvider()
    sample_library(provider)
    services = library_services(db, provider)
    services.sync.run_full("fixture")
    return db, provider, services


def edit_json(edits: list[MetadataEdit]) -> list[dict]:
    return [{"field": edit.field.value, "op": edit.op, "values": edit.values} for edit in edits]


class BatchTests(unittest.TestCase):
    def test_batch_edit_previews_then_applies(self):
        db, _, services = fixture()
        heat, pilot = item_id(db, "m1"), item_id(db, "e1")
        edits = [MetadataEdit(field=MetadataField.genres, op="add", values=["Classic", "crime"]),
                 MetadataEdit(field=MetadataField.officialRating, op="set", values=["R"])]
        server = RunningServer(self, library_router(services))
        preview = server.request("POST", "/api/library/batch", json.dumps(
            {"itemIDs": [heat, pilot], "edits": edit_json(edits), "apply": False}))
        self.assertEqual(preview.status, 200)
        result = preview.json()
        self.assertFalse(result["applied"])
        self.assertEqual(result["changed"], 2)
        first = next(item for item in result["items"] if item["id"] == heat)
        self.assertEqual(first["before"]["genres"], ["Crime", "Drama"])
        self.assertEqual(first["after"]["genres"], ["Crime", "Drama", "Classic"])
        self.assertEqual(first["after"]["officialRating"], ["R"])
        self.assertNotIn("tags", first["before"])

        applied = server.request("POST", "/api/library/batch", json.dumps(
            {"itemIDs": [heat], "edits": edit_json(edits), "apply": True})).json()
        self.assertTrue(applied["applied"])
        self.assertEqual((applied["changed"], applied["failed"]), (1, 0))
        # The change came back through the sync.
        row = db.query("SELECT genres, official_rating FROM items WHERE id = ?", heat)[0]
        self.assertEqual(row.string("genres"), '["Crime","Drama","Classic"]')
        self.assertEqual(row.string("official_rating"), "R")
        invalid = server.request("POST", "/api/library/batch", json.dumps(
            {"itemIDs": [heat], "edits": [{"field": "tags", "op": "add", "values": []}]}))
        self.assertEqual(invalid.status, 400)
        self.assertEqual(server.request("POST", "/api/library/batch", json.dumps(
            {"itemIDs": [], "edits": edit_json(edits)})).json(), {"error": {"message": "Pick between 1 and 500 items."}})

        batches = server.request("GET", "/api/library/batches").json()["batches"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["remaining"], 1)
        reverted = server.request("POST", f"/api/library/batches/{batches[0]['id']}/revert").json()
        self.assertEqual((reverted["changed"], reverted["failed"]), (1, 0))
        row = db.query("SELECT genres, official_rating FROM items WHERE id = ?", heat)[0]
        self.assertEqual((row.string("genres"), row.string("official_rating")), ('["Crime","Drama"]', None))
        self.assertEqual(server.request("POST", f"/api/library/batches/{batches[0]['id']}/revert").status, 404)

        item = {"Genres": ["A"], "Studios": [{"Name": "Pixar", "Id": "x"}], "Other": 1}
        MetadataEdit.apply_to_item([MetadataEdit(field=MetadataField.studios, op="remove", values=["pixar"]),
                                    MetadataEdit(field=MetadataField.officialRating, op="clear", values=[])], item)
        self.assertEqual(item["Studios"], [])
        self.assertIn("OfficialRating", item)
        self.assertIsNone(item["OfficialRating"])
        self.assertEqual(item["Other"], 1)

    def test_batch_undo_uses_fresh_metadata_and_protects_later_changes(self):
        db, provider, services = fixture()
        heat = item_id(db, "m1")
        provider.edit_item("m1", [MetadataEdit(field=MetadataField.tags, op="set", values=["fresh"])])
        item = BatchItem(id=heat, title="Heat", kind="movie", before={}, after={}, changed=True)
        result = services.batch_editor.apply([(item, "m1")], [MetadataEdit(field=MetadataField.tags, op="set",
                                                                           values=["new"])], provider)
        self.assertEqual(result.items[0].before["tags"], ["fresh"])
        batch = result.batchID
        self.assertIsNotNone(batch)
        provider.edit_item("m1", [MetadataEdit(field=MetadataField.tags, op="set", values=["later"])])
        conflict = services.batch_editor.revert(batch, provider)
        self.assertEqual(conflict.failed, 1)
        self.assertEqual(provider.items(["m1"])[0].tags, ["later"])
        provider.edit_item("m1", [MetadataEdit(field=MetadataField.tags, op="set", values=["new"])])
        restored = services.batch_editor.revert(batch, provider)
        self.assertEqual(restored.changed, 1)
        self.assertEqual(provider.items(["m1"])[0].tags, ["fresh"])

    def test_metadata_edits_follow_swift(self):
        edit = MetadataEdit(field=MetadataField.tags, op="add", values=[" Kids ", "", "kids"])
        self.assertEqual(edit.apply(["KIDS", "Old"]), ["KIDS", "Old"])
        self.assertEqual(MetadataEdit(field=MetadataField.tags, op="set", values=["a", "A", "b"]).apply(["x"]), ["a", "b"])
        self.assertEqual(MetadataEdit(field=MetadataField.tags, op="remove", values=["OLD"]).apply(["old", "new"]), ["new"])
        self.assertEqual(MetadataEdit(field=MetadataField.tags, op="bogus", values=["x"]).apply(["y"]), ["y"])
        self.assertFalse(MetadataEdit(field=MetadataField.officialRating, op="set", values=["R", "PG"]).is_valid)
        self.assertTrue(MetadataEdit(field=MetadataField.officialRating, op="clear", values=[]).is_valid)
        self.assertFalse(MetadataEdit(field=MetadataField.genres, op="add", values=[]).is_valid)
        self.assertEqual(MetadataEdit.metadata_values({"Genres": ["A", 1], "OfficialRating": "R",
                                                       "Studios": [{"Name": "S"}, {"Id": "x"}]}),
                         {"genres": [], "tags": [], "studios": ["S"], "officialRating": ["R"]})


if __name__ == "__main__":
    unittest.main()
