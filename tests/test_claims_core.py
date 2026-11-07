import copy
import pickle
import unittest
from datetime import date

from pyre._core import ClaimDevelopmentHistory as CoreHistory
from pyre._core import ClaimsMetaData as CoreMeta
from pyre._core import Claim as CoreClaim
from pyre._core import Claims as CoreClaims
from pyre.claims.claims import Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData
from pyre.enums import ClaimYearType


def make_meta(**over):
    kw = dict(claim_id="C1", currency="GBP")
    kw.update(over)
    return ClaimsMetaData(**kw)


class TestClaimDevelopmentHistoryCore(unittest.TestCase):
    def test_is_rust_class(self):
        self.assertIs(ClaimDevelopmentHistory, CoreHistory)
        self.assertIs(ClaimsMetaData, CoreMeta)
        self.assertEqual(ClaimDevelopmentHistory.__module__, "pyre.claims.claims")

    def test_claim_id_int_coerced_to_str_and_bool_rejected(self):
        m = make_meta(claim_id=42)
        self.assertEqual(m.claim_id, "42")
        m.claim_id = 43
        self.assertEqual(m.claim_id, "43")
        with self.assertRaises(TypeError):
            make_meta(claim_id=True)
        with self.assertRaises(TypeError):
            m.claim_id = False
        self.assertEqual(m.claim_id, "43")

    def test_list_getters_return_copies_and_assignment_persists(self):
        h = ClaimDevelopmentHistory([1, 2], [1.0, 2.0], [3.0, 4.0])
        h.cumulative_dev_paid.append(99.0)
        h.development_months.append(9)
        h.cumulative_dev_incurred.append(9.0)
        self.assertEqual(h.cumulative_dev_paid, [1.0, 2.0])
        self.assertEqual(h.development_months, [1, 2])
        self.assertEqual(h.cumulative_dev_incurred, [3.0, 4.0])
        h.cumulative_dev_paid = [1.0, 2.0, 3.0]
        self.assertEqual(h.cumulative_dev_paid, [1.0, 2.0, 3.0])

    def test_defaults_and_int_coercion(self):
        h = ClaimDevelopmentHistory()
        self.assertEqual(
            (h.development_months, h.cumulative_dev_paid, h.cumulative_dev_incurred),
            ([], [], []),
        )
        h = ClaimDevelopmentHistory([1], [5], [7])
        self.assertEqual(h.cumulative_dev_paid, [5.0])
        self.assertIsInstance(h.cumulative_dev_paid[0], float)

    def test_lazy_length_check(self):
        h = ClaimDevelopmentHistory([1, 2], [1.0, 2.0], [1.0])
        with self.assertRaises(ValueError) as cm:
            _ = h.cumulative_reserved_amount
        self.assertEqual(
            str(cm.exception),
            "All development lists (months, paid, incurred) must have the same length.",
        )

    def test_incremental_dev_static(self):
        self.assertEqual(ClaimDevelopmentHistory.incremental_dev([2.0, 5.0, 9.0]), [2.0, 3.0, 4.0])
        h = ClaimDevelopmentHistory([1, 2], [1.0, 3.0], [2.0, 5.0])
        self.assertEqual(h.incremental_dev(h.cumulative_dev_paid), [1.0, 2.0])

    def test_empty_and_mismatch_error_parity(self):
        with self.assertRaisesRegex(IndexError, "list index out of range"):
            ClaimDevelopmentHistory.incremental_dev([])
        empty = ClaimDevelopmentHistory()
        with self.assertRaises(IndexError):
            _ = empty.incremental_dev_paid
        self.assertEqual(empty.latest_reserved_amount, 0.0)
        self.assertIsNone(empty.mean_payment_duration)
        # guarded on paid only: non-empty paid, empty incurred -> IndexError
        with self.assertRaisesRegex(IndexError, "list index out of range"):
            _ = ClaimDevelopmentHistory([1], [1.0], []).latest_reserved_amount
        # empty paid, non-empty incurred -> 0.0 default
        self.assertEqual(ClaimDevelopmentHistory([1], [], [2.0]).latest_reserved_amount, 0.0)

    def test_properties(self):
        h = ClaimDevelopmentHistory([1, 2, 3], [1000, 2000, 3000], [1500, 2500, 3500])
        self.assertEqual(h.cumulative_reserved_amount, [500.0, 500.0, 500.0])
        self.assertEqual(h.latest_paid, 3000.0)
        self.assertEqual(h.latest_incurred, 3500.0)
        self.assertEqual(h.latest_reserved_amount, 500.0)
        self.assertEqual(h.latest_development_month, 3)
        self.assertEqual(h.mean_payment_duration, 2.0)

    def test_eq_repr_hash_pickle(self):
        a = ClaimDevelopmentHistory([1], [1.0], [2.0])
        self.assertEqual(a, ClaimDevelopmentHistory([1], [1.0], [2.0]))
        self.assertNotEqual(a, ClaimDevelopmentHistory([1], [1.0], [3.0]))
        self.assertNotEqual(a, 1)
        self.assertEqual(
            repr(a),
            "ClaimDevelopmentHistory(development_months=[1], cumulative_dev_paid=[1.0], "
            "cumulative_dev_incurred=[2.0])",
        )
        with self.assertRaises(TypeError):
            hash(a)
        self.assertEqual(pickle.loads(pickle.dumps(a)), a)
        self.assertEqual(copy.deepcopy(a), a)
        self.assertEqual(ClaimDevelopmentHistory.from_dict(a.to_dict()), a)

    def test_wrong_types(self):
        with self.assertRaises(TypeError):
            ClaimDevelopmentHistory("abc")


