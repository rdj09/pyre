"""The contract and layers editor of the new front end (app/api/editors.py + service)."""

from __future__ import annotations

import json

from app.api.editors import clean_layer_value, clean_rates, layer_warnings, tower_notes
from app.api.service import ApiError
from app.service import build_layer
from tests.test_api_service import ApiTestCase


def _layer(lid: int, attachment: float, limit: float, layer_type: str = "EXCESS_OF_LOSS"):
    return build_layer({"layer_id": lid, "layer_name": f"Layer {lid}", "layer_type": layer_type,
                        "occurrence_attachment": attachment, "occurrence_limit": limit})


class TestChecks(ApiTestCase):
    def test_values_are_checked_before_anything_is_saved(self):
        self.assertEqual(clean_layer_value("written_line", "40%"), 0.4)
        self.assertEqual(clean_layer_value("occurrence_limit", "1,000,000"), 1_000_000.0)
        self.assertIsNone(clean_layer_value("sum_insured", ""))
        for field, value, message in [
            ("written_line", 1.5, "at most 100%"),
            ("occurrence_limit", -1, "cannot be negative"),
            ("number_of_reinstatements", 1.5, "whole number"),
            ("layer_name", "  ", "Enter a name"),
            ("layer_type", "CAT_XL", "Choose one of the layer types"),
            ("layer_id", 3, "cannot be edited"),
        ]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                clean_layer_value(field, value)

    def test_reinstatement_rates(self):
        self.assertEqual(clean_rates({"2": "50%", "1": 1}), {"1": 1.0, "2": 0.5})
        self.assertEqual(clean_rates({"1": ""}), {})  # a blank rate: free
        with self.assertRaisesRegex(ValueError, "numbered from 1"):
            clean_rates({"0": 1})

    def test_warnings_follow_the_engine(self):
        # An occurrence limit of 0 cedes nothing on an excess-of-loss layer.
        d = json.loads(json.dumps(_layer(1, 100, 0).to_dict()))
        self.assertIn("pays nothing", layer_warnings(d, "EXCESS_OF_LOSS")[0])
        d = json.loads(json.dumps(_layer(1, 100, 0, "SURPLUS_SHARE").to_dict()))
        self.assertIn("sum insured", " ".join(layer_warnings(d, "SURPLUS_SHARE")))

    def test_tower_gaps_and_overlaps(self):
        self.assertEqual(tower_notes([_layer(1, 100, 200), _layer(2, 300, 200)]), [])
        self.assertIn("gap", tower_notes([_layer(1, 100, 200), _layer(2, 400, 200)])[0])
        self.assertIn("overlap", tower_notes([_layer(1, 100, 200), _layer(2, 250, 200)])[0])


