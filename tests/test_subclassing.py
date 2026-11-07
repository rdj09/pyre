"""Ruling 16: the standard Python subclass idiom works on every Rust pyclass.

(a) ``super().__init__(same args)`` is accepted (no-op ``__init__`` on the base);
(b) a subclass ``__init__`` may take extra constructor args (``__new__`` ignores
    trailing extras, but only for Python subclasses);
(c) the base class itself still rejects unexpected args with PyO3's TypeError text.
"""

import unittest
from datetime import date

from pyre import (
    Claim,
    ClaimDevelopmentHistory,
    Claims,
    ClaimsMetaData,
    Exposure,
    ExposureMetaData,
    Exposures,
    ExposureValues,
    IBNERPatternExtractor,
    RIContract,
    RIContractMetadata,
    RILayer,
    Trending,
    Triangle,
)
from pyre.enums import ClaimTriggerBasis, ContractType, IndexationClauseType


def _history():
    return ClaimDevelopmentHistory([12, 24], [1.0, 2.0], [3.0, 4.0])


def _cmeta():
    return ClaimsMetaData("C1", "GBP")


def _claim():
    return Claim(_cmeta(), _history())


def _emeta():
    return ExposureMetaData("E1", "Exp", date(2020, 1, 1), date(2020, 12, 31), "GBP")


def _evalues():
    return ExposureValues(100.0, 0.0, 1000.0)


def _exposure():
    return Exposure(_emeta(), _evalues())


def _layer_args():
    return (
        1, "L1", ContractType.EXCESS_OF_LOSS, 100.0, 500.0, 0.0, 1000.0, ["A"], [1.0],
        1000.0, 0.5, 0.4, 1, {1: 1.0},
    )


def _rmeta():
    return RIContractMetadata(
        "K1", "d", "c", ClaimTriggerBasis.RAD, IndexationClauseType.FIC, 0.05,
        date(2025, 1, 1), date(2025, 12, 31), {"GBP": 1.0},
    )


def _triangle():
    return Triangle({2020: {12: 100.0, 24: 150.0}, 2021: {12: 120.0}})


# class -> (factory for positional ctor args, expected base-class "too many" message
# for one extra positional arg)
CASES = {
    ClaimDevelopmentHistory: (
        lambda: ([12], [1.0], [2.0]),
        "ClaimDevelopmentHistory.__new__() takes from 0 to 3 positional arguments but 4 were given",
    ),
    ClaimsMetaData: (
        lambda: ("C1", "GBP"),
        "ClaimsMetaData.__new__() takes from 2 to 11 positional arguments but 12 were given",
    ),
    Claim: (
        lambda: (_cmeta(), _history()),
        "Claim.__new__() takes 2 positional arguments but 3 were given",
    ),
    Claims: (lambda: ([_claim()],), "Claims.__new__() takes 1 positional arguments but 2 were given"),
    ExposureMetaData: (
        lambda: ("E1", "Exp", date(2020, 1, 1), date(2020, 12, 31), "GBP"),
        "ExposureMetaData.__new__() takes from 5 to 12 positional arguments but 13 were given",
    ),
    ExposureValues: (
        lambda: (100.0, 0.0, 1000.0),
        "ExposureValues.__new__() takes 3 positional arguments but 4 were given",
    ),
    Exposure: (
        lambda: (_emeta(), _evalues()),
        "Exposure.__new__() takes 2 positional arguments but 3 were given",
    ),
    Exposures: (
        lambda: ([_exposure()],),
        "Exposures.__new__() takes 1 positional arguments but 2 were given",
    ),
    RILayer: (
        _layer_args,
        "RILayer.__new__() takes from 14 to 18 positional arguments but 19 were given",
    ),
    RIContractMetadata: (
        lambda: (
            "K1", "d", "c", ClaimTriggerBasis.RAD, IndexationClauseType.FIC, 0.05,
            date(2025, 1, 1), date(2025, 12, 31), {"GBP": 1.0},
        ),
        "RIContractMetadata.__new__() takes 9 positional arguments but 10 were given",
    ),
    RIContract: (
        lambda: (_rmeta(), [RILayer(*_layer_args())]),
        "RIContract.__new__() takes 2 positional arguments but 3 were given",
    ),
    Trending: (
        lambda: ({2021: 0.8, 2022: 1.0},),
        "Trending.__new__() takes from 1 to 4 positional arguments but 5 were given",
    ),
    Triangle: (
        lambda: ({2020: {12: 100.0}},),
        "Triangle.__new__() takes from 0 to 3 positional arguments but 4 were given",
    ),
    IBNERPatternExtractor: (
        lambda: (_triangle(),),
        "IBNERPatternExtractor.__new__() takes 1 positional arguments but 2 were given",
    ),
}


