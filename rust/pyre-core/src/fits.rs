//! Method-of-moments / maximum-likelihood fits of severity and frequency distributions.
//!
//! Port of the pre-rewrite Python `SeverityFit._fit_*` / `FrequencyFit._fit_*`,
//! including which exception each degenerate input raised (see [`FitError`]).
//!
//! Estimation methods follow Klugman, Panjer & Willmot, *Loss Models: From Data to
//! Decisions*, 4th ed., Ch. 13 "Parameter Estimation", §13.2.

use std::fmt;

use crate::curve_fitting::{ln, py_sum, sq, sqrt, CurveError};

/// A fitted distribution: named parameters (in Python dict order), log-likelihood, AIC.
#[derive(Debug, Clone, PartialEq)]
pub struct Fit {
    pub parameters: Vec<(&'static str, f64)>,
    pub log_likelihood: f64,
    pub aic: f64,
}

/// Failure modes, named after the Python exception each one maps to.
#[derive(Debug, Clone, PartialEq)]
pub enum FitError {
    /// `statistics.StatisticsError(message)`.
    Statistics(&'static str),
    /// `ValueError(message)` raised explicitly (not by `math`).
    Value(String),
    /// Arithmetic / `math` failures shared with the other kernels.
    Math(CurveError),
}

impl From<CurveError> for FitError {
    fn from(e: CurveError) -> Self {
        FitError::Math(e)
    }
}

impl fmt::Display for FitError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            FitError::Statistics(m) => f.write_str(m),
            FitError::Value(m) => f.write_str(m),
            FitError::Math(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for FitError {}

type R<T> = Result<T, FitError>;

// ---- Python-parity helpers ------------------------------------------------------------------

/// Exactly-rounded sum (Shewchuk partials, as `math.fsum`), standing in for the exact
/// fraction arithmetic `statistics.mean` uses.
fn exact_sum(data: &[f64]) -> f64 {
    let mut partials: Vec<f64> = Vec::new();
    for &x in data {
        let mut x = x;
        let mut kept = 0;
        for i in 0..partials.len() {
            let mut y = partials[i];
            if x.abs() < y.abs() {
                std::mem::swap(&mut x, &mut y);
            }
            let hi = x + y;
            let lo = y - (hi - x);
            if lo != 0.0 {
                partials[kept] = lo;
                kept += 1;
            }
            x = hi;
        }
        partials.truncate(kept);
        partials.push(x);
    }
    partials.iter().sum()
}

/// `statistics.mean`.
fn mean(data: &[f64]) -> R<f64> {
    if data.is_empty() {
        return Err(FitError::Statistics(
            "mean requires at least one data point",
        ));
    }
    Ok(exact_sum(data) / data.len() as f64)
}

/// `statistics.pvariance(data, mu=mu)`.
fn pvariance(data: &[f64], mu: f64) -> R<f64> {
    if data.is_empty() {
        return Err(FitError::Statistics(
            "pvariance requires at least one data point",
        ));
    }
    let mut squares = Vec::with_capacity(data.len());
    for &x in data {
        squares.push(sq(x - mu)?);
    }
    Ok(exact_sum(&squares) / data.len() as f64)
}

fn fdiv(a: f64, b: f64) -> R<f64> {
    Ok(crate::curve_fitting::fdiv(a, b)?)
}

/// `math.lgamma`: poles at non-positive integers are `ValueError`, overflow `OverflowError`.
fn lgamma(x: f64) -> R<f64> {
    if !x.is_finite() {
        return Ok(if x.is_nan() { x } else { f64::INFINITY });
    }
    if x <= 0.0 && x == x.floor() {
        return Err(CurveError::MathDomain.into());
    }
    let r = libm::lgamma(x);
    if r.is_infinite() {
        return Err(CurveError::MathRange.into());
    }
    Ok(r)
}

/// Python `repr(float)`.
fn py_float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.into();
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0" } else { "0.0" }.into();
    }
    // shortest round-trip digits via `{:e}`, e.g. "-2.5e-1"
    let sci = format!("{x:e}");
    let (mant, exp) = sci.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let (sign, mant) = match mant.strip_prefix('-') {
        Some(m) => ("-", m),
        None => ("", mant),
    };
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let decpt = exp + 1;
    if -4 < decpt && decpt <= 16 {
        let body = if decpt <= 0 {
            format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
        } else if digits.len() as i32 <= decpt {
            format!(
                "{}{}.0",
                digits,
                "0".repeat((decpt - digits.len() as i32) as usize)
            )
        } else {
            format!(
                "{}.{}",
                &digits[..decpt as usize],
                &digits[decpt as usize..]
            )
        };
        format!("{sign}{body}")
    } else {
        let frac = if digits.len() > 1 {
            format!("{}.{}", &digits[..1], &digits[1..])
        } else {
            digits.clone()
        };
        let e = decpt - 1;
        format!(
            "{sign}{frac}e{}{:02}",
            if e < 0 { '-' } else { '+' },
            e.abs()
        )
    }
}

// ---- Fits -----------------------------------------------------------------------------------

/// Method-of-moments fit of the lognormal distribution.
pub fn fit_lognormal(data: &[f64]) -> R<Fit> {
    let m = mean(data)?;
    let v = pvariance(data, m)?;
    let mu = ln(fdiv(sq(m)?, sqrt(v + sq(m)?)?)?)?;
    let sigma = sqrt(ln(fdiv(v, sq(m)?)? + 1.0)?)?;
    let mut terms = Vec::with_capacity(data.len());
    for &x in data {
        let a = -ln(x)? - ln(sigma)? - 0.5 * ln(2.0 * std::f64::consts::PI)?;
        terms.push(a - fdiv(sq(ln(x)? - mu)?, 2.0 * sq(sigma)?)?);
    }
    let log_likelihood = py_sum(terms.into_iter());
    Ok(Fit {
        parameters: vec![("mu", mu), ("sigma", sigma)],
        log_likelihood,
        aic: 4.0 - 2.0 * log_likelihood,
    })
}

/// Maximum-likelihood fit of the single-parameter Pareto distribution.
pub fn fit_pareto(data: &[f64]) -> R<Fit> {
    let n = data.len() as f64;
    let mut it = data.iter().copied();
    let mut x_m = it
        .next()
        .ok_or_else(|| FitError::Value("min() iterable argument is empty".into()))?;
    for x in it {
        if x < x_m {
            x_m = x;
        }
    }
    let mut ratios = Vec::with_capacity(data.len());
    for &x in data {
        ratios.push(ln(fdiv(x, x_m)?)?);
    }
    let alpha = fdiv(n, py_sum(ratios.into_iter()))?;
    let first = n * ln(alpha)?;
    let second = n * alpha * ln(x_m)?;
    let mut logs = Vec::with_capacity(data.len());
    for &x in data {
        logs.push(ln(x)?);
    }
    let log_likelihood = first + second - (alpha + 1.0) * py_sum(logs.into_iter());
    Ok(Fit {
        parameters: vec![("alpha", alpha), ("x_m", x_m)],
        log_likelihood,
        aic: 4.0 - 2.0 * log_likelihood,
    })
}

/// Maximum-likelihood fit of the Poisson distribution (`lambda = mean`).
pub fn fit_poisson(data: &[f64]) -> R<Fit> {
    let lambda = mean(data)?;
    let mut terms = Vec::with_capacity(data.len());
    for &k in data {
        terms.push(-lambda + k * ln(lambda)? - lgamma(k + 1.0)?);
    }
    let log_likelihood = py_sum(terms.into_iter());
    Ok(Fit {
        parameters: vec![("lambda", lambda)],
        log_likelihood,
        aic: 2.0 - 2.0 * log_likelihood,
    })
}

/// Method-of-moments fit of the negative binomial (`mean = r(1-p)/p`,
/// `variance = r(1-p)/p^2`); requires an overdispersed sample.
///
/// `all_int` is true when every Python input was an `int`; it only affects how the mean
/// and variance are printed in the overdispersion error (Python keeps exact ints as ints).
pub fn fit_negative_binomial(data: &[f64], all_int: bool) -> R<Fit> {
    let m = mean(data)?;
    let v = pvariance(data, m)?;
    if v <= m {
        let m_int = all_int && m.is_finite() && m.fract() == 0.0;
        let v_int = m_int && v.fract() == 0.0;
        let show = |x: f64, as_int: bool| {
            if as_int {
                format!("{x:.0}")
            } else {
                py_float_repr(x)
            }
        };
        return Err(FitError::Value(format!(
            "Negative Binomial method-of-moments fit requires overdispersed data \
             (sample variance {} must exceed sample mean {})",
            show(v, v_int),
            show(m, m_int)
        )));
    }
    let p_hat = fdiv(m, v)?;
    let r_hat = fdiv(m * p_hat, 1.0 - p_hat)?;
    let mut terms = Vec::with_capacity(data.len());
    for &k in data {
        let t = lgamma(r_hat + k)? - lgamma(r_hat)? - lgamma(k + 1.0)?
            + r_hat * ln(p_hat)?
            + k * ln(1.0 - p_hat)?;
        terms.push(t);
    }
    let log_likelihood = py_sum(terms.into_iter());
    Ok(Fit {
        parameters: vec![("r", r_hat), ("p", p_hat)],
        log_likelihood,
        aic: 4.0 - 2.0 * log_likelihood,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SEV: [f64; 8] = [
        50_000.0,
        120_000.0,
        250_000.0,
        80_000.0,
        600_000.0,
        1_200_000.0,
        300_000.0,
        95_000.0,
    ];
    const FREQ_OVER: [f64; 8] = [3.0, 5.0, 2.0, 8.0, 4.0, 12.0, 7.0, 1.0];
    const FREQ_UNDER: [f64; 8] = [4.0, 5.0, 4.0, 5.0, 4.0, 5.0, 4.0, 5.0];

    fn close(a: f64, b: f64) {
        assert!((a - b).abs() <= 1e-9 * b.abs().max(1e-12), "{a} vs {b}");
    }

    fn param(f: &Fit, name: &str) -> f64 {
        f.parameters.iter().find(|(n, _)| *n == name).unwrap().1
    }

    #[test]
    fn lgamma_matches_cpython_math_lgamma() {
        // Expected values from CPython 3.12 `repr(math.lgamma(x))`.
        let table = [
            (0.5, 0.5723649429247004),
            (1.0, 0.0),
            (2.5, 0.2846828704729196),
            (10.0, 12.801827480081467),
            (1e5, 1051287.7089736566),
            (171.5, 709.1431630309282),
            (-1.5, 0.8600470153764812),
        ];
        for (x, want) in table {
            let got = lgamma(x).unwrap();
            if want == 0.0 {
                assert_eq!(got, 0.0, "lgamma({x})");
            } else {
                assert!(
                    ((got - want) / want).abs() <= 1e-12,
                    "lgamma({x}) = {got}, want {want}"
                );
            }
        }
    }

    #[test]
    fn lognormal_golden() {
        let f = fit_lognormal(&SEV).unwrap();
        close(param(&f, "mu"), 12.336379279644612);
        close(param(&f, "sigma"), 0.8844070793484033);
        close(f.log_likelihood, -109.31877911720971);
        close(f.aic, 222.63755823441943);
        assert_eq!(f.parameters[0].0, "mu");
    }

    #[test]
    fn pareto_golden() {
        let f = fit_pareto(&SEV).unwrap();
        close(param(&f, "alpha"), 0.7238846762176407);
        close(param(&f, "x_m"), 50000.0);
        close(f.log_likelihood, -108.1946958800616);
        close(f.aic, 220.3893917601232);
    }

    #[test]
    fn poisson_golden() {
        let f = fit_poisson(&FREQ_OVER).unwrap();
        close(param(&f, "lambda"), 5.25);
        close(f.log_likelihood, -21.921851765042177);
        close(f.aic, 45.843703530084355);
    }

    #[test]
    fn negative_binomial_golden() {
        let f = fit_negative_binomial(&FREQ_OVER, true).unwrap();
        close(param(&f, "r"), 4.454545454545456);
        close(param(&f, "p"), 0.45901639344262296);
        close(f.log_likelihood, -20.33388487827647);
        close(f.aic, 44.66776975655294);
    }

    #[test]
    fn negative_binomial_underdispersed_message() {
        let e = fit_negative_binomial(&FREQ_UNDER, true).unwrap_err();
        assert_eq!(
            e.to_string(),
            "Negative Binomial method-of-moments fit requires overdispersed data \
             (sample variance 0.25 must exceed sample mean 4.5)"
        );
        assert!(matches!(e, FitError::Value(_)));
    }

    #[test]
    fn negative_binomial_integral_moments_print_as_python_ints_or_floats() {
        // Python: statistics.mean([5,5,5]) == 5 (int), pvariance == 0 (int)
        let e = fit_negative_binomial(&[5.0, 5.0, 5.0], true).unwrap_err();
        assert!(e
            .to_string()
            .ends_with("(sample variance 0 must exceed sample mean 5)"));
        // floats keep the ".0"
        let e = fit_negative_binomial(&[5.0, 5.0, 5.0], false).unwrap_err();
        assert!(e
            .to_string()
            .ends_with("(sample variance 0.0 must exceed sample mean 5.0)"));
    }

    #[test]
    fn empty_data_raises_statistics_error() {
        let msg = "mean requires at least one data point";
        for r in [
            fit_lognormal(&[]),
            fit_poisson(&[]),
            fit_negative_binomial(&[], true),
        ] {
            assert_eq!(r.unwrap_err(), FitError::Statistics(msg));
        }
        // Python: min([]) -> ValueError("min() iterable argument is empty")
        assert_eq!(
            fit_pareto(&[]).unwrap_err(),
            FitError::Value("min() iterable argument is empty".into())
        );
    }

    #[test]
    fn single_point_matches_python() {
        // lognormal: variance 0 -> sigma 0 -> log(0)
        assert_eq!(
            fit_lognormal(&[100.0]).unwrap_err(),
            FitError::Math(CurveError::MathDomain)
        );
        // pareto: sum(log(x / x_m)) == 0 -> n / 0.0
        assert_eq!(
            fit_pareto(&[100.0]).unwrap_err(),
            FitError::Math(CurveError::FloatZeroDivision)
        );
        // poisson: fine
        let f = fit_poisson(&[3.0]).unwrap();
        close(f.log_likelihood, -3.0 + 3.0 * 3.0_f64.ln() - 6.0_f64.ln());
        // negative binomial: variance 0 <= mean
        assert!(matches!(
            fit_negative_binomial(&[3.0], true).unwrap_err(),
            FitError::Value(_)
        ));
    }

    #[test]
    fn non_positive_inputs_are_math_domain_errors() {
        assert_eq!(
            fit_lognormal(&[0.0, 5.0]).unwrap_err(),
            FitError::Math(CurveError::MathDomain)
        );
        // pareto with x_m == 0: x / x_m
        assert_eq!(
            fit_pareto(&[0.0, 5.0]).unwrap_err(),
            FitError::Math(CurveError::FloatZeroDivision)
        );
        // poisson with a zero mean: log(0)
        assert_eq!(
            fit_poisson(&[0.0, 0.0]).unwrap_err(),
            FitError::Math(CurveError::MathDomain)
        );
        // lgamma(k + 1) at a pole
        assert_eq!(
            fit_poisson(&[-1.0, 5.0]).unwrap_err(),
            FitError::Math(CurveError::MathDomain)
        );
    }
}
