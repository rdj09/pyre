import copy
import pickle
import unittest
from datetime import date

from pyre import _core
from pyre.claims.claims import Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData
from pyre.claims.triangles import CurveType, Triangle
from pyre.enums import CurveType as EnumsCurveType


def make_claim(year, months, paid, incurred, limit=1e12):
    meta = ClaimsMetaData(
        claim_id=f"C{year}{months[0]}",
        currency="GBP",
        contract_limit=limit,
        loss_date=date(year, 6, 1),
        policy_inception_date=date(year, 1, 1),
    )
    return Claim(meta, ClaimDevelopmentHistory(months, paid, incurred))


class TestTriangleCore(unittest.TestCase):
    def test_is_rust_class(self):
        self.assertIs(Triangle, _core.Triangle)
        self.assertEqual(Triangle.__module__, "pyre.claims.triangles")

    def test_curve_type_import_paths(self):
        self.assertIs(EnumsCurveType, CurveType)
        self.assertEqual(
            [(m.name, m.value) for m in CurveType],
            [("EXPONENTIAL", 1), ("POWER", 2), ("WEIBULL", 3), ("INVERSE_POWER", 4), ("OTHER", 5)],
        )

    def test_absent_vs_none_cells_round_trip(self):
        data = {2020: {1: 1.0, 2: None}, 2021: {1: 2.0}}
        t = Triangle(triangle=data)
        self.assertEqual(t.triangle, data)
        self.assertEqual(list(t.triangle[2020]), [1, 2])
        self.assertNotIn(2, t.triangle[2021])
        self.assertIsNone(t[2021, 2])
        self.assertEqual(t.origin_years, [2020, 2021])
        self.assertEqual(t.dev_periods, [1, 2])

    def test_triangle_getter_is_copy(self):
        t = Triangle({2020: {1: 1.0}})
        t.triangle[2020][1] = 99.0
        t.triangle[2030] = {}
        self.assertEqual(t.triangle, {2020: {1: 1.0}})
        t.origin_years.append(1)
        self.assertEqual(t.origin_years, [2020])
        t.origin_years = [2019, 2020]
        self.assertEqual(t.origin_years, [2019, 2020])

    def test_insertion_order_preserved(self):
        t = Triangle({2021: {3: 1.0, 1: 2.0}, 2020: {2: 5.0}})
        self.assertEqual(list(t.triangle), [2021, 2020])
        self.assertEqual(list(t.triangle[2021]), [3, 1])
        self.assertEqual(t.origin_years, [2020, 2021])
        self.assertEqual(t.dev_periods, [1, 2, 3])

    def test_validation_messages(self):
        with self.assertRaises(ValueError) as cm:
            Triangle({"a": {1: 1.0}})
        self.assertEqual(str(cm.exception), "Origin year must be an integer, got <class 'str'>")
        with self.assertRaises(ValueError) as cm:
            Triangle({2020: {1.5: 1.0}})
        self.assertEqual(
            str(cm.exception), "Development period must be an integer, got <class 'float'>"
        )
        with self.assertRaises(ValueError) as cm:
            Triangle({2020: {1: "x"}})
        self.assertEqual(
            str(cm.exception), "Triangle values must be numeric or None, got <class 'str'>"
        )

    def test_repr_str(self):
        t = Triangle({2020: {1: 1.0, 2: 2.5}, 2021: {1: 3.0}})
        self.assertEqual(repr(t), "Triangle(origin_years=[2020, 2021], dev_periods=[1, 2])")
        self.assertEqual(
            str(t), "Origin Year | Dev 1 | Dev 2\n2020 | 1.00 | 2.50\n2021 | 3.00 | N/A"
        )
        self.assertEqual(str(Triangle()), "Empty Triangle")

    def test_setitem_extends_axes(self):
        t = Triangle({2020: {1: 1.0}})
        t[2019, 3] = 4.0
        t.set_value(2020, 2, 5.0)
        self.assertEqual(t.origin_years, [2019, 2020])
        self.assertEqual(t.dev_periods, [1, 2, 3])
        self.assertEqual(t.get_value(2019, 3), 4.0)
        self.assertEqual(list(t.triangle), [2020, 2019])
        self.assertIsNone(t[1900, 1])

    def test_diagonal_incremental_cumulative(self):
        t = Triangle({2020: {1: 10.0, 2: 15.0, 3: 18.0}, 2021: {1: 20.0, 2: None, 3: 30.0}})
        self.assertEqual(t.get_latest_diagonal(), {2020: 18.0, 2021: 30.0})
        inc = t.to_incremental()
        self.assertEqual(
            inc.triangle,
            {2020: {1: 10.0, 2: 5.0, 3: 3.0}, 2021: {1: 20.0, 2: None, 3: 10.0}},
        )
        self.assertEqual(inc.to_cumulative().triangle[2020], t.triangle[2020])

    def test_age_to_age(self):
        t = Triangle({2020: {1: 10.0, 2: 15.0, 3: 18.0}, 2021: {1: 20.0, 2: 24.0}})
        f = t.calculate_age_to_age_factors()
        self.assertEqual(f, {2020: {1: 1.5, 2: 1.2}, 2021: {1: 1.2}})
        self.assertEqual(t.get_average_age_to_age_factors(), {1: 1.35, 2: 1.2})
        v = t.get_average_age_to_age_factors("volume")
        self.assertAlmostEqual(v[1], 39 / 30)
        self.assertEqual(t.get_average_age_to_age_factors("bogus"), {})

    def test_fit_and_pattern(self):
        t = Triangle(
            {
                2018: {1: 100.0, 2: 150.0, 3: 175.0, 4: 185.0},
                2019: {1: 110.0, 2: 160.0, 3: 186.0},
                2020: {1: 120.0, 2: 170.0},
                2021: {1: 130.0},
            }
        )
        params, metrics = t.fit_curve(CurveType.EXPONENTIAL)
        self.assertEqual(list(params), ["a", "b"])
        self.assertEqual(
            list(metrics),
            [
                "r_squared",
                "proportion_positive",
                "proportion_outside_range",
                "mean_residual",
                "std_residual",
            ],
        )
        pat = t.get_selected_development_pattern(CurveType.EXPONENTIAL, tail_factor=1.1)
        self.assertEqual(list(pat), [4, 3, 2, 1])
        self.assertAlmostEqual(pat[4], 1.1)
        by_oy = t.get_selected_development_pattern_by_origin_year(CurveType.EXPONENTIAL)
        self.assertEqual(list(by_oy), [2018, 2019, 2020, 2021])
        with self.assertRaises(ValueError) as cm:
            t.fit_curve(CurveType.OTHER)
        self.assertEqual(str(cm.exception), "Unknown curve type: CurveType.OTHER")
        with self.assertRaises(ValueError) as cm:
            t.fit_curve("EXPONENTIAL")
        self.assertEqual(str(cm.exception), "Unknown curve type: EXPONENTIAL")

    def test_fit_error_propagation(self):
        t = Triangle({2020: {1: 10.0, 2: 15.0}})
        with self.assertRaises(ZeroDivisionError) as cm:
            t.fit_curve(CurveType.EXPONENTIAL)
        self.assertEqual(str(cm.exception), "float division by zero")

    def test_from_claims_uses_capped_history(self):
        claims = Claims(
            [
                make_claim(2020, [12, 24], [50.0, 80.0], [60.0, 130.0], limit=100.0),
                make_claim(2020, [12, 24], [10.0, 20.0], [10.0, 20.0]),
                make_claim(2021, [12], [5.0], [7.0]),
            ]
        )
        inc = Triangle.from_claims(claims)
        self.assertEqual(inc.triangle, {2020: {12: 70.0, 24: 120.0}, 2021: {12: 7.0}})
        self.assertEqual(inc.origin_years, [2020, 2021])
        self.assertEqual(inc.dev_periods, [12, 24])
        paid = Triangle.from_claims(claims, value_type="paid")
        self.assertEqual(paid.triangle, {2020: {12: 60.0, 24: 100.0}, 2021: {12: 5.0}})
        with self.assertRaises(ValueError) as cm:
            Triangle.from_claims(claims, "reserved")
        self.assertEqual(
            str(cm.exception), "value_type must be 'incurred' or 'paid', got 'reserved'"
        )

    def test_from_claims_empty(self):
        t = Triangle.from_claims(Claims([]))
        self.assertEqual((t.triangle, t.origin_years, t.dev_periods), ({}, [], []))

    def test_to_dict_from_dict_pickle_identity_eq(self):
        t = Triangle({2020: {1: 1.0, 2: None}, 2021: {1: 2.0}})
        d = t.to_dict()
        self.assertEqual(
            d,
            {
                "triangle": {2020: {1: 1.0, 2: None}, 2021: {1: 2.0}},
                "origin_years": [2020, 2021],
                "dev_periods": [1, 2],
            },
        )
        for t2 in (Triangle.from_dict(d), pickle.loads(pickle.dumps(t)), copy.deepcopy(t)):
            self.assertEqual(t2.to_dict(), d)
        self.assertNotEqual(t, Triangle.from_dict(d))
        self.assertEqual(t, t)
        s = Triangle.from_dict(
            {"triangle": {"2020": {"1": 1.0}}, "origin_years": [2020], "dev_periods": [1]}
        )
        self.assertEqual(s.triangle, {2020: {1: 1.0}})

    def test_subclass(self):
        class MyTri(Triangle):
            pass

        t = MyTri({2020: {1: 1.0}})
        self.assertIsInstance(t, MyTri)
        self.assertIsInstance(MyTri.from_claims(Claims([])), MyTri)


if __name__ == "__main__":
    unittest.main()
