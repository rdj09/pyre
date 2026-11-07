//! Exposure curves (MBBEFD, mixed exponential, Riebesell), ILF functions and the
//! per-layer exposure-share kernel. Float operations follow the pre-rewrite Python
//! order exactly; `CurveError` mirrors the exceptions Python's `math` raises.

use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CurveError {
    /// `ValueError("math domain error")` (log of non-positive, complex power result).
    Domain,
    /// `OverflowError("math range error")` (exp overflow).
    Range,
    /// `OverflowError` from a float power overflow.
    PowRange,
    /// `ZeroDivisionError("float division by zero")`.
    ZeroDiv,
    /// `ZeroDivisionError("0.0 cannot be raised to a negative power")`.
    ZeroPowNeg,
}

impl fmt::Display for CurveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            CurveError::Domain => "math domain error",
            CurveError::Range => "math range error",
            CurveError::PowRange => "(34, 'Numerical result out of range')",
            CurveError::ZeroDiv => "float division by zero",
            CurveError::ZeroPowNeg => "0.0 cannot be raised to a negative power",
        })
    }
}

impl std::error::Error for CurveError {}

type R = Result<f64, CurveError>;

fn div(a: f64, b: f64) -> R {
    if b == 0.0 {
        Err(CurveError::ZeroDiv)
    } else {
        Ok(a / b)
    }
}

fn exp(x: f64) -> R {
    let r = x.exp();
    if r.is_infinite() && x.is_finite() {
        Err(CurveError::Range)
    } else {
        Ok(r)
    }
}

fn ln(x: f64) -> R {
    if x <= 0.0 {
        Err(CurveError::Domain)
    } else {
        Ok(x.ln())
    }
}

/// Python `base ** exponent` for floats.
fn pow(base: f64, exponent: f64) -> R {
    if base == 0.0 && exponent < 0.0 {
        return Err(CurveError::ZeroPowNeg);
    }
    if base < 0.0 && exponent.is_finite() && exponent != exponent.trunc() {
        return Err(CurveError::Domain); // Python returns a complex number here
    }
    let r = base.powf(exponent);
    if r.is_infinite() && base.is_finite() && exponent.is_finite() {
        Err(CurveError::PowRange)
    } else {
        Ok(r)
    }
}

/// MBBEFD exposure curve with Bernegger parameter `c`.
pub fn mbbefd_curve_c(c: f64, curve_position: f64) -> R {
    let b = exp(3.1 - 0.15 * (1.0 + c) * c)?;
    let g = exp((0.78 + 0.12 * c) * c)?;
    let numerator = (g - 1.0) * b + (1.0 - b * g) * pow(b, curve_position)?;
    let top = ln(div(numerator, 1.0 - b)?)?;
    div(top, ln(b * g)?)
}

/// Mixed exponential limited-severity curve; zero-mu components are skipped and
/// the parameter lists are zipped (the shorter wins).
pub fn mixed_exponential_curve(mus: &[f64], weights: &[f64], curve_position: f64) -> R {
    let mut total = 0.0;
    for (&mu, &weight) in mus.iter().zip(weights) {
        if mu != 0.0 {
            let contribution = (1.0 - exp((-1.0 / mu) * curve_position)?) * mu;
            total += contribution * weight;
        }
    }
    Ok(total)
}

/// Riebesell curve; `limit = None` evaluates at `attachment` alone.
pub fn riebesell_curve(attachment: f64, limit: Option<f64>, z_value: f64, base_limit: f64) -> R {
    let top = match limit {
        None => attachment,
        Some(l) => attachment + l,
    };
    let ratio = div(top, base_limit)?;
    let exponent = ln(1.0 + z_value)? / std::f64::consts::LN_2;
    pow(ratio, exponent)
}

pub fn pareto_limited_severity(x: f64, alpha: f64) -> R {
    if x <= 0.0 {
        Ok(0.0)
    } else {
        Ok(1.0 - pow(div(alpha, alpha + x)?, alpha - 1.0)?)
    }
}

pub fn pareto_ilf(limit_1: f64, limit_2: f64, alpha: f64) -> R {
    let numerator = pareto_limited_severity(limit_2, alpha)?;
    div(numerator, pareto_limited_severity(limit_1, alpha)?)
}

/// `limit = None` gives 0.0.
pub fn power_ilf(limit: Option<f64>, basic_limit: f64, power_parameter: f64) -> R {
    match limit {
        None => Ok(0.0),
        Some(l) => pow(div(l, basic_limit)?, power_parameter),
    }
}

/// A resolved exposure curve, ready to evaluate at a position.
#[derive(Debug, Clone, PartialEq)]
pub enum CurveSpec {
    Mbbefd {
        c: f64,
    },
    MixedExponential {
        mus: Vec<f64>,
        weights: Vec<f64>,
    },
    /// Evaluated at attachment `position * base_limit` with no limit.
    Riebesell {
        z_value: f64,
        base_limit: f64,
    },
}

impl CurveSpec {
    pub fn eval(&self, position: f64) -> R {
        match self {
            CurveSpec::Mbbefd { c } => mbbefd_curve_c(*c, position),
            CurveSpec::MixedExponential { mus, weights } => {
                mixed_exponential_curve(mus, weights, position)
            }
            CurveSpec::Riebesell {
                z_value,
                base_limit,
            } => riebesell_curve(position * base_limit, None, *z_value, *base_limit),
        }
    }
}

