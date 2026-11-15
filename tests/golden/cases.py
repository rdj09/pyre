"""Golden parity cases.

Each case is a zero-argument callable returning JSON-able data. Cases use only the
public API (plus the named ``_fit_*`` staticmethods) so the same module keeps working
after the internals move to Rust. Exceptions are recorded, not dropped, because parity
includes errors: ``{"error": type(e).__name__, "message": str(e)}``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Callable

from app.service import parse_claims_csv, parse_exposures_csv, run_pricing
from pyre import (
    Claim,
    ClaimDevelopmentHistory,
    Claims,
    ClaimsMetaData,
    ClaimYearType,
    ExperienceModelData,
    Exposure,
    ExposureBasis,
    ExposureMetaData,
    Exposures,
    ExposureValues,
    RIContract,
    RIContractMetadata,
    RILayer,
)
from pyre.claims.triangles import CurveType, IBNERPatternExtractor, Triangle
from pyre.enums import FrequencyDistribution, SeverityDistribution
from pyre.models.AggregateFeatures.selections import CredibilityWeight
from pyre.models.Experience import curve_fitting as cf
from pyre.models.Experience.frequency_severity import FrequencyFit, SeverityFit
from pyre.models.Exposure.exposure_curve_functions import (
    ExposureCurveType,
    mbbefd_curve,
    mixed_exponential_curve,
    riebesell_curve,
    swissRe_c_values,
)
from pyre.models.Exposure.exposure_ILF_functions import pareto_ilf, power_ilf
from pyre.models.Exposure.exposure_rating_cost import ExposureModel
from pyre.models.trending import Trending, trend_claims, trend_exposures
from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType
from pyre.treaty import layer_loss_functions as llf

DEMO_DIR = Path(__file__).resolve().parents[2] / "examples" / "panel_demo"
GROSS_GRID = [0.0, 5e5, 1e6, 1.5e6, 3e6, 1e7]


# --------------------------------------------------------------------------- helpers


def safe(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - parity includes errors
        return {"error": type(e).__name__, "message": str(e)}


def demo_claims() -> Claims:
    return parse_claims_csv(DEMO_DIR / "claims_demo.csv")


def demo_exposures() -> Exposures:
    return parse_exposures_csv(DEMO_DIR / "exposures_demo.csv")


def make_layers() -> list[RILayer]:
    def layer(layer_id, name, layer_type, att, lim, **kw):
        return RILayer(
            layer_id=layer_id,
            layer_name=name,
            layer_type=layer_type,
            occurrence_attachment=att,
            occurrence_limit=lim,
            aggregate_attachment=0.0,
            aggregate_limit=0.0,
            subject_lines_of_business=[],
            subject_lob_exposure_amounts=[],
            full_subject_premium=kw.pop("full_subject_premium", 0.0),
            written_line=1.0,
            signed_line=1.0,
            number_of_reinstatements=0,
            reinstatement_cost={},
            **kw,
        )

    return [
        layer(1, "XoL 1m xs 1m", ContractType.EXCESS_OF_LOSS, 1e6, 1e6),
        # cession=1.0: the frozen baseline predates spec section 4.2, under which QUOTA_SHARE
        # cedes cession * gross. Before it, a QS layer ceded the whole gross loss whatever
        # its cession -- today's cession=1.0. The name stays: it is a key in expected.json.
        # tests/test_engine_terms.py checks cession=0.5 gives exactly half these numbers.
        layer(2, "QS 50%", ContractType.QUOTA_SHARE, 0.0, 0.0, cession=1.0),
        layer(3, "Franchise 500k/2m", ContractType.FRANCHISE_DEDUCTIBLE, 5e5, 2e6),
        layer(
            4,
            "Surplus",
            ContractType.SURPLUS_SHARE,
            1e6,
            3e6,
            sum_insured=5e6,
        ),
    ]


def make_contract(inception_year: int = 2024) -> RIContract:
    meta = RIContractMetadata(
        contract_id="GOLD-1",
        contract_description="Golden contract",
        cedent_name="Golden Cedent",
        trigger_basis=ClaimTriggerBasis.LOD,
        indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0,
        inception_date=date(inception_year, 1, 1),
        expiration_date=date(inception_year, 12, 31),
        fx_rates={"USD": 1.0},
    )
    return RIContract(contract_meta_data=meta, layers=make_layers())


def hist_dict(h: ClaimDevelopmentHistory) -> dict:
    return {
        "development_months": list(h.development_months),
        "cumulative_dev_paid": list(h.cumulative_dev_paid),
        "cumulative_dev_incurred": list(h.cumulative_dev_incurred),
        "cumulative_reserved_amount": h.cumulative_reserved_amount,
        "incremental_dev_paid": h.incremental_dev_paid,
        "incremental_dev_incurred": h.incremental_dev_incurred,
        "latest_paid": h.latest_paid,
        "latest_incurred": h.latest_incurred,
        "latest_reserved_amount": h.latest_reserved_amount,
        "latest_development_month": h.latest_development_month,
        "mean_payment_duration": h.mean_payment_duration,
    }


def claims_dict(claims: Claims) -> list[dict]:
    out = []
    for c in claims:
        out.append(
            {
                "claim_id": c.claims_meta_data.claim_id,
                "modelling_year": c.claims_meta_data.modelling_year,
                "uncapped": hist_dict(c.uncapped_claim_development_history),
                "capped": hist_dict(c.capped_claim_development_history),
            }
        )
    return out


def exposures_list(exposures: Exposures) -> list[dict]:
    return [
        {
            "exposure_id": e.exposure_meta.exposure_id,
            "modelling_year": e.modelling_year,
            "exposure_value": e.exposure_values.exposure_value,
            "attachment_point": e.exposure_values.attachment_point,
            "limit": e.exposure_values.limit,
        }
        for e in exposures
    ]


def synthetic_claims() -> Claims:
    """Extra claims that exercise deductible, cap, claim_in_xs and other year bases."""

    def mk(cid, limit, ded, in_xs, basis, loss, inc, rep, months, paid, incurred):
        meta = ClaimsMetaData(
            claim_id=cid,
            currency="USD",
            contract_limit=limit,
            contract_deductible=ded,
            claim_in_xs_of_deductible=in_xs,
            claim_year_basis=basis,
            loss_date=loss,
            policy_inception_date=inc,
            report_date=rep,
            line_of_business="Property",
            status="Closed",
        )
        hist = ClaimDevelopmentHistory(months, paid, incurred)
        return Claim(meta, hist)

    return Claims(
        [
            mk("S1", 100_000.0, 10_000.0, False, ClaimYearType.ACCIDENT_YEAR,
               date(2021, 3, 1), date(2021, 1, 1), date(2021, 4, 1),
               [12, 24, 36], [5_000.0, 60_000.0, 150_000.0], [20_000.0, 90_000.0, 200_000.0]),
            mk("S2", 100_000.0, 10_000.0, True, ClaimYearType.UNDERWRITING_YEAR,
               date(2021, 9, 1), date(2020, 7, 1), date(2021, 10, 1),
               [12, 24], [0.0, 0.0], [30_000.0, 120_000.0]),
            mk("S3", 50_000.0, 0.0, False, ClaimYearType.REPORTED_YEAR,
               date(2020, 12, 1), date(2020, 1, 1), date(2021, 2, 1),
               [12], [40_000.0], [45_000.0]),
        ]
    )


# --------------------------------------------------------------------------- cases


def layer_functions_grid() -> dict:
    out: dict[str, Any] = {"loss_to_layer_fn": {}, "module_functions": {}}
    for layer in make_layers():
        out["loss_to_layer_fn"][layer.layer_name] = [
            safe(lambda g=g, layer=layer: layer.loss_to_layer_fn(g)) for g in GROSS_GRID
        ]
    # surplus share without sum_insured must raise
    bad = make_layers()[3]
    bad.sum_insured = None
    out["surplus_missing_sum_insured"] = safe(lambda: bad.loss_to_layer_fn(1e6))
    out["module_functions"] = {
        "xol": [llf.xol_calculation(g, 1e6, 1e6) for g in GROSS_GRID],
        "qs": [llf.qs_calculation(g, 0.5) for g in GROSS_GRID],
        "franchise": [llf.franchise_calculation(g, 5e5, 2e6) for g in GROSS_GRID],
        "surplus": [llf.surplus_share_calculation(g, 5e6, 1e6, 3e6) for g in GROSS_GRID],
        "surplus_zero_si": llf.surplus_share_calculation(1e6, 0.0, 1e6, 3e6),
    }
    layer = make_layers()[0]
    layer.full_subject_premium = 2_000_000.0
    layer.cession = 0.8
    layer.written_line = 0.5
    layer.signed_line = 0.25
    out["premiums"] = {
        "written_line_premium": layer.written_line_premium,
        "signed_line_premium": layer.signed_line_premium,
    }
    contract = make_contract()
    out["layer_ids"] = contract.layer_ids
    out["claim_year_basis"] = contract.contract_meta_data.claim_year_basis.name
    return out


def claims_histories() -> dict:
    demo = demo_claims()
    synth = synthetic_claims()
    return {
        "demo": {
            "claims": claims_dict(demo),
            "modelling_years": demo.modelling_years,
            "development_periods": demo.development_periods,
            "currencies": sorted(demo.currencies),
            "len": len(demo),
        },
        "synthetic": {
            "claims": claims_dict(synth),
            "modelling_years": synth.modelling_years,
            "development_periods": synth.development_periods,
            "currencies": sorted(synth.currencies),
            "len": len(synth),
        },
        "empty_history": safe(lambda: hist_dict(ClaimDevelopmentHistory())),
        "empty_history_latest": [
            ClaimDevelopmentHistory().latest_paid,
            ClaimDevelopmentHistory().latest_incurred,
            ClaimDevelopmentHistory().latest_reserved_amount,
            ClaimDevelopmentHistory().latest_development_month,
            ClaimDevelopmentHistory().mean_payment_duration,
        ],
        "mismatched_lengths": safe(
            lambda: ClaimDevelopmentHistory([12, 24], [1.0], [1.0, 2.0]).cumulative_reserved_amount
        ),
        "incremental_dev": ClaimDevelopmentHistory.incremental_dev([1.0, 3.0, 6.0]),
    }


def exposures_values() -> dict:
    dates = [date(2020, 6, 30), date(2021, 12, 31), date(2030, 1, 1)]
    exposures = demo_exposures()

    def at(e: Exposure) -> list[dict]:
        return [
            {
                "date": d.isoformat(),
                "earned": e.earned_exposure_value(d),
                "written": e.written_exposure_value(d),
            }
            for d in dates
        ]

    out: dict[str, Any] = {"demo": {}}
    for e in exposures:
        out["demo"][e.exposure_meta.exposure_id] = {
            "modelling_year": e.modelling_year,
            "term_days": e.exposure_meta.exposure_term_length_days,
            "values": at(e),
        }
    first = exposures[0]
    agg = Exposure(
        ExposureMetaData(
            exposure_id="AGG1",
            exposure_name="aggregate copy",
            exposure_period_start=first.exposure_meta.exposure_period_start,
            exposure_period_end=first.exposure_meta.exposure_period_end,
            currency=first.exposure_meta.currency,
            aggregate=True,
        ),
        ExposureValues(
            exposure_value=first.exposure_values.exposure_value,
            attachment_point=first.exposure_values.attachment_point,
            limit=first.exposure_values.limit,
        ),
    )
    out["aggregate"] = {"values": at(agg)}
    written_basis = Exposure(
        ExposureMetaData(
            exposure_id="W1",
            exposure_name="written basis",
            exposure_period_start=date(2022, 1, 1),
            exposure_period_end=date(2022, 12, 31),
            currency="USD",
            exposure_type=ExposureBasis.WRITTEN,
        ),
        ExposureValues(exposure_value=500_000.0, attachment_point=0.0, limit=500_000.0),
    )
    out["written_basis"] = {"values": at(written_basis)}
    out["container"] = {
        "modelling_years": exposures.modelling_years,
        "currencies": sorted(exposures.currencies),
        "exposure_ids": exposures.exposure_ids,
    }
    return out


def _triangle_block(tri: Triangle) -> dict:
    inc = tri.to_incremental()
    return {
        "triangle": tri.triangle,
        "origin_years": tri.origin_years,
        "dev_periods": tri.dev_periods,
        "latest_diagonal": tri.get_latest_diagonal(),
        "incremental": inc.triangle,
        "round_trip_cumulative": inc.to_cumulative().triangle,
        "age_to_age": tri.calculate_age_to_age_factors(),
        "avg_simple": tri.get_average_age_to_age_factors("simple"),
        "avg_volume": tri.get_average_age_to_age_factors("volume"),
        "fit_curve": {
            ct.name: safe(lambda ct=ct: [tri.fit_curve(ct)[0], tri.fit_curve(ct)[1]])
            for ct in (
                CurveType.EXPONENTIAL,
                CurveType.POWER,
                CurveType.WEIBULL,
                CurveType.INVERSE_POWER,
            )
        },
        "pattern_exponential_tail": safe(
            lambda: tri.get_selected_development_pattern(CurveType.EXPONENTIAL, 1.05)
        ),
        "pattern_by_origin_year": safe(
            lambda: tri.get_selected_development_pattern_by_origin_year(CurveType.EXPONENTIAL, 1.05)
        ),
    }


def _synthetic_triangle() -> Triangle:
    """Cumulative 5x5 triangle with decaying age-to-age factors (all > 1)."""
    ata = [1.9, 1.45, 1.22, 1.1]
    base = {2018: 1000.0, 2019: 1100.0, 2020: 1250.0, 2021: 1400.0, 2022: 1500.0}
    data: dict[int, dict[int, float]] = {}
    for i, (oy, v0) in enumerate(base.items()):
        row = {12: v0}
        val = v0
        for j, f in enumerate(ata):
            if j + 1 > 4 - i:
                break
            val = val * f * (1 + 0.01 * ((i + j) % 3))
            row[24 + 12 * j] = val
        data[oy] = row
    return Triangle(data)


def triangle_incurred() -> dict:
    return {
        "demo": _triangle_block(Triangle.from_claims(demo_claims(), "incurred")),
        "synthetic": _triangle_block(_synthetic_triangle()),
        "bad_value_type": safe(lambda: Triangle.from_claims(demo_claims(), "oops")),
    }


def triangle_paid() -> dict:
    return {
        "demo": _triangle_block(Triangle.from_claims(demo_claims(), "paid")),
        "synthetic_scaled": _triangle_block(
            Triangle(
                {
                    oy: {d: v * 0.6 for d, v in row.items()}
                    for oy, row in _synthetic_triangle().triangle.items()
                }
            )
        ),
    }


def ibner() -> dict:
    tri = Triangle(
        triangle={
            2020: {12: 100, 24: 150, 36: 175},
            2021: {12: 120, 24: 180},
            2022: {12: 110},
        }
    )
    ex = IBNERPatternExtractor(triangle=tri)
    return {
        "N": ex.get_N_triangle().triangle,
        "D": ex.get_D_triangle().triangle,
        "pattern": ex.get_IBNER_pattern(),
    }


def trending() -> dict:
    factors = {y: 1.05 ** (2024 - y) for y in range(2018, 2025)}
    claims = demo_claims()
    exposures = demo_exposures()
    t = Trending(exposure_trend_factors=factors, claim_trend_factors=factors, base_year=2024)
    tc = t.trend_claims(claims)
    te = t.trend_exposures(exposures)
    fc = trend_claims(claims, factors, 2024)
    fe = trend_exposures(exposures, factors, 2024)
    return {
        "factors": factors,
        "calculate_trend_factor": {
            str(y): t.calculate_trend_factor(y) for y in (2020, 2022, 2023, 2024)
        },
        "missing_year": safe(lambda: t.calculate_trend_factor(1999)),
        "trended_claims": claims_dict(tc),
        "trended_exposures": exposures_list(te),
        "function_trended_claims": claims_dict(fc),
        "function_trended_exposures": exposures_list(fe),
        "get_trend_factors": t.get_trend_factors(),
    }


def pricing() -> dict:
    res = run_pricing(demo_claims(), demo_exposures(), make_contract())
    return {
        "by_layer_year": res.by_layer_year.to_dict("records"),
        "exposures_by_year": res.exposures_by_year.to_dict("records"),
    }


def exposure_curves() -> dict:
    positions = [0.0, 0.1, 0.25, 0.5, 0.9, 1.0]
    out: dict[str, Any] = {"mbbefd": {}}
    for member in swissRe_c_values:
        out["mbbefd"][member.name] = [mbbefd_curve(member, p) for p in positions]
    out["mbbefd"]["c=3.5"] = [mbbefd_curve(3.5, p) for p in positions]
    out["mixed_exponential"] = {
        "two_exp": [
            mixed_exponential_curve([0.2, 1.5], [0.7, 0.3], p) for p in positions
        ],
        "three_exp_with_zero_mu": [
            mixed_exponential_curve([0.1, 0.0, 2.0], [0.5, 0.2, 0.3], p) for p in positions
        ],
    }
    out["riebesell"] = {
        "limit": [
            riebesell_curve(a, lim, 0.25, 1e6)
            for a, lim in [(0.0, 1e6), (1e5, 4e5), (5e5, 5e5), (1e6, 1e6), (1e6, 2e6)]
        ],
        "no_limit": [riebesell_curve(a, None, 0.25, 1e6) for a in (0.0, 5e5, 1e6, 2e6)],
    }
    return out


def ilf() -> dict:
    limits = [1e5, 5e5, 1e6, 2e6, 5e6]
    return {
        "pareto": {
            f"alpha={alpha}": [[pareto_ilf(a, b, alpha, 1e5) for b in limits] for a in limits]
            for alpha in (1.5, 2.5)
        },
        "pareto_zero_limit": safe(lambda: pareto_ilf(0.0, 1e6, 1.5, 1e5)),
        "power": {
            f"p={p}": [power_ilf(lim, 1e6, p) for lim in limits + [None]] for p in (0.3, 0.7)
        },
    }


def exposure_model() -> dict:
    def build_exposure(attachment, limit):
        meta = ExposureMetaData(
            exposure_id="EXP001",
            exposure_name="EXP001",
            exposure_period_start=date(2023, 1, 1),
            exposure_period_end=date(2023, 12, 31),
            currency="USD",
        )
        return Exposure(meta, ExposureValues(attachment + limit, attachment, limit))

    def xol(layer_id, att, lim):
        return RILayer(
            layer_id=layer_id,
            layer_name=f"Layer {layer_id}",
            layer_type=ContractType.EXCESS_OF_LOSS,
            occurrence_attachment=att,
            occurrence_limit=lim,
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

    base = make_contract(2023)
    contract = RIContract(
        base.contract_meta_data,
        [xol(1, 100_000.0, 400_000.0), xol(2, 500_000.0, 600_000.0)],
    )
    exposures = Exposures([build_exposure(0.0, 1_000_000.0), build_exposure(250_000.0, 750_000.0)])
    exposures[1].exposure_meta.exposure_id = "EXP002"
    curves = {
        "mbbefd": (ExposureCurveType.MBBEFD, {"curve": 3.0}),
        "mbbefd_enum": (ExposureCurveType.MBBEFD, {"curve": swissRe_c_values.CAPTIVE_BI}),
        "mixed_exponential": (
            ExposureCurveType.MIXED_EXPONENTIAL,
            {"parameters_mus": [0.2, 1.5], "parameter_weights": [0.7, 0.3]},
        ),
        "riebesell": (ExposureCurveType.RIEBESELL, {"z_value": 0.25, "base_limit": 1_000_000.0}),
    }
    out: dict[str, Any] = {}
    for name, (ct, params) in curves.items():
        model = ExposureModel(exposures, contract, ct, params)
        out[name] = safe(model.calculate_all_shares)
    ilf_model = ExposureModel(
        exposures, contract, ExposureCurveType.MBBEFD, {"curve": 3.0},
        ilf_function=lambda lim: (lim / 1e6) ** 0.5,
    )
    out["ilf_adjusted_rate"] = ilf_model.calculate_ilf_adjusted_rate(1e6, 4e6)
    out["ilf_missing"] = safe(
        lambda: ExposureModel(
            exposures, contract, ExposureCurveType.MBBEFD, {"curve": 3.0}
        ).calculate_ilf_adjusted_rate(1e6, 2e6)
    )
    dup = Exposures([build_exposure(0.0, 1e6), build_exposure(0.0, 1e6)])
    out["duplicate_ids"] = safe(
        lambda: ExposureModel(
            dup, contract, ExposureCurveType.MBBEFD, {"curve": 3.0}
        ).calculate_all_shares()
    )
    return out


def _fit_dict(r) -> dict:
    return {"parameters": r.parameters, "log_likelihood": r.log_likelihood, "aic": r.aic}


def fits() -> dict:
    sev = [50_000.0, 120_000.0, 250_000.0, 80_000.0, 600_000.0, 1_200_000.0, 300_000.0, 95_000.0]
    freq_over = [3, 5, 2, 8, 4, 12, 7, 1]
    freq_under = [4, 5, 4, 5, 4, 5, 4, 5]
    return {
        "lognormal": safe(lambda: _fit_dict(SeverityFit._fit_lognormal(sev))),
        "pareto": safe(lambda: _fit_dict(SeverityFit._fit_pareto(sev))),
        "poisson": safe(lambda: _fit_dict(FrequencyFit._fit_poisson(freq_over))),
        "negative_binomial": safe(lambda: _fit_dict(FrequencyFit._fit_negative_binomial(freq_over))),
        "negative_binomial_underdispersed": safe(
            lambda: _fit_dict(FrequencyFit._fit_negative_binomial(freq_under))
        ),
        "fit_methods": safe(
            lambda: {
                "freq": [
                    _fit_dict(r) | {"distribution": r.distribution.name}
                    for r in FrequencyFit(
                        [FrequencyDistribution.POISSON, FrequencyDistribution.NEGATIVE_BINOMIAL],
                        freq_over,
                    ).fit()
                ]
            }
        ),
        "severity_fit_on_demo": safe(
            lambda: [
                _fit_dict(r) | {"distribution": r.distribution.name}
                for r in SeverityFit(
                    [SeverityDistribution.LOGNORMAL, SeverityDistribution.PARETO],
                    ExperienceModelData(demo_claims(), demo_exposures(), make_contract()),
                    {2022: 1.1, 2023: 1.3},
                ).fit()
            ]
        ),
    }


def curve_fitting() -> dict:
    t = [1.0, 2.0, 3.0, 4.0, 5.0]
    f = [1.9, 1.5, 1.25, 1.12, 1.05]
    expected = [1.85, 1.52, 1.22, 1.14, 1.06]
    cs = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    return {
        "linear_regression": cf.linear_regression(t, [2.0, 4.1, 5.9, 8.2, 9.8]),
        "exponential_fit": cf.exponential_fit(f, t),
        "power_fit": cf.power_fit(f, t),
        "weibull_fit": cf.weibull_fit(f, t),
        "inverse_power_fit": cf.inverse_power_fit(f, t, cs),
        "residuals_standardised": cf.residuals_standardised(f, expected, 2),
        "residuals_standardised_saturated": cf.residuals_standardised(f, expected, 5),
        "r_squared": cf.r_squared(f, expected),
        "assess_error_assumptions": cf.assess_error_assumptions(f, expected, 2),
        "linear_regression_degenerate": safe(lambda: cf.linear_regression([1.0, 1.0], [1.0, 2.0])),
        "exponential_fit_bad_factor": safe(lambda: cf.exponential_fit([0.9, 1.5], [1.0, 2.0])),
    }


def credibility() -> dict:
    exp_data = ExperienceModelData(demo_claims(), demo_exposures(), make_contract())
    cred = CredibilityWeight(exp_data, None)  # exposure_data is stored, never read
    data = [100.0, 150.0, 120.0, 180.0, 90.0, 210.0]
    groups = {"a": [10.0, 12.0, 11.0, 15.0], "b": [20.0, 25.0, 22.0], "c": [5.0], "d": []}
    return {
        "sample_variance": [
            cred.calculate_sample_variance(data),
            cred.calculate_sample_variance([1.0]),
            cred.calculate_sample_variance([]),
        ],
        "data_variance": {
            m: cred.calculate_data_variance(data, m) for m in ("sample", "population", "process")
        },
        "data_variance_invalid": safe(lambda: cred.calculate_data_variance(data, "bogus")),
        "process_variance": [
            cred.estimate_process_variance(groups),
            cred.estimate_process_variance({}),
        ],
        "variance_of_hypothetical_means": [
            cred.estimate_variance_of_hypothetical_means(groups),
            cred.estimate_variance_of_hypothetical_means({}),
        ],
        "limited_fluctuation": [
            cred.limited_fluctuation_credibility(n) for n in (0, 10, 541, 1082, 5000)
        ]
        + [cred.limited_fluctuation_credibility(100, 500)],
        "buhlmann": [
            cred.buhlmann_credibility(10, 4.0, 2.0),
            cred.buhlmann_credibility(0, 4.0, 2.0),
            cred.buhlmann_credibility(10, 0.0, 2.0),
        ],
        "buhlmann_straub": [
            cred.buhlmann_straub_credibility([100.0, 200.0], [3, 5], 4.0, 2.0),
            cred.buhlmann_straub_credibility([100.0], [3, 5], 4.0, 2.0),
            cred.buhlmann_straub_credibility([0.0], [3], 4.0, 2.0),
        ],
        "greatest_accuracy": [
            cred.greatest_accuracy_credibility(data, 100.0),
            cred.greatest_accuracy_credibility(data, 5.0),
            cred.greatest_accuracy_credibility([], 100.0),
        ],
        "bayesian": [
            cred.bayesian_credibility(100.0, 400.0, data, 900.0),
            cred.bayesian_credibility(100.0, 0.0, data, 900.0),
        ],
    }


def subject_contract_claims() -> dict:
    exp_data = ExperienceModelData(demo_claims(), demo_exposures(), make_contract())
    exp_trended = ExperienceModelData(
        demo_claims(),
        demo_exposures(),
        make_contract(),
        exposure_trend_factors={y: 1.05 ** (2024 - y) for y in range(2018, 2025)},
        claim_trend_factors={y: 1.03 ** (2024 - y) for y in range(2018, 2025)},
    )
    return {
        "default_trend": {
            "aggregate_subject_contract_claims": exp_data.aggregate_subject_contract_claims,
            "aggregate_exposures": exp_data.aggregate_exposures,
        },
        "explicit_trend": {
            "aggregate_subject_contract_claims": exp_trended.aggregate_subject_contract_claims,
            "aggregate_exposures": exp_trended.aggregate_exposures,
        },
    }


CASES: dict[str, Callable[[], Any]] = {
    "layer_functions_grid": layer_functions_grid,
    "claims_histories": claims_histories,
    "exposures_values": exposures_values,
    "triangle_incurred": triangle_incurred,
    "triangle_paid": triangle_paid,
    "ibner": ibner,
    "trending": trending,
    "pricing": pricing,
    "exposure_curves": exposure_curves,
    "ilf": ilf,
    "exposure_model": exposure_model,
    "fits": fits,
    "curve_fitting": curve_fitting,
    "credibility": credibility,
    "subject_contract_claims": subject_contract_claims,
}