class TestEditor(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.demo()

    def layer(self, lid: int = 1) -> dict:
        return next(lyr for lyr in self.api.contract_detail()["layers"] if lyr["id"] == lid)

    def field(self, lid: int, key: str) -> dict:
        return next(f for f in self.layer(lid)["fields"] if f["key"] == key)

    def test_detail(self):
        detail = self.api.contract_detail()
        keys = [f["key"] for f in detail["contract"]["fields"]]
        self.assertEqual(keys[:3], ["contract_id", "contract_description", "cedent_name"])
        self.assertEqual(self.field(1, "occurrence_limit")["value"], 200_000.0)
        self.assertEqual(detail["suggested"]["occurrence_attachment"], 300_000.0)
        json.dumps(detail, allow_nan=False)

    def test_fields_follow_the_layer_type(self):
        self.api.set_layer_field(1, "layer_type", "QUOTA_SHARE")
        layer = self.layer()
        keys = [f["key"] for f in layer["fields"]]
        self.assertIn("cession", keys)
        self.assertNotIn("occurrence_attachment", keys)
        self.assertIn("Reinstatements", layer["unused"])
        self.api.set_layer_field(1, "layer_type", "FRANCHISE_DEDUCTIBLE")
        self.assertEqual(self.field(1, "occurrence_attachment")["label"], "Franchise")

    def test_edits_are_marked_with_their_original(self):
        self.api.set_layer_field(1, "occurrence_limit", "300000")
        mark = self.field(1, "occurrence_limit")["edited"]
        self.assertEqual(mark["original"], 200_000.0)
        self.api.revert_cell("layers", "1", "occurrence_limit")
        self.assertIsNone(self.field(1, "occurrence_limit")["edited"])

    def test_reinstatements_are_one_undo_step(self):
        self.api.set_layer_fields(1, {"number_of_reinstatements": 2,
                                      "reinstatement_cost": {"1": "100%", "2": "50%"}})
        snap = self.api.snapshot()
        self.assertEqual(snap["project"]["undo_label"],
                         "layer 1 reinstatements, reinstatement rates")
        self.assertEqual(self.field(1, "reinstatement_cost")["value"], {"1": 1.0, "2": 0.5})
        self.api.undo()
        self.assertEqual(self.field(1, "number_of_reinstatements")["value"], 0)
        self.assertEqual(self.field(1, "reinstatement_cost")["value"], {})

    def test_refused_edits_say_why_and_change_nothing(self):
        cursor = self.api.snapshot()["project"]["cursor"]
        with self.assertRaisesRegex(ApiError, "at most 100%"):
            self.api.set_layer_field(1, "signed_line", "120%")
        with self.assertRaisesRegex(ApiError, "after the inception"):
            self.api.set_contract_field("expiration_date", "2000-01-01")
        with self.assertRaises(ApiError) as caught:
            self.api.set_layer_field(9, "layer_name", "x")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.api.snapshot()["project"]["cursor"], cursor)

    def test_contract_field(self):
        self.api.set_contract_field("cedent_name", "Acme Re")
        self.api.set_contract_field("indexation_clause", "SIC")
        fields = {f["key"]: f for f in self.api.contract_detail()["contract"]["fields"]}
        self.assertEqual(fields["cedent_name"]["value"], "Acme Re")
        self.assertTrue(fields["indexation_margin"]["applies"])
        changes = self.api.changes()
        self.assertEqual(changes[0]["field_label"], "Indexation clause")
        self.assertEqual(changes[0]["after"], "Severe inflation clause")
        self.assertEqual(changes[1]["record_label"], "Contract")

    def test_add_and_remove_layers(self):
        self.api.set_layer_field(1, "written_line", "50%")  # ends layer setup
        result = self.api.add_layer(self.api.contract_detail()["suggested"])
        self.assertEqual(result["id"], 2)
        self.assertTrue(self.layer(2)["added"])
        self.assertEqual(self.api.snapshot()["layers"][1]["shorthand"], "200k xs 300k")
        self.api.remove_layer(1)
        removed = self.api.contract_detail()["removed"]
        self.assertEqual([r["id"] for r in removed], [1])
        changes = self.api.changes()
        self.assertEqual(changes[0]["field_label"], "Removed")
        self.assertEqual(changes[0]["before"], "Layer 1: 200k xs 100k")
        self.assertEqual(changes[2]["after"], "50%")  # percent fields read as percent
        self.api.revert_cell("layers", "1", "__removed__")  # restore it
        self.assertEqual([lyr["id"] for lyr in self.api.contract_detail()["layers"]], [1, 2])


class TestNewContract(ApiTestCase):
    def test_create(self):
        self.api.create_project("Fresh")
        detail = self.api.contract_detail()
        self.assertIsNone(detail["contract"])
        defaults = {f["key"]: f["value"] for f in detail["new_contract"]["fields"]}
        with self.assertRaisesRegex(ApiError, "contract ID"):
            self.api.create_contract({**defaults, "contract_id": ""})
        with self.assertRaisesRegex(ApiError, "Create the contract first"):
            self.api.add_layer({})
        self.api.create_contract({**defaults, "contract_id": "C-1"})
        self.assertEqual(self.api.snapshot()["contract"]["id"], "C-1")
        self.api.add_layer({"occurrence_attachment": "1m", "occurrence_limit": 2_000_000})
        self.assertEqual(self.api.snapshot()["layers"][0]["shorthand"], "2m xs 1m")
        with self.assertRaises(ApiError) as caught:
            self.api.create_contract({**defaults, "contract_id": "C-2"})
        self.assertEqual(caught.exception.status, 409)
