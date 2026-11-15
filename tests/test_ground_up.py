"""Spec section 4.1: ground-up sampling split from layer application.

Covers the ``pyre._core`` bindings (``GroundUpLosses``, ``simulate_ground_up``,
``simulate_ground_up_chunk``, ``apply_layers``) and ``Simulation.from_ground_up`` /
``with_contract``. The formulas of the annual terms are in ``test_engine_terms.py``.
"""

import copy
import json
import pickle
import unittest
from datetime import date

from pyre import _core
from pyre.enums import ContractType, FrequencyDistribution, SeverityDistribution
from pyre.models.AggregateFeatures import GroundUpLosses, Simulation
from pyre.models.AggregateFeatures.aggregate_features import ModellingAssumptions
from pyre.models.Experience.frequency_severity import FitResult
from pyre.treaty import (
    ClaimTriggerBasis,
    IndexationClauseType,
    RIContract,
    RIContractMetadata,
    RILayer,
)

FREQ = ("POISSON", {"lambda": 4.0})
SEV = ("LOGNORMAL", {"mu": 10.0, "sigma": 1.2})


def layer(layer_id=1, layer_type=ContractType.EXCESS_OF_LOSS, attachment=2e4, limit=5e4, **kw):
    fields = dict(
        layer_id=layer_id,
        layer_name=f"L{layer_id}",
        layer_type=layer_type,
        occurrence_attachment=attachment,
        occurrence_limit=limit,
        aggregate_attachment=0.0,
        aggregate_limit=0.0,
        subject_lines_of_business=[],
        subject_lob_exposure_amounts=[],
        full_subject_premium=0.0,
        written_line=1.0,
        signed_line=1.0,
        number_of_reinstatements=0,
        reinstatement_cost={},
    )
    fields.update(kw)
    return RILayer(**fields)


def default_layers():
    return [
        layer(1),
        layer(2, ContractType.QUOTA_SHARE, 0.0, 0.0),
        layer(3, ContractType.FRANCHISE_DEDUCTIBLE, 3e4, 1e5),
        layer(4, ContractType.SURPLUS_SHARE, 1e5, 3e5, sum_insured=5e5),
    ]


def contract(layers):
    meta = RIContractMetadata(
        contract_id="C1", contract_description="d", cedent_name="c",
        trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0, inception_date=date(2024, 1, 1),
        expiration_date=date(2024, 12, 31), fx_rates={"USD": 1.0},
    )
    return RIContract(meta, layers)


def ground_up(n, seed=42, chunk_size=None):
    return _core.simulate_ground_up(*FREQ, *SEV, n, seed, chunk_size)


class TestGroundUpLosses(unittest.TestCase):
    def test_csr_layout_and_accessors(self):
        gu = GroundUpLosses([0, 2, 2, 3], [10.0, 20.0, 5.0])
        self.assertEqual((gu.n_years, len(gu), gu.n_losses), (3, 3, 3))
        self.assertEqual(gu.year_offsets, [0, 2, 2, 3])
        self.assertEqual(gu.losses, [10.0, 20.0, 5.0])
        self.assertEqual(gu.year(0), [10.0, 20.0])
        self.assertEqual(gu.year(1), [])
        self.assertEqual(gu.year(-1), [5.0])
        with self.assertRaises(IndexError):
            gu.year(3)
        self.assertEqual(gu.annual_totals(), [30.0, 0.0, 5.0])
        self.assertEqual(repr(gu), "GroundUpLosses(n_years=3, n_losses=3)")
        self.assertEqual(GroundUpLosses().n_years, 0)
        self.assertEqual(GroundUpLosses(), GroundUpLosses([0], []))

    def test_invalid_layout_raises_value_error(self):
        bad = [([], []), ([1, 1], [1.0]), ([0, 2, 1], [1.0]), ([0, 1], [1.0, 2.0])]
        for offsets, losses in bad:
            with self.subTest(offsets=offsets):
                with self.assertRaises(ValueError):
                    GroundUpLosses(offsets, losses)

    def test_concat_dict_pickle_copy_round_trips(self):
        a = GroundUpLosses([0, 2], [1.0, 2.0])
        b = GroundUpLosses([0, 0, 1], [3.0])
        joined = GroundUpLosses.concat([a, GroundUpLosses(), b])
        self.assertEqual(joined.year_offsets, [0, 2, 2, 3])
        self.assertEqual(joined.losses, [1.0, 2.0, 3.0])
        gu = ground_up(50)
        d = json.loads(json.dumps(gu.to_dict()))
        self.assertEqual(d["n_years"], 50)
        self.assertEqual(GroundUpLosses.from_dict(d), gu)
        for clone in (pickle.loads(pickle.dumps(gu)), copy.deepcopy(gu)):
            self.assertEqual(clone, gu)
            self.assertIsInstance(clone, GroundUpLosses)
        self.assertNotEqual(gu, ground_up(50, seed=43))
        with self.assertRaises(KeyError):
            GroundUpLosses.from_dict({"losses": []})
        with self.assertRaises(ValueError):
            GroundUpLosses.from_dict({"n_years": 2, "year_offsets": [0, 1], "losses": [1.0]})
        with self.assertRaises(TypeError):
            hash(gu)

    def test_getters_return_copies(self):
        gu = GroundUpLosses([0, 1], [1.0])
        gu.losses.append(9.0)
        self.assertEqual(gu.losses, [1.0])
        with self.assertRaises(AttributeError):
            gu.losses = [2.0]  # immutable


