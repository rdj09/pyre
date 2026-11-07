//! Regression and development-curve fitting helpers (exponential, power, Weibull and
//! inverse-power/Sherman curves) plus residual diagnostics.
//!
//! Line-for-line port of the pre-rewrite Python `pyre.models.Experience.curve_fitting`,
//! including which error each degenerate input raises (see [`CurveError`]).
//!
//! Source: Lyons, G., Forster, W., Kedney, P., Warren, R., & Wilkinson, H. (n.d.).
//! Claims Reserving Working Party Paper.
//! <https://www.actuaries.org.uk/system/files/documents/pdf/lyons.pdf>

use std::fmt;

/// Failure modes, named after the Python exception each one maps to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CurveError {
    /// Python `int / int` by zero: `ZeroDivisionError("division by zero")` (empty input).
    ZeroDivision,
    /// Python `float / 0.0`: `ZeroDivisionError("float division by zero")`.
    FloatZeroDivision,
    /// `math.log` / `math.sqrt` of an invalid argument: `ValueError("math domain error")`.
    MathDomain,
    /// `math.exp` overflow: `OverflowError("math range error")`.
    MathRange,
    /// Float `**` overflow: `OverflowError("(34, 'Numerical result out of range')")`.
    PowRange,
}

impl fmt::Display for CurveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            CurveError::ZeroDivision => "division by zero",
            CurveError::FloatZeroDivision => "float division by zero",
            CurveError::MathDomain => "math domain error",
            CurveError::MathRange => "math range error",
            CurveError::PowRange => "(34, 'Numerical result out of range')",
        })
    }
}

impl std::error::Error for CurveError {}

/// Summary of standardised residuals returned by [`assess_error_assumptions`].
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ErrorAssessment {
    pub proportion_positive: f64,
    pub proportion_outside_range: f64,
    pub mean_residual: f64,
    pub std_residual: f64,
}

type CurveResult<T> = Result<T, CurveError>;

// ---- Python-parity math helpers -----------------------------------------------------------

/// `math.log`: non-positive arguments raise `ValueError` (NaN passes through).
pub(crate) fn ln(x: f64) -> CurveResult<f64> {
    if x <= 0.0 {
        Err(CurveError::MathDomain)
    } else {
        Ok(x.ln())
    }
}

/// `math.sqrt`: negative arguments raise `ValueError` (NaN passes through).
pub(crate) fn sqrt(x: f64) -> CurveResult<f64> {
    if x < 0.0 {
        Err(CurveError::MathDomain)
    } else {
        Ok(x.sqrt())
    }
}

/// `math.exp`: overflow from a finite argument raises `OverflowError`.
pub(crate) fn exp(x: f64) -> CurveResult<f64> {
    let r = x.exp();
    if r.is_infinite() && x.is_finite() {
        Err(CurveError::MathRange)
    } else {
        Ok(r)
    }
}

/// Python `x ** 2` on floats: overflow from a finite operand raises `OverflowError`.
pub(crate) fn sq(x: f64) -> CurveResult<f64> {
    let r = x * x;
    if r.is_infinite() && x.is_finite() {
        Err(CurveError::PowRange)
    } else {
        Ok(r)
    }
}

/// Python `base ** exponent` on floats (base > 0 here): overflow raises `OverflowError`.
pub(crate) fn pow(base: f64, exponent: f64) -> CurveResult<f64> {
    let r = base.powf(exponent);
    if r.is_infinite() && base.is_finite() && exponent.is_finite() {
        Err(CurveError::PowRange)
    } else {
        Ok(r)
    }
}

/// Python `sum()` over floats (CPython >= 3.12 uses Neumaier compensated summation).
pub(crate) fn py_sum<I: Iterator<Item = f64>>(it: I) -> f64 {
    let mut total = 0.0_f64;
    let mut c = 0.0_f64;
    for x in it {
        let t = total + x;
        if total.abs() >= x.abs() {
            c += (total - t) + x;
        } else {
            c += (x - t) + total;
        }
        total = t;
    }
    if c != 0.0 && c.is_finite() {
        total += c;
    }
    total
}

/// `sum(values) / len(values)`; an empty input is `int / int`.
fn mean(values: &[f64]) -> CurveResult<f64> {
    if values.is_empty() {
        return Err(CurveError::ZeroDivision);
    }
    Ok(py_sum(values.iter().copied()) / values.len() as f64)
}

