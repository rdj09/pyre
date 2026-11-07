import copy
import pickle
import unittest
from datetime import date

from pyre.enums import ClaimTriggerBasis, ClaimYearType, ContractType, IndexationClauseType
from pyre.treaty.contracts import RIContract, RIContractMetadata, RILayer, claim_year_basis

LAYER_FIELDS = [
    "layer_id", "layer_name", "layer_type", "occurrence_attachment", "occurrence_limit",
    "aggregate_attachment", "aggregate_limit", "subject_lines_of_business",
    "subject_lob_exposure_amounts", "full_subject_premium", "written_line", "signed_line",
    "number_of_reinstatements", "reinstatement_cost", "cession", "inures_to_benefit_of",
    "interlocking_classes", "sum_insured",
]


def make_layer(**over):
    kw = dict(
        layer_id=1, layer_name="L1", layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=100, occurrence_limit=500, aggregate_attachment=0,
        aggregate_limit=1000, subject_lines_of_business=["A", "B"],
        subject_lob_exposure_amounts=[1, 2.5], full_subject_premium=1000, written_line=0.5,
        signed_line=0.4, number_of_reinstatements=1, reinstatement_cost={1: 1.0},
    )
    kw.update(over)
    return RILayer(**kw)


def make_meta(**over):
    kw = dict(
        contract_id="C1", contract_description="d", cedent_name="c",
        trigger_basis=ClaimTriggerBasis.RAD, indexation_clause=IndexationClauseType.FIC,
        indexation_margin=0.05, inception_date=date(2025, 1, 1),
        expiration_date=date(2025, 12, 31), fx_rates={"GBP": 1.0, "USD": 1},
    )
    kw.update(over)
    return RIContractMetadata(**kw)