class TestSimulateGroundUp(unittest.TestCase):
    def test_chunks_concatenate_to_the_one_shot_chunked_run(self):
        seed, c, m = 20240101, 250, 4
        chunks = [_core.simulate_ground_up_chunk(*FREQ, *SEV, seed, k, c) for k in range(m)]
        self.assertTrue(all(ch.n_years == c for ch in chunks))
        one_shot = ground_up(m * c, seed, c)
        self.assertEqual(GroundUpLosses.concat(chunks), one_shot)
        # A shorter chunked run is a prefix of a longer one (partial last chunk).
        short = ground_up(610, seed, c)
        self.assertEqual(short.year_offsets, one_shot.year_offsets[:611])
        self.assertEqual(short.losses, one_shot.losses[: short.n_losses])
        # The unchunked stream is the legacy single stream, a different sequence.
        self.assertNotEqual(ground_up(m * c, seed, None), one_shot)

    def test_seeds_and_errors(self):
        self.assertEqual(ground_up(20, -5), ground_up(20, -5))
        self.assertEqual(ground_up(20, -1), ground_up(20, 2**64 - 1))  # two's complement
        self.assertEqual(_core.simulate_ground_up(*FREQ, *SEV, 7, None, 3).n_years, 7)
        self.assertEqual(ground_up(0).n_years, 0)
        with self.assertRaises(ValueError):
            ground_up(5, 1, 0)
        with self.assertRaises(ValueError):
            _core.simulate_ground_up_chunk(*FREQ, *SEV, 1, 0, 0)
        with self.assertRaises(NotImplementedError):
            _core.simulate_ground_up("OTHER", {}, *SEV, 1)
        with self.assertRaises(KeyError):
            _core.simulate_ground_up("POISSON", {}, *SEV, 1)
        with self.assertRaises(ValueError):
            _core.simulate_ground_up("NEGATIVE_BINOMIAL", {"r": 4.0, "p": 0.0}, *SEV, 1, 1)

    def test_default_terms_match_simulate_ceded_losses_exactly(self):
        layers = default_layers()
        legacy = _core.simulate_ceded_losses(*FREQ, *SEV, layers, 3_000, 7)
        applied = _core.apply_layers(ground_up(3_000, 7), layers)
        self.assertEqual(list(applied), [1, 2, 3, 4])
        for lid, result in applied.items():
            self.assertEqual(result["ceded"], legacy[lid])
            self.assertEqual(set(result["reinstatement_premium_factor"]), {0.0})
        # Default occurrence-only years are exactly the per-occurrence sums.
        gu = ground_up(200, 3)
        xol = layers[0]
        for i, ceded in enumerate(_core.apply_layers(gu, [xol])[1]["ceded"]):
            expected = 0.0
            for x in gu.year(i):
                expected += xol.loss_to_layer_fn(x)
            self.assertEqual(ceded, expected)

    def test_apply_layers_errors(self):
        with self.assertRaises(ValueError):
            _core.apply_layers(ground_up(5), [layer(9, ContractType.SURPLUS_SHARE)])
        with self.assertRaises(TypeError):
            _core.apply_layers([0, 1], [layer()])
        self.assertEqual(_core.apply_layers(GroundUpLosses(), [layer()]),
                         {1: {"ceded": [], "reinstatement_premium_factor": []}})