/// Python float division: a zero divisor raises `ZeroDivisionError`.
pub(crate) fn fdiv(numerator: f64, divisor: f64) -> CurveResult<f64> {
    if divisor == 0.0 {
        Err(CurveError::FloatZeroDivision)
    } else {
        Ok(numerator / divisor)
    }
}

// ---- kernels ------------------------------------------------------------------------------

/// Least-squares `(slope, intercept)`. The numerator pairs `x` with `y` (zip truncation);
/// the means and denominator use each input in full.
pub fn linear_regression(x: &[f64], y: &[f64]) -> CurveResult<(f64, f64)> {
    let mean_x = mean(x)?;
    let mean_y = mean(y)?;

    let numerator = py_sum(
        x.iter()
            .zip(y)
            .map(|(xi, yi)| (xi - mean_x) * (yi - mean_y)),
    );
    let squares = x
        .iter()
        .map(|xi| sq(xi - mean_x))
        .collect::<CurveResult<Vec<_>>>()?;
    let denominator = py_sum(squares.into_iter());

    let slope = fdiv(numerator, denominator)?;
    let intercept = mean_y - slope * mean_x;
    Ok((slope, intercept))
}

/// Fits `rj = exp(a + b * t)` to incremental age-to-age factors; returns `(a, b)`.
pub fn exponential_fit(
    age_to_age_factors: &[f64],
    time_periods: &[f64],
) -> CurveResult<(f64, f64)> {
    let ln_rj = age_to_age_factors
        .iter()
        .map(|rj| ln(rj - 1.0))
        .collect::<CurveResult<Vec<_>>>()?;
    let (b, a) = linear_regression(time_periods, &ln_rj)?;
    Ok((a, b))
}

/// Fits `Rj = a * b^t` to cumulative age-to-age factors; returns `(a, b)`.
pub fn power_fit(age_to_age_factors: &[f64], time_periods: &[f64]) -> CurveResult<(f64, f64)> {
    let ln_ln_rj = age_to_age_factors
        .iter()
        .map(|r| ln(ln(*r)?))
        .collect::<CurveResult<Vec<_>>>()?;
    let (ln_b, ln_ln_a) = linear_regression(time_periods, &ln_ln_rj)?;
    let a = exp(exp(ln_ln_a)?)?;
    let b = exp(ln_b)?;
    Ok((a, b))
}

/// Fits `Rj = 1 / (1 - exp(-a * t^b))` to cumulative age-to-age factors; returns `(a, b)`.
pub fn weibull_fit(age_to_age_factors: &[f64], time_periods: &[f64]) -> CurveResult<(f64, f64)> {
    let transformed = age_to_age_factors
        .iter()
        .map(|r| {
            let inner = 1.0 - fdiv(1.0, *r)?;
            ln(-ln(inner)?)
        })
        .collect::<CurveResult<Vec<_>>>()?;
    let ln_t = time_periods
        .iter()
        .map(|t| ln(*t))
        .collect::<CurveResult<Vec<_>>>()?;
    let (b, ln_a) = linear_regression(&ln_t, &transformed)?;
    let a = exp(ln_a)?;
    Ok((a, b))
}

/// Fits the Sherman (inverse power) curve `rj = a * (t + c)^b`, choosing the candidate `c`
/// with the smallest standard error (the first one wins ties); returns `(a, b, c)`.
/// With no usable candidate it returns `(0, 0, 0)`.
pub fn inverse_power_fit(
    age_to_age_factors: &[f64],
    time_periods: &[f64],
    c_values: &[f64],
) -> CurveResult<(f64, f64, f64)> {
    let standard_error = |a: f64, b: f64, c: f64| -> CurveResult<f64> {
        let predicted = time_periods
            .iter()
            .map(|t| Ok(a * pow(t + c, b)?))
            .collect::<CurveResult<Vec<f64>>>()?;
        let errors = age_to_age_factors
            .iter()
            .zip(&predicted)
            .map(|(rj, pred)| sq(rj - pred))
            .collect::<CurveResult<Vec<_>>>()?;
        if errors.is_empty() {
            return Err(CurveError::ZeroDivision);
        }
        let n = errors.len() as f64;
        sqrt(py_sum(errors.into_iter()) / n)
    };

    let (mut best_a, mut best_b, mut best_c) = (0.0, 0.0, 0.0);
    let mut min_standard_error = f64::INFINITY;

    for &c in c_values {
        let ln_rj = age_to_age_factors
            .iter()
            .map(|rj| ln(rj - 1.0))
            .collect::<CurveResult<Vec<_>>>()?;
        let ln_t_plus_c = time_periods
            .iter()
            .map(|t| ln(t + c))
            .collect::<CurveResult<Vec<_>>>()?;
        let (b, ln_a) = linear_regression(&ln_t_plus_c, &ln_rj)?;
        let a = exp(ln_a)?;
        let se = standard_error(a, b, c)?;

        if se < min_standard_error {
            min_standard_error = se;
            best_a = a;
            best_b = b;
            best_c = c;
        }
    }
    Ok((best_a, best_b, best_c))
}