class TestTreatyCore(unittest.TestCase):
    def test_field_names_match_old_dataclass(self):
        self.assertEqual(RILayer.field_names(), LAYER_FIELDS)

    def test_contract_id_int_coerced_to_str(self):
        self.assertEqual(make_meta(contract_id=101).contract_id, "101")

    def test_contract_id_int_setter_and_bool_rejected(self):
        m = make_meta()
        m.contract_id = 7
        self.assertEqual(m.contract_id, "7")
        with self.assertRaises(TypeError):
            make_meta(contract_id=True)
        with self.assertRaises(TypeError):
            m.contract_id = False
        self.assertEqual(m.contract_id, "7")

    def test_contract_from_dict_missing_key_raises_key_error(self):
        d = RIContract(make_meta(), [make_layer()]).to_dict()
        for key in ("contract_meta_data", "layers"):
            with self.subTest(key=key):
                partial = {k: v for k, v in d.items() if k != key}
                with self.assertRaises(KeyError) as cm:
                    RIContract.from_dict(partial)
                self.assertEqual(cm.exception.args, (key,))

    def test_reinstatement_cost_keys_coerced(self):
        self.assertEqual(make_layer(reinstatement_cost={"1": 1.0}).reinstatement_cost, {1: 1.0})

    def test_bad_layer_type_raises_type_error(self):
        with self.assertRaises(TypeError):
            make_layer(layer_type="EXCESS_OF_LOSS")
        layer = make_layer()
        with self.assertRaises(TypeError):
            layer.layer_type = 3
        self.assertIs(layer.layer_type, ContractType.EXCESS_OF_LOSS)

    def test_strict_element_types(self):
        with self.assertRaises(TypeError):
            make_layer(subject_lines_of_business=[1, 2])
        with self.assertRaises(TypeError):
            make_meta(fx_rates={"GBP": "x"})
        layer = make_layer(occurrence_limit=7)
        self.assertIsInstance(layer.occurrence_limit, float)

    def test_layer_identity_in_contract(self):
        layer = make_layer()
        meta = make_meta()
        contract = RIContract(meta, [layer])
        self.assertIs(contract.layers[0], layer)
        self.assertIs(contract.contract_meta_data, meta)
        contract.layers[0].layer_name = "changed"
        self.assertEqual(layer.layer_name, "changed")
        self.assertEqual(contract.layer_ids, [1])
        contract.layers = (x for x in [layer, make_layer(layer_id=2)])
        self.assertEqual(contract.layer_ids, [1, 2])

    def test_loss_to_layer_many_matches_scalar(self):
        amounts = [0, 50, 100, 300, 700, 1e6]
        for lt in ContractType:
            layer = make_layer(layer_type=lt, sum_insured=1000.0, cession=0.5)
            self.assertEqual(
                layer.loss_to_layer_many(amounts), [layer.loss_to_layer_fn(a) for a in amounts]
            )

    def test_surplus_share_requires_sum_insured(self):
        layer = make_layer(layer_id=9, layer_type=ContractType.SURPLUS_SHARE)
        with self.assertRaisesRegex(
            ValueError, "SURPLUS_SHARE layer 9 requires sum_insured to be set"
        ):
            layer.loss_to_layer_fn(10.0)
        with self.assertRaises(ValueError):
            layer.loss_to_layer_many([10.0])

    def test_premium_properties(self):
        layer = make_layer(cession=0.5)
        self.assertAlmostEqual(layer.written_line_premium, 250.0)
        self.assertAlmostEqual(layer.signed_line_premium, 200.0)

    def test_claim_year_basis(self):
        self.assertIs(make_meta().claim_year_basis, ClaimYearType.UNDERWRITING_YEAR)
        self.assertIs(
            make_meta(trigger_basis=ClaimTriggerBasis.CMB).claim_year_basis,
            ClaimYearType.REPORTED_YEAR,
        )
        self.assertIs(claim_year_basis[ClaimTriggerBasis.LOD], ClaimYearType.ACCIDENT_YEAR)

    def test_eq_and_hash(self):
        self.assertEqual(make_layer(), make_layer())
        self.assertNotEqual(make_layer(), make_layer(layer_id=2))
        self.assertEqual(make_meta(), make_meta())
        self.assertNotEqual(make_meta(), make_meta(cedent_name="z"))
        self.assertNotEqual(make_layer(), 1)
        with self.assertRaises(TypeError):
            hash(make_layer())
        with self.assertRaises(TypeError):
            hash(make_meta())
        a, b = make_meta(), make_meta()
        self.assertNotEqual(RIContract(a, []), RIContract(a, []))

    def test_deepcopy_and_pickle(self):
        layer = make_layer(sum_insured=5.0, inures_to_benefit_of=[2], interlocking_classes=["x"])
        meta = make_meta()
        contract = RIContract(meta, [layer])
        for obj in (layer, meta):
            self.assertEqual(copy.deepcopy(obj), obj)
            self.assertEqual(pickle.loads(pickle.dumps(obj)), obj)
        for clone in (copy.deepcopy(contract), pickle.loads(pickle.dumps(contract))):
            self.assertEqual(clone.to_dict(), contract.to_dict())
            self.assertIsNot(clone.layers[0], layer)

    def test_repr_dataclass_style(self):
        self.assertTrue(repr(make_layer()).startswith("RILayer(layer_id=1, layer_name='L1'"))
        self.assertIn("inception_date=datetime.date(2025, 1, 1)", repr(make_meta()))

    def test_to_dict_from_dict(self):
        layer = make_layer(reinstatement_cost={1: 1.0, 2: 2.0})
        d = layer.to_dict()
        self.assertEqual(list(d), LAYER_FIELDS)
        self.assertEqual(d["layer_type"], "EXCESS_OF_LOSS")
        self.assertEqual(d["reinstatement_cost"], {1: 1.0, 2: 2.0})
        d["reinstatement_cost"] = {"1": 1.0, "2": 2.0}  # JSON stringifies keys
        self.assertEqual(RILayer.from_dict(d), layer)
        md = make_meta().to_dict()
        self.assertEqual(md["inception_date"], "2025-01-01")
        self.assertEqual(md["trigger_basis"], "RAD")
        self.assertEqual(len(md), 9)
        self.assertEqual(RIContractMetadata.from_dict(md), make_meta())
        cd = RIContract(make_meta(), [layer]).to_dict()
        self.assertEqual(set(cd), {"contract_meta_data", "layers"})
        self.assertEqual(RIContract.from_dict(cd).to_dict(), cd)


if __name__ == "__main__":
    unittest.main()