def _full_args(cls, factory):
    """Fill every optional positional slot so one more positional arg is an 'extra'."""
    args = factory()
    fillers = {
        ClaimDevelopmentHistory: (),
        ClaimsMetaData: (0.0, 0.0, False, None, None, None, None, None, "Open"),
        ExposureMetaData: (False, None, None, None, None, None, None),
        RILayer: (1.0, None, None, None),
        Trending: (None, None, None),
        Triangle: (None, None),
    }
    return args + fillers.get(cls, ())


class TestSuperInitSameArgs(unittest.TestCase):
    def test_every_pyclass(self):
        for base, (factory, _) in CASES.items():
            with self.subTest(cls=base.__name__):

                class Sub(base):  # type: ignore[misc, valid-type]
                    def __init__(self, *args):
                        super().__init__(*args)
                        self.tag = "sub"

                obj = Sub(*factory())
                self.assertIsInstance(obj, base)
                self.assertIs(type(obj), Sub)
                self.assertEqual(obj.tag, "sub")


class TestSubclassExtraArg(unittest.TestCase):
    def test_every_pyclass_extra_positional_and_keyword(self):
        for base, (factory, _) in CASES.items():
            with self.subTest(cls=base.__name__):

                class Sub(base):  # type: ignore[misc, valid-type]
                    def __init__(self, *args, note="default"):
                        super().__init__(*args)
                        self.note = note

                full = _full_args(base, factory)

                class SubPos(base):  # type: ignore[misc, valid-type]
                    def __init__(self, *args):
                        super().__init__(*args[:-1])
                        self.extra = args[-1]

                self.assertEqual(Sub(*factory(), note="hello").note, "hello")
                self.assertEqual(SubPos(*full, "extra").extra, "extra")

    def test_claim_extra_arg_stored_and_fields_work(self):
        class TaggedClaim(Claim):
            def __init__(self, meta, hist, tag):
                super().__init__(meta, hist)
                self.tag = tag

        c = TaggedClaim(_cmeta(), _history(), "large")
        self.assertEqual(c.tag, "large")
        self.assertEqual(c.claims_meta_data.claim_id, "C1")
        self.assertIs(Claims([c])[0], c)

    def test_layer_and_triangle_extra_arg(self):
        class NamedLayer(RILayer):
            def __init__(self, *args, label):
                super().__init__(*args)
                self.label = label

        layer = NamedLayer(*_layer_args(), label="top")
        self.assertEqual((layer.label, layer.layer_name), ("top", "L1"))

        # Triangle's optional params are positional, so a positional extra would land in
        # `origin_years`; extras must come after ALL base positional slots or by keyword.
        class SourcedTriangle(Triangle):
            def __init__(self, data, *, source):
                super().__init__(data)
                self.source = source

        tri = SourcedTriangle({2020: {12: 1.0}}, source="ledger")
        self.assertEqual(tri.source, "ledger")
        self.assertEqual(tri.triangle, {2020: {12: 1.0}})


class TestBaseClassStillStrict(unittest.TestCase):
    def test_extra_positional_rejected_with_pyo3_text(self):
        for base, (factory, msg) in CASES.items():
            with self.subTest(cls=base.__name__):
                with self.assertRaises(TypeError) as cm:
                    base(*_full_args(base, factory), "extra")
                self.assertEqual(str(cm.exception), msg)

    def test_unknown_keyword_rejected_with_pyo3_text(self):
        for base, (factory, _) in CASES.items():
            with self.subTest(cls=base.__name__):
                with self.assertRaises(TypeError) as cm:
                    base(*factory(), bogus=1)
                self.assertEqual(
                    str(cm.exception),
                    f"{base.__name__}.__new__() got an unexpected keyword argument 'bogus'",
                )


if __name__ == "__main__":
    unittest.main()