/// Residuals divided by the residual standard deviation estimate. A saturated fit
/// (`n <= num_parameters`) or a perfect fit has no meaningful scale and yields zeros.
pub fn residuals_standardised(
    actual: &[f64],
    expected: &[f64],
    num_parameters: i64,
) -> CurveResult<Vec<f64>> {
    let residuals: Vec<f64> = actual.iter().zip(expected).map(|(a, e)| a - e).collect();

    let denom = (actual.len() as i64).saturating_sub(num_parameters);
    let sigma_squared = if denom > 0 {
        let squares = residuals
            .iter()
            .map(|r| sq(*r))
            .collect::<CurveResult<Vec<_>>>()?;
        py_sum(squares.into_iter()) / denom as f64
    } else {
        0.0
    };
    let sigma = sqrt(sigma_squared)?;
    if sigma == 0.0 {
        return Ok(vec![0.0; residuals.len()]);
    }
    Ok(residuals.into_iter().map(|r| r / sigma).collect())
}

/// Coefficient of determination `1 - RSS / TSS`.
pub fn r_squared(actual: &[f64], expected: &[f64]) -> CurveResult<f64> {
    let mean_actual = mean(actual)?;
    let tss_terms = actual
        .iter()
        .map(|a| sq(a - mean_actual))
        .collect::<CurveResult<Vec<_>>>()?;
    let total_sum_of_squares = py_sum(tss_terms.into_iter());
    let rss_terms = actual
        .iter()
        .zip(expected)
        .map(|(a, e)| sq(a - e))
        .collect::<CurveResult<Vec<_>>>()?;
    let residual_sum_of_squares = py_sum(rss_terms.into_iter());
    Ok(1.0 - fdiv(residual_sum_of_squares, total_sum_of_squares)?)
}