class TestClaimsMetaDataCore(unittest.TestCase):
    def test_defaults(self):
        m = make_meta()
        self.assertEqual(m.contract_limit, 0.0)
        self.assertEqual(m.contract_deductible, 0.0)
        self.assertIs(m.claim_in_xs_of_deductible, False)
        self.assertIs(m.claim_year_basis, ClaimYearType.ACCIDENT_YEAR)
        for f in ("loss_date", "policy_inception_date", "report_date"):
            self.assertEqual(getattr(m, f), date(1900, 1, 1))
        self.assertIsNone(m.line_of_business)
        self.assertEqual(m.status, "Open")

    def test_meta_equality_fieldwise(self):
        self.assertEqual(make_meta(), make_meta())
        self.assertNotEqual(make_meta(), make_meta(currency="USD"))
        self.assertNotEqual(make_meta(), make_meta(status=None))
        self.assertNotEqual(make_meta(), 1)
        with self.assertRaises(TypeError):
            hash(make_meta())

    def test_claim_year_basis_rejects_non_enum(self):
        m = make_meta()
        with self.assertRaises(TypeError):
            m.claim_year_basis = "ACCIDENT_YEAR"

        class Dummy:
            pass

        with self.assertRaises(TypeError):
            m.claim_year_basis = Dummy()
        with self.assertRaises(TypeError):
            make_meta(claim_year_basis=1)
        self.assertIs(m.claim_year_basis, ClaimYearType.ACCIDENT_YEAR)

    def test_modelling_year(self):
        m = make_meta(
            loss_date=date(2020, 1, 1),
            policy_inception_date=date(2019, 1, 1),
            report_date=date(2021, 1, 1),
        )
        self.assertEqual(m.modelling_year, 2020)
        m.claim_year_basis = ClaimYearType.UNDERWRITING_YEAR
        self.assertEqual(m.modelling_year, 2019)
        m.claim_year_basis = ClaimYearType.REPORTED_YEAR
        self.assertEqual(m.modelling_year, 2021)

    def test_setters_and_coercion(self):
        m = make_meta(contract_limit=5)
        self.assertIsInstance(m.contract_limit, float)
        m.contract_deductible = 3
        self.assertEqual(m.contract_deductible, 3.0)
        m.line_of_business = "Prop"
        m.line_of_business = None
        m.status = None
        self.assertIsNone(m.status)
        with self.assertRaises(TypeError):
            m.loss_date = "2020-01-01"

    def test_repr_dict_pickle(self):
        m = make_meta(
            line_of_business="Prop",
            claim_year_basis=ClaimYearType.REPORTED_YEAR,
            loss_date=date(2020, 2, 3),
        )
        self.assertTrue(repr(m).startswith("ClaimsMetaData(claim_id='C1', currency='GBP', "))
        self.assertIn("claim_year_basis=<ClaimYearType.REPORTED_YEAR: ", repr(m))
        d = m.to_dict()
        self.assertEqual(d["claim_year_basis"], "REPORTED_YEAR")
        self.assertEqual(d["loss_date"], "2020-02-03")
        self.assertEqual(list(d)[:2], ["claim_id", "currency"])
        self.assertEqual(ClaimsMetaData.from_dict(d), m)
        self.assertEqual(pickle.loads(pickle.dumps(m)), m)
        self.assertEqual(copy.deepcopy(m), m)


