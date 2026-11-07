import copy
import pickle
import unittest
from datetime import date

from pyre.enums import ExposureBasis
from pyre.exposures.exposures import ExposureMetaData, ExposureValues


def make_meta(**kw):
    args = dict(
        exposure_id="E1",
        exposure_name="Exp",
        exposure_period_start=date(2020, 1, 1),
        exposure_period_end=date(2020, 12, 31),
        currency="USD",
    )
    args.update(kw)
    return ExposureMetaData(**args)


class TestExposureMetaData(unittest.TestCase):
    def test_defaults_and_term_length(self):
        m = make_meta()
        self.assertFalse(m.aggregate)
        self.assertIsNone(m.line_of_business)
        self.assertIs(m.exposure_type, ExposureBasis.EARNED)
        self.assertEqual(m.exposure_term_length_days, 365)

    def test_construction_date_order(self):
        # Python's dataclass __setattr__ fires before __post_init__, so this is the message.
        with self.assertRaises(ValueError) as cm:
            make_meta(exposure_period_start=date(2021, 1, 1))
        self.assertEqual(str(cm.exception), "Exposure period start date cannot be after end date")

    def test_date_order_setter_rejects_without_mutating(self):
        m = make_meta()
        with self.assertRaises(ValueError) as cm:
            m.exposure_period_start = date(2021, 1, 1)
        self.assertEqual(str(cm.exception), "Exposure period start date cannot be after end date")
        self.assertEqual(m.exposure_period_start, date(2020, 1, 1))
        with self.assertRaises(ValueError):
            m.exposure_period_end = date(2019, 1, 1)
        self.assertEqual(m.exposure_period_end, date(2020, 12, 31))

    def test_exposure_type_none_allowed(self):
        m = make_meta(exposure_type=None)
        self.assertIsNone(m.exposure_type)
        m.exposure_type = ExposureBasis.WRITTEN
        self.assertIs(m.exposure_type, ExposureBasis.WRITTEN)
        m.exposure_type = None
        self.assertEqual(ExposureMetaData.from_dict(m.to_dict()), m)

    def test_exposure_type_rejects_non_member(self):
        with self.assertRaises(TypeError):
            make_meta(exposure_type="EARNED")

    def test_wrong_types(self):
        with self.assertRaises(TypeError):
            make_meta(currency=5)

    def test_eq_repr_hash(self):
        a, b = make_meta(), make_meta()
        self.assertEqual(a, b)
        b.peril = "Fire"
        self.assertNotEqual(a, b)
        self.assertIsNone(ExposureMetaData.__hash__)
        self.assertTrue(repr(a).startswith("ExposureMetaData(exposure_id='E1', exposure_name='Exp'"))
        self.assertIn("exposure_type=<ExposureBasis.EARNED", repr(a))

    def test_to_dict_and_round_trips(self):
        m = make_meta(location="X", aggregate=True)
        d = m.to_dict()
        self.assertEqual(d["exposure_period_start"], "2020-01-01")
        self.assertEqual(d["exposure_type"], "EARNED")
        self.assertEqual(ExposureMetaData.from_dict(d), m)
        self.assertEqual(copy.deepcopy(m), m)
        self.assertEqual(pickle.loads(pickle.dumps(m)), m)

    def test_subclassable(self):
        class Sub(ExposureMetaData):
            pass

        s = Sub("a", "b", date(2020, 1, 1), date(2020, 1, 2), "USD")
        self.assertIsInstance(s, ExposureMetaData)
        self.assertIn("Sub(exposure_id=", repr(s))


class TestExposureValues(unittest.TestCase):
    def test_basic_and_int_coercion(self):
        v = ExposureValues(exposure_value=10, attachment_point=1, limit=2)
        self.assertIsInstance(v.exposure_value, float)
        self.assertEqual(v, ExposureValues(10.0, 1.0, 2.0))
        self.assertEqual(repr(v), "ExposureValues(exposure_value=10.0, attachment_point=1.0, limit=2.0)")

    def test_negative_construction_messages(self):
        with self.assertRaises(ValueError) as cm:
            ExposureValues(1, -1, -1)
        self.assertEqual(str(cm.exception), "attachment_point cannot be negative")
        with self.assertRaises(ValueError) as cm:
            ExposureValues(1, 1, -1)
        self.assertEqual(str(cm.exception), "limit cannot be negative")

    def test_negative_limit_setter_message(self):
        v = ExposureValues(1, 1, 1)
        with self.assertRaises(ValueError) as cm:
            v.limit = -5
        self.assertEqual(str(cm.exception), "limit cannot be negative")
        self.assertEqual(v.limit, 1.0)
        with self.assertRaises(ValueError) as cm:
            v.attachment_point = -5
        self.assertEqual(str(cm.exception), "attachment_point cannot be negative")

    def test_exposure_value_may_be_negative(self):
        self.assertEqual(ExposureValues(-1, 0, 0).exposure_value, -1.0)

    def test_round_trips(self):
        v = ExposureValues(5, 1, 2)
        self.assertEqual(ExposureValues.from_dict(v.to_dict()), v)
        self.assertEqual(copy.deepcopy(v), v)
        self.assertEqual(pickle.loads(pickle.dumps(v)), v)
        self.assertIsNone(ExposureValues.__hash__)


if __name__ == "__main__":
    unittest.main()