/// Proportion of positive and of outside-(-2, 2) standardised residuals, plus their mean
/// and (population) standard deviation.
pub fn assess_error_assumptions(
    actual: &[f64],
    expected: &[f64],
    num_parameters: i64,
) -> CurveResult<ErrorAssessment> {
    let residuals = residuals_standardised(actual, expected, num_parameters)?;
    if residuals.is_empty() {
        return Err(CurveError::ZeroDivision);
    }
    let n = residuals.len() as f64;

    let proportion_positive = residuals.iter().filter(|r| **r > 0.0).count() as f64 / n;
    let proportion_outside_range =
        residuals.iter().filter(|r| **r < -2.0 || **r > 2.0).count() as f64 / n;

    let mean_residual = py_sum(residuals.iter().copied()) / n;
    let deviations = residuals
        .iter()
        .map(|r| sq(r - mean_residual))
        .collect::<CurveResult<Vec<_>>>()?;
    let std_residual = sqrt(py_sum(deviations.into_iter()) / n)?;

    Ok(ErrorAssessment {
        proportion_positive,
        proportion_outside_range,
        mean_residual,
        std_residual,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const T: [f64; 5] = [1.0, 2.0, 3.0, 4.0, 5.0];
    const F: [f64; 5] = [1.9, 1.5, 1.25, 1.12, 1.05];
    const EXPECTED: [f64; 5] = [1.85, 1.52, 1.22, 1.14, 1.06];

    fn close(a: f64, b: f64) {
        assert!(
            (a - b).abs() <= 1e-12 + 1e-9 * b.abs(),
            "{a} != {b} (golden)"
        );
    }

    #[test]
    fn linear_regression_matches_golden() {
        let (s, i) = linear_regression(&T, &[2.0, 4.1, 5.9, 8.2, 9.8]).unwrap();
        close(s, 1.9700000000000002);
        close(i, 0.08999999999999986);
    }

    #[test]
    fn linear_regression_zero_variance_is_float_zero_division() {
        let e = linear_regression(&[1.0, 1.0], &[1.0, 2.0]).unwrap_err();
        assert_eq!(e, CurveError::FloatZeroDivision);
        assert_eq!(e.to_string(), "float division by zero");
    }

    #[test]
    fn linear_regression_empty_is_int_zero_division() {
        let e = linear_regression(&[], &[1.0]).unwrap_err();
        assert_eq!(e, CurveError::ZeroDivision);
        assert_eq!(e.to_string(), "division by zero");
        assert_eq!(
            linear_regression(&[1.0], &[]).unwrap_err(),
            CurveError::ZeroDivision
        );
    }

    #[test]
    fn linear_regression_zip_truncates_numerator_only() {
        // mean_x = 2, mean_y = 1.5; numerator = (-1)(-0.5) + 0 = 0.5; denominator = 2
        let (s, i) = linear_regression(&[1.0, 2.0, 3.0], &[1.0, 2.0]).unwrap();
        close(s, 0.25);
        close(i, 1.0);
    }

    #[test]
    fn exponential_fit_matches_golden() {
        let (a, b) = exponential_fit(&F, &T).unwrap();
        close(a, 0.7021983880113927);
        close(b, -0.7207859871432472);
    }

    #[test]
    fn exponential_fit_factor_at_or_below_one_is_domain_error() {
        let e = exponential_fit(&[0.9, 1.5], &[1.0, 2.0]).unwrap_err();
        assert_eq!(e, CurveError::MathDomain);
        assert_eq!(e.to_string(), "math domain error");
        assert_eq!(
            exponential_fit(&[1.0, 1.5], &[1.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
    }

    #[test]
    fn power_fit_matches_golden() {
        let (a, b) = power_fit(&F, &T).unwrap();
        close(a, 3.9622625362409494);
        close(b, 0.5257967013867703);
    }

    #[test]
    fn power_fit_factor_at_or_below_one_is_domain_error() {
        // log(1) = 0 -> log(0); log(0.5) < 0 -> log(negative)
        assert_eq!(
            power_fit(&[1.0, 2.0], &[1.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
        assert_eq!(
            power_fit(&[0.5, 2.0], &[1.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
    }

    #[test]
    fn power_fit_exp_overflow_is_range_error() {
        // slope of ln(ln(R)) on t is ~997, so exp(ln_b) overflows
        let e = power_fit(&[1.5, 3.0], &[0.0, 1e-3]).unwrap_err();
        assert_eq!(e, CurveError::MathRange);
        assert_eq!(e.to_string(), "math range error");
    }

    #[test]
    fn weibull_fit_matches_golden() {
        let (a, b) = weibull_fit(&F, &T).unwrap();
        close(a, 0.6799208467548568);
        close(b, 0.8614906466307065);
    }

    #[test]
    fn weibull_fit_error_paths() {
        // 1 / 0.0
        assert_eq!(
            weibull_fit(&[0.0, 2.0], &[1.0, 2.0]).unwrap_err(),
            CurveError::FloatZeroDivision
        );
        // Rj = 1 -> log(0)
        assert_eq!(
            weibull_fit(&[1.0, 2.0], &[1.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
        // Rj < 0 -> log(1 - 1/Rj) > 0 -> log(negative)
        assert_eq!(
            weibull_fit(&[-1.0, 2.0], &[1.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
        // t <= 0
        assert_eq!(
            weibull_fit(&[1.9, 1.5], &[0.0, 2.0]).unwrap_err(),
            CurveError::MathDomain
        );
    }

    #[test]
    fn inverse_power_fit_matches_golden() {
        let cs = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0];
        let (a, b, c) = inverse_power_fit(&F, &T, &cs).unwrap();
        close(a, 6.777881680055974);
        close(b, -2.563987968587909);
        close(c, 1.0);
    }

    #[test]
    fn inverse_power_fit_no_candidates_returns_zeros() {
        assert_eq!(inverse_power_fit(&F, &T, &[]).unwrap(), (0.0, 0.0, 0.0));
    }

    #[test]
    fn inverse_power_fit_first_minimum_wins_ties() {
        // Identical candidates tie on standard error; strict `<` keeps the first.
        let cs = [1.0, 1.0];
        let (_, _, c) = inverse_power_fit(&F, &T, &cs).unwrap();
        assert_eq!(c, 1.0);
        // A NaN standard error is never selected.
        let r = inverse_power_fit(&[1.5, f64::NAN], &[1.0, 2.0], &[1.0]).unwrap();
        assert_eq!(r, (0.0, 0.0, 0.0));
    }

    #[test]
    fn inverse_power_fit_error_paths() {
        assert_eq!(
            inverse_power_fit(&[0.9, 1.5], &[1.0, 2.0], &[1.0]).unwrap_err(),
            CurveError::MathDomain
        );
        // t + c <= 0
        assert_eq!(
            inverse_power_fit(&F, &T, &[-1.0]).unwrap_err(),
            CurveError::MathDomain
        );
        // all t + c equal -> zero variance
        assert_eq!(
            inverse_power_fit(&[1.5, 1.6], &[1.0, 1.0], &[1.0]).unwrap_err(),
            CurveError::FloatZeroDivision
        );
    }

    #[test]
    fn residuals_standardised_matches_golden() {
        let r = residuals_standardised(&F, &EXPECTED, 2).unwrap();
        let g = [
            1.3206763594884345,
            -0.5282705437953762,
            0.7924058156930642,
            -0.5282705437953703,
            -0.2641352718976881,
        ];
        assert_eq!(r.len(), 5);
        for (a, b) in r.iter().zip(g) {
            close(*a, b);
        }
    }

    #[test]
    fn residuals_standardised_saturated_and_perfect_fits_are_zero() {
        assert_eq!(
            residuals_standardised(&F, &EXPECTED, 5).unwrap(),
            vec![0.0; 5]
        );
        assert_eq!(
            residuals_standardised(&F, &EXPECTED, 9).unwrap(),
            vec![0.0; 5]
        );
        assert_eq!(residuals_standardised(&F, &F, 2).unwrap(), vec![0.0; 5]);
    }

    #[test]
    fn residuals_standardised_zip_truncates() {
        assert_eq!(
            residuals_standardised(&F, &EXPECTED[..3], 1).unwrap().len(),
            3
        );
    }

    #[test]
    fn r_squared_matches_golden() {
        close(r_squared(&F, &EXPECTED).unwrap(), 0.9909838127987923);
    }

    #[test]
    fn r_squared_error_paths() {
        assert_eq!(
            r_squared(&[2.0, 2.0], &[1.0, 3.0]).unwrap_err(),
            CurveError::FloatZeroDivision
        );
        assert_eq!(r_squared(&[], &[]).unwrap_err(), CurveError::ZeroDivision);
    }

    #[test]
    fn assess_error_assumptions_matches_golden() {
        let a = assess_error_assumptions(&F, &EXPECTED, 2).unwrap();
        close(a.mean_residual, 0.15848116313861285);
        close(a.std_residual, 0.7582108683804475);
        assert_eq!(a.proportion_outside_range, 0.0);
        assert_eq!(a.proportion_positive, 0.4);
    }

    #[test]
    fn assess_error_assumptions_empty_is_int_zero_division() {
        let e = assess_error_assumptions(&[], &[], 2).unwrap_err();
        assert_eq!(e, CurveError::ZeroDivision);
        assert_eq!(e.to_string(), "division by zero");
    }

    #[test]
    fn assess_error_assumptions_saturated_fit() {
        let a = assess_error_assumptions(&F, &EXPECTED, 5).unwrap();
        assert_eq!(a.proportion_positive, 0.0);
        assert_eq!(a.proportion_outside_range, 0.0);
        assert_eq!(a.mean_residual, 0.0);
        assert_eq!(a.std_residual, 0.0);
    }

    #[test]
    fn error_messages_match_python() {
        assert_eq!(CurveError::MathDomain.to_string(), "math domain error");
        assert_eq!(CurveError::MathRange.to_string(), "math range error");
        assert_eq!(
            CurveError::PowRange.to_string(),
            "(34, 'Numerical result out of range')"
        );
    }

    #[test]
    fn py_sum_is_compensated_like_cpython() {
        // CPython >= 3.12: sum([0.1] * 10) == 1.0 (naive left-to-right gives 0.9999999999999999)
        assert_eq!(py_sum([0.1; 10].iter().copied()), 1.0);
    }
}