class TestClaimAndClaims(unittest.TestCase):
    def hist(self):
        return ClaimDevelopmentHistory([12, 24], [50.0, 120.0], [80.0, 150.0])

    def test_is_rust_class(self):
        self.assertIs(Claim, CoreClaim)
        self.assertIs(Claims, CoreClaims)
        self.assertEqual(Claim.__module__, "pyre.claims.claims")

    def test_meta_identity_and_live_edit_before_first_access(self):
        meta = make_meta(contract_limit=100.0)
        h = self.hist()
        c = Claim(claims_meta_data=meta, claims_development_history=h)
        self.assertIs(c.claims_meta_data, meta)
        meta.contract_limit = 60.0
        self.assertEqual(c.capped_claim_development_history.cumulative_dev_paid, [50.0, 60.0])
        # cache: later edits do not invalidate
        meta.contract_limit = 10.0
        self.assertEqual(c.capped_claim_development_history.cumulative_dev_paid, [50.0, 60.0])
        self.assertIs(c.capped_claim_development_history, c.capped_claim_development_history)
        with self.assertRaises(AttributeError):
            c.claims_meta_data = meta

    def test_uncapped_and_capped_values(self):
        meta = make_meta(contract_limit=100.0, contract_deductible=20.0)
        c = Claim(meta, self.hist())
        self.assertEqual(c.uncapped_claim_development_history.cumulative_dev_paid, [30.0, 100.0])
        self.assertEqual(c.uncapped_claim_development_history.cumulative_dev_incurred, [60.0, 130.0])
        self.assertEqual(c.capped_claim_development_history.cumulative_dev_incurred, [60.0, 100.0])
        self.assertEqual(c.capped_claim_development_history.development_months, [12, 24])
        xs = Claim(make_meta(contract_limit=1e9, contract_deductible=20.0,
                             claim_in_xs_of_deductible=True), self.hist())
        self.assertEqual(xs.uncapped_claim_development_history.cumulative_dev_paid, [50.0, 120.0])

    def test_repr(self):
        c = Claim(make_meta(contract_limit=100.0, loss_date=date(2021, 5, 1)), self.hist())
        self.assertEqual(
            repr(c),
            "claim_id=C1,modelling_year=2021,latest_incurred=150.0,latest_capped_incurred=100.0",
        )

    def test_wrong_types_and_identity_eq(self):
        with self.assertRaises(TypeError):
            Claim("x", self.hist())
        with self.assertRaises(TypeError):
            Claim(make_meta(), "x")
        c = Claim(make_meta(), self.hist())
        d = Claim(make_meta(), self.hist())
        self.assertNotEqual(c, d)
        self.assertEqual(c, c)

    def test_live_edit_through_container_and_shared_meta(self):
        meta = make_meta(contract_limit=100.0)
        c1 = Claim(meta, self.hist())
        c2 = Claim(meta, self.hist())
        claims = Claims([c1, c2])
        claims[0].claims_meta_data.contract_limit = 5.0
        self.assertEqual(claims[1].claims_meta_data.contract_limit, 5.0)
        self.assertEqual(meta.contract_limit, 5.0)
        self.assertIs(claims[0], c1)
        self.assertEqual(claims[0].capped_claim_development_history.latest_paid, 5.0)

    def test_subclass_identity_through_container(self):
        class MyClaim(Claim):
            pass

        class MyClaims(Claims):
            pass

        c1, c2, c3 = (MyClaim(make_meta(claim_id=f"C{i}"), self.hist()) for i in range(3))
        cs = MyClaims([c1, c2, c3])
        self.assertIs(type(cs[0:2]), MyClaims)
        self.assertEqual(len(cs[0:2]), 2)
        self.assertIs(type(cs[0]), MyClaim)
        self.assertIs(cs[0], c1)
        self.assertEqual(list(cs), [c1, c2, c3])
        self.assertTrue(all(a is b for a, b in zip(cs, [c1, c2, c3])))
        self.assertIs(cs[::-1][0], c3)

    def test_negative_index_and_out_of_range(self):
        c1, c2 = Claim(make_meta(), self.hist()), Claim(make_meta(claim_id="C2"), self.hist())
        cs = Claims([c1, c2])
        self.assertIs(cs[-1], c2)
        self.assertIs(cs[-2], c1)
        with self.assertRaises(IndexError):
            cs[2]
        with self.assertRaises(IndexError):
            cs[-3]
        self.assertEqual(len(cs[5:]), 0)

    def test_append_len_iter_repr_setter(self):
        c1 = Claim(make_meta(loss_date=date(2020, 1, 1)), self.hist())
        cs = Claims([])
        self.assertEqual(len(cs), 0)
        self.assertEqual(repr(cs), "Claims([])")
        cs.append(c1)
        self.assertEqual(len(cs), 1)
        self.assertEqual(repr(cs), f"Claims([{c1!r}])")
        with self.assertRaises(TypeError):
            cs.append("nope")
        c2 = Claim(make_meta(claim_id="C2"), self.hist())
        cs.claims = [c2]
        self.assertIs(cs.claims[0], c2)
        self.assertEqual(len(cs), 1)
        with self.assertRaises(TypeError):
            Claims(["x"])

    def test_aggregates(self):
        a = Claim(make_meta(loss_date=date(2021, 1, 1), currency="GBP"), self.hist())
        b = Claim(make_meta(loss_date=date(2019, 1, 1), currency="USD"),
                  ClaimDevelopmentHistory([6, 12], [1.0, 2.0], [1.0, 2.0]))
        c = Claim(make_meta(loss_date=date(2021, 6, 1), currency="GBP"), self.hist())
        cs = Claims([a, b, c])
        self.assertEqual(cs.modelling_years, [2019, 2021])
        self.assertEqual(cs.development_periods, [[6, 12], [12, 24]])
        self.assertEqual(cs.currencies, {"GBP", "USD"})
        self.assertIsInstance(cs.currencies, set)

    def test_dict_pickle_deepcopy(self):
        meta = make_meta(contract_limit=100.0, claim_year_basis=ClaimYearType.REPORTED_YEAR)
        c = Claim(meta, self.hist())
        d = c.to_dict()
        self.assertEqual(list(d), ["claims_meta_data", "claims_development_history"])
        self.assertEqual(d["claims_meta_data"], meta.to_dict())
        # raw (uncapped-by-limit) history is serialised
        self.assertEqual(d["claims_development_history"]["cumulative_dev_paid"], [50.0, 120.0])
        c2 = Claim.from_dict(d)
        self.assertEqual(c2.claims_meta_data, meta)
        cs = Claims([c, Claim(make_meta(claim_id="C2"), self.hist())])
        cd = cs.to_dict()
        self.assertEqual(list(cd), ["claims"])
        self.assertEqual(len(cd["claims"]), 2)
        for obj in (cs, c):
            for clone in (pickle.loads(pickle.dumps(obj)), copy.deepcopy(obj)):
                self.assertEqual(clone.to_dict(), obj.to_dict())
        self.assertEqual(Claims([]).to_dict(), {"claims": []})
        self.assertEqual(len(Claims.from_dict({"claims": []})), 0)


if __name__ == "__main__":
    unittest.main()
