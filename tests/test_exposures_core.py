import copy
import pickle
import unittest
from datetime import date, timedelta

from pyre.enums import ExposureBasis
from pyre._core import Exposure as CoreExposure
from pyre._core import Exposures as CoreExposures
from pyre.exposures.exposures import Exposure, ExposureMetaData, Exposures, ExposureValues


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

    def test_exposure_id_int_coerced_to_str_and_bool_rejected(self):
        m = make_meta(exposure_id=5)
        self.assertEqual(m.exposure_id, "5")
        m.exposure_id = 6
        self.assertEqual(m.exposure_id, "6")
        with self.assertRaises(TypeError):
            make_meta(exposure_id=True)
        with self.assertRaises(TypeError):
            m.exposure_id = False
        self.assertEqual(m.exposure_id, "6")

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

    def test_rejected_attachment_leaves_old_value(self):
        v = ExposureValues(1, 7, 1)
        with self.assertRaises(ValueError):
            v.attachment_point = -1
        self.assertEqual(v.attachment_point, 7.0)


class TestMetaTypeSetter(unittest.TestCase):
    def test_exposure_type_setter_non_member_leaves_field(self):
        m = make_meta()
        with self.assertRaises(TypeError):
            m.exposure_type = "X"
        self.assertIs(m.exposure_type, ExposureBasis.EARNED)


def make_exposure(i="E1", **kw):
    over = {k: kw.pop(k) for k in list(kw) if k.startswith("exposure_period") or k in (
        "aggregate", "exposure_type", "currency")}
    return Exposure(make_meta(exposure_id=i, **over), ExposureValues(**{
        "exposure_value": 1000.0, "attachment_point": 0.0, "limit": 10.0, **kw}))


class TestExposureMaths(unittest.TestCase):
    def test_is_rust_class(self):
        self.assertIs(Exposure, CoreExposure)
        self.assertIs(Exposures, CoreExposures)
        self.assertEqual(Exposure.__module__, "pyre.exposures.exposures")

    def test_parallelogram_half_at_period_end(self):
        e = make_exposure(aggregate=True)
        self.assertEqual(e._earned_pct(date(2020, 12, 31)), 0.5)

    def test_parallelogram_matches_python_formula(self):
        e = make_exposure(aggregate=True)
        T = 365
        for days in (1, 100, 365, 366, 500, 729, 730, 800):
            t = days
            want = (t * t) / (2.0 * T * T) if t <= T else 1.0 - ((2 * T - t) ** 2) / (2.0 * T * T)
            if t >= 2 * T:
                want = 1.0
            self.assertEqual(e._earned_pct(date(2020, 1, 1) + timedelta(days=days)), want)

    def test_linear_earned_clamped(self):
        e = make_exposure()
        self.assertEqual(e._earned_pct(date(2019, 1, 1)), 0.0)
        self.assertEqual(e._earned_pct(date(2030, 1, 1)), 1.0)
        self.assertEqual(e._earned_pct(date(2020, 7, 1)), 182 / 365)
        self.assertEqual(e.earned_exposure_value(date(2020, 7, 1)), 1000.0 * (182 / 365))

    def test_zero_term_earned_zero(self):
        for agg in (False, True):
            e = make_exposure(
                aggregate=agg,
                exposure_period_start=date(2020, 1, 1),
                exposure_period_end=date(2020, 1, 1),
            )
            self.assertEqual(e._earned_pct(date(2021, 1, 1)), 0.0)
            self.assertEqual(e.earned_exposure_value(date(2021, 1, 1)), 0.0)

    def test_written_when_earned_pct_zero_returns_value(self):
        e = make_exposure()
        self.assertEqual(e.written_exposure_value(date(2019, 1, 1)), 1000.0)
        self.assertEqual(e.written_exposure_value(date(2020, 7, 1)), 1000.0 / (182 / 365))

    def test_written_basis_returns_value(self):
        e = make_exposure(exposure_type=ExposureBasis.WRITTEN)
        self.assertEqual(e.written_exposure_value(date(2020, 7, 1)), 1000.0)
        e = make_exposure(exposure_type=None)
        self.assertEqual(e.written_exposure_value(date(2020, 7, 1)), 1000.0)

    def test_repr_modelling_year_and_identity(self):
        meta = make_meta(exposure_name="it's")
        vals = ExposureValues(1, 0, 1)
        e = Exposure(exposure_meta=meta, exposure_values=vals)
        self.assertEqual(repr(e), "Exposure(id='E1', name=\"it's\")")
        self.assertEqual(e.modelling_year, 2020)
        self.assertIs(e.exposure_meta, meta)
        self.assertIs(e.exposure_values, vals)
        meta.exposure_period_start = date(2019, 6, 1)
        self.assertEqual(e.modelling_year, 2019)

    def test_exposure_round_trips(self):
        e = make_exposure(aggregate=True)
        d = e.to_dict()
        self.assertEqual(set(d), {"exposure_meta", "exposure_values"})
        for r in (Exposure.from_dict(d), copy.deepcopy(e), pickle.loads(pickle.dumps(e))):
            self.assertEqual(r.exposure_meta, e.exposure_meta)
            self.assertEqual(r.exposure_values, e.exposure_values)
        self.assertNotEqual(Exposure.from_dict(d), e)  # identity equality