class TestSimulationFromGroundUp(unittest.TestCase):
    def setUp(self):
        self.freq = FitResult(FrequencyDistribution.POISSON, {"lambda": 4.0}, 0.0, 0.0)
        self.sev = FitResult(SeverityDistribution.LOGNORMAL, {"mu": 10.0, "sigma": 1.2}, 0.0, 0.0)
        self.assumptions = ModellingAssumptions(cost_of_capital=0.1, required_rate_of_return=0.1)

    def _sim(self, layers, **kw):
        sim = Simulation(self.freq, self.sev, contract(layers), self.assumptions,
                         n_simulations=2_000, random_seed=11, **kw)
        sim.run()
        return sim

    def test_run_keeps_ground_up_and_matches_legacy_kernel(self):
        layers = default_layers()
        sim = self._sim(layers)
        self.assertEqual(sim.ground_up, ground_up(2_000, 11))
        legacy = _core.simulate_ceded_losses(*FREQ, *SEV, layers, 2_000, 11)
        self.assertEqual(sim.ceded_losses, legacy)
        self.assertEqual(sim.reinstatement_premium_factor(), {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0})

    def test_from_ground_up_equals_run_and_with_contract_reuses_sampling(self):
        sim = self._sim(default_layers())
        again = Simulation.from_ground_up(sim.ground_up, sim.ri_contract, self.assumptions)
        self.assertEqual(again.n_simulations, 2_000)
        self.assertIsNone(again.frequency_fit)
        self.assertEqual(again.ceded_losses, sim.ceded_losses)
        self.assertEqual(again.output(), sim.output())
        # Only layer 1 changes: re-price it on the same years, no new sampling.
        changed = [layer(1, attachment=4e4), *default_layers()[1:]]
        repriced = sim.with_contract(contract(changed))
        self.assertIs(repriced.ground_up, sim.ground_up)
        self.assertEqual(repriced.random_seed, 11)
        self.assertEqual(repriced.ceded_losses, self._sim(changed).ceded_losses)
        for lid in (2, 3, 4):
            self.assertEqual(repriced.ceded_losses[lid], sim.ceded_losses[lid])
        self.assertLess(repriced.loss_cost()[1], sim.loss_cost()[1])

    def test_chunked_simulation_streams_to_the_same_result(self):
        layers = default_layers()
        sim = self._sim(layers, chunk_size=500)
        parts = [_core.simulate_ground_up_chunk(*FREQ, *SEV, 11, k, 500) for k in range(4)]
        streamed = Simulation.from_ground_up(
            GroundUpLosses.concat(parts), contract(layers), self.assumptions, chunk_size=500
        )
        self.assertEqual(streamed.ceded_losses, sim.ceded_losses)
        self.assertEqual(streamed.output(), sim.output())

    def test_errors(self):
        sim = Simulation(None, None, contract(default_layers()), self.assumptions)
        with self.assertRaises(ValueError):
            sim.run()
        with self.assertRaises(RuntimeError):
            sim.with_contract(contract([layer()]))
        self.assertIsNone(sim.ground_up)
        bad = Simulation(self.freq, self.sev, contract([layer(5, ContractType.SURPLUS_SHARE)]),
                         self.assumptions, n_simulations=10, random_seed=1)
        with self.assertRaises(ValueError):
            bad.run()
        self.assertIsNone(bad.ground_up)  # failed before sampling


if __name__ == "__main__":
    unittest.main()