/// Exposure share of each `(occurrence_attachment, occurrence_limit)` layer on one
/// policy `(attachment, limit)`.
pub fn exposure_layer_shares(
    curve: &CurveSpec,
    policy_attachment: f64,
    policy_limit: f64,
    layers: &[(f64, f64)],
) -> Result<Vec<f64>, CurveError> {
    let total = policy_attachment + policy_limit;
    let mut out = Vec::with_capacity(layers.len());
    for &(layer_att, layer_lim) in layers {
        let bottom = (policy_attachment + layer_att).min(total);
        let top = if layer_lim + layer_att < policy_limit {
            policy_attachment + layer_lim + layer_att
        } else {
            total
        };
        let policy_lower = curve.eval(div(policy_attachment, total)?)?;
        let policy_higher = curve.eval(div(total, total)?)?;
        let treaty_lower = curve.eval(div(bottom, total)?)?;
        let treaty_higher = curve.eval(div(top, total)?)?;
        out.push(div(
            treaty_higher - treaty_lower,
            policy_higher - policy_lower,
        )?);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(a: f64, b: f64) {
        assert!((a - b).abs() <= 1e-12 + 1e-9 * b.abs(), "{a} vs {b}");
    }

    #[test]
    fn mbbefd_golden_points() {
        let positions = [0.0, 0.1, 0.25, 0.5, 0.9, 1.0];
        // swissRe PERSONAL_LINES c=1.5 and COMMERCIAL_LINES_SMALL c=2.0
        for (c, vals) in [
            (
                1.5,
                [
                    0.0,
                    0.2092973277827011,
                    0.40382023127744626,
                    0.6349367746669915,
                    0.9314005946611862,
                    1.0,
                ],
            ),
            (
                2.0,
                [
                    0.0,
                    0.26666041925501494,
                    0.46723325573071794,
                    0.6827917342169216,
                    0.9417361253107476,
                    1.0,
                ],
            ),
        ] {
            for (p, v) in positions.iter().zip(vals) {
                close(mbbefd_curve_c(c, *p).unwrap(), v);
            }
        }
    }

    #[test]
    fn mixed_exponential_golden_points() {
        close(
            mixed_exponential_curve(&[0.2, 1.5], &[0.7, 0.3], 0.5).unwrap(),
            0.25606901043444896,
        );
        close(
            mixed_exponential_curve(&[0.2, 1.5], &[0.7, 0.3], 1.0).unwrap(),
            0.3580189838554616,
        );
        close(
            mixed_exponential_curve(&[0.1, 0.0, 2.0], &[0.5, 0.2, 0.3], 1.0).unwrap(),
            0.2860793341759318,
        );
    }

    #[test]
    fn riebesell_golden_points() {
        close(riebesell_curve(0.0, Some(1e6), 0.25, 1e6).unwrap(), 1.0); // at base limit
        close(riebesell_curve(1e5, Some(4e5), 0.25, 1e6).unwrap(), 0.8);
        close(
            riebesell_curve(1e6, Some(2e6), 0.25, 1e6).unwrap(),
            1.4242910214581148,
        );
        close(riebesell_curve(2e6, None, 0.25, 1e6).unwrap(), 1.25);
        assert_eq!(riebesell_curve(0.0, None, 0.25, 1e6).unwrap(), 0.0);
    }

    #[test]
    fn ilf_golden_points() {
        close(pareto_ilf(1e5, 5e5, 1.5).unwrap(), 1.0021492299590706);
        close(pareto_ilf(5e5, 1e5, 2.5).unwrap(), 0.9999998861849422);
        assert_eq!(pareto_ilf(0.0, 1e6, 1.5), Err(CurveError::ZeroDiv));
        close(power_ilf(Some(1e5), 1e6, 0.3).unwrap(), 0.5011872336272724);
        close(power_ilf(Some(2e6), 1e6, 0.7).unwrap(), 1.624504792712471);
        assert_eq!(power_ilf(None, 1e6, 0.7).unwrap(), 0.0);
    }

    #[test]
    fn domain_errors() {
        assert_eq!(
            riebesell_curve(1.0, None, -2.0, 1.0),
            Err(CurveError::Domain)
        );
        assert_eq!(
            riebesell_curve(1.0, None, 0.25, 0.0),
            Err(CurveError::ZeroDiv)
        );
        assert_eq!(
            mixed_exponential_curve(&[1e-5], &[1.0], -1.0),
            Err(CurveError::Range)
        );
    }

    #[test]
    fn layer_shares_full_layer_is_one() {
        let curve = CurveSpec::Mbbefd { c: 3.0 };
        let s = exposure_layer_shares(&curve, 0.0, 1e6, &[(0.0, 1e6), (0.0, 5e5)]).unwrap();
        close(s[0], 1.0);
        assert!(s[1] > 0.0 && s[1] < 1.0);
        assert_eq!(
            exposure_layer_shares(&curve, 0.0, 0.0, &[(0.0, 1.0)]),
            Err(CurveError::ZeroDiv)
        );
    }
}