class TestExposures(unittest.TestCase):
    def setUp(self):
        self.e1 = make_exposure("A", currency="USD")
        self.e2 = make_exposure(
            "B",
            currency="GBP",
            exposure_period_start=date(2021, 1, 1),
            exposure_period_end=date(2021, 12, 31),
        )
        self.es = Exposures([self.e1, self.e2])

    def test_basic_container(self):
        self.assertEqual(len(self.es), 2)
        self.assertIs(self.es[0], self.e1)
        self.assertIs(self.es[-1], self.e2)
        self.assertEqual(list(self.es), [self.e1, self.e2])
        with self.assertRaises(IndexError):
            self.es[2]
        with self.assertRaises(TypeError):
            self.es["a"]
        self.es.append(self.e1)
        self.assertEqual(len(self.es), 3)
        with self.assertRaises(TypeError):
            self.es.append("x")
        self.assertEqual(repr(Exposures([self.e1])), f"Exposures([{self.e1!r}])")

    def test_properties(self):
        self.assertEqual(self.es.modelling_years, [2020, 2021])
        self.assertEqual(self.es.currencies, {"USD", "GBP"})
        self.assertEqual(self.es.exposure_ids, ["A", "B"])

    def test_exposures_getter_copies_setter_persists(self):
        self.es.exposures.append(self.e1)
        self.assertEqual(len(self.es), 2)
        self.es.exposures = [self.e2]
        self.assertEqual(len(self.es), 1)

    def test_exposures_slice_type(self):
        class MyExposures(Exposures):
            pass

        sub = MyExposures([self.e1, self.e2])[0:1]
        self.assertIsInstance(sub, MyExposures)
        self.assertIs(sub[0], self.e1)
        self.assertIs(type(self.es[::-1]), Exposures)
        self.assertEqual(self.es[::-1].exposure_ids, ["B", "A"])

    def test_live_edit_through_container(self):
        self.es[0].exposure_values.limit = 77.0
        self.assertEqual(self.e1.exposure_values.limit, 77.0)

    def test_round_trips(self):
        d = self.es.to_dict()
        self.assertEqual(list(d), ["exposures"])
        for r in (Exposures.from_dict(d), copy.deepcopy(self.es), pickle.loads(pickle.dumps(self.es))):
            self.assertEqual(r.exposure_ids, ["A", "B"])
        empty = Exposures([])
        self.assertEqual(len(pickle.loads(pickle.dumps(empty))), 0)


if __name__ == "__main__":
    unittest.main()
