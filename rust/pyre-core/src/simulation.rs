//! Monte Carlo aggregate ceded-loss simulation and empirical tail measures.

use rand::{Rng, SeedableRng};
use rand_distr::{Distribution, Gamma, LogNormal, Pareto, Poisson};
use rand_pcg::Pcg64;

use crate::treaty::LayerSpec;
use crate::CoreError;

/// Claim-count distribution.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Frequency {
    Poisson {
        lambda: f64,
    },
    /// Gamma(r, (1-p)/p) mixture of Poisson.
    NegativeBinomial {
        r: f64,
        p: f64,
    },
}

/// Claim-severity distribution.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Severity {
    LogNormal {
        mu: f64,
        sigma: f64,
    },
    /// `x_m * paretovariate(alpha)`.
    Pareto {
        x_m: f64,
        alpha: f64,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub enum SimError {
    Core(CoreError),
    InvalidParameter(String),
}

impl std::fmt::Display for SimError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            SimError::Core(e) => write!(f, "{e}"),
            SimError::InvalidParameter(m) => write!(f, "{m}"),
        }
    }
}

impl std::error::Error for SimError {}

impl From<CoreError> for SimError {
    fn from(e: CoreError) -> Self {
        SimError::Core(e)
    }
}

enum CountSampler {
    Zero,
    Poisson(Poisson<f64>),
    Mixed(Gamma<f64>),
}

fn invalid<E: std::fmt::Display>(what: &str) -> impl FnOnce(E) -> SimError + '_ {
    move |e| SimError::InvalidParameter(format!("invalid {what} parameters: {e}"))
}

fn poisson(lambda: f64) -> Result<Poisson<f64>, SimError> {
    Poisson::new(lambda).map_err(invalid("Poisson"))
}

fn count_sampler(freq: Frequency) -> Result<CountSampler, SimError> {
    match freq {
        Frequency::Poisson { lambda } => {
            if lambda == 0.0 {
                Ok(CountSampler::Zero)
            } else {
                Ok(CountSampler::Poisson(poisson(lambda)?))
            }
        }
        Frequency::NegativeBinomial { r, p } => {
            // Validated up front: p = 0 divides by zero, p = 1 gives a zero Gamma scale.
            if !(p > 0.0 && p < 1.0) {
                return Err(SimError::InvalidParameter(format!(
                    "invalid negative binomial parameters: p must satisfy 0 < p < 1, got {p}"
                )));
            }
            if !(r.is_finite() && r > 0.0) {
                return Err(SimError::InvalidParameter(format!(
                    "invalid negative binomial parameters: r must be finite and > 0, got {r}"
                )));
            }
            Ok(CountSampler::Mixed(
                Gamma::new(r, (1.0 - p) / p).map_err(invalid("negative binomial"))?,
            ))
        }
    }
}

impl CountSampler {
    fn sample<R: Rng + ?Sized>(&self, rng: &mut R) -> Result<u64, SimError> {
        Ok(match self {
            CountSampler::Zero => 0,
            CountSampler::Poisson(d) => d.sample(rng) as u64,
            CountSampler::Mixed(g) => {
                let lam: f64 = g.sample(rng);
                if lam <= 0.0 {
                    // A Gamma draw can underflow to exactly 0: no claims this year.
                    0
                } else {
                    // Poisson::new also fails for a non-finite lam or lam > MAX_LAMBDA
                    // (e.g. p = 1e-30): raise, like the direct Poisson path.
                    poisson(lam)?.sample(rng) as u64
                }
            }
        })
    }
}

enum SevSampler {
    LogNormal(LogNormal<f64>),
    Pareto(Pareto<f64>),
}

fn sev_sampler(sev: Severity) -> Result<SevSampler, SimError> {
    match sev {
        Severity::LogNormal { mu, sigma } => Ok(SevSampler::LogNormal(
            LogNormal::new(mu, sigma).map_err(invalid("lognormal"))?,
        )),
        Severity::Pareto { x_m, alpha } => Ok(SevSampler::Pareto(
            Pareto::new(x_m, alpha).map_err(invalid("Pareto"))?,
        )),
    }
}

impl SevSampler {
    fn sample<R: Rng + ?Sized>(&self, rng: &mut R) -> f64 {
        match self {
            SevSampler::LogNormal(d) => d.sample(rng),
            SevSampler::Pareto(d) => d.sample(rng),
        }
    }
}

/// Simulate `n_simulations` years of aggregate ceded loss for each layer (outer vec is in
/// `layers` order). `seed = None` draws entropy from the OS.
pub fn simulate_ceded_losses(
    freq: Frequency,
    sev: Severity,
    layers: &[LayerSpec],
    n_simulations: usize,
    seed: Option<u64>,
) -> Result<Vec<Vec<f64>>, SimError> {
    let counts = count_sampler(freq)?;
    let sevs = sev_sampler(sev)?;
    // Fail eagerly (before sampling) on a layer that cannot be evaluated.
    for l in layers {
        l.loss(0.0)?;
    }
    let mut rng = match seed {
        Some(s) => Pcg64::seed_from_u64(s),
        None => Pcg64::from_os_rng(),
    };
    let mut out: Vec<Vec<f64>> = vec![Vec::with_capacity(n_simulations); layers.len()];
    let mut totals = vec![0.0f64; layers.len()];
    for _ in 0..n_simulations {
        totals.iter_mut().for_each(|t| *t = 0.0);
        let n = counts.sample(&mut rng)?;
        for _ in 0..n {
            let gross = sevs.sample(&mut rng);
            for (t, l) in totals.iter_mut().zip(layers) {
                *t += l.loss(gross)?;
            }
        }
        for (o, t) in out.iter_mut().zip(&totals) {
            o.push(*t);
        }
    }
    Ok(out)
}

/// VaR (or TVaR) of `losses` at `confidence`. VaR is the sorted element at index
/// `min(max(ceil(c*n)-1, 0), n-1)`; TVaR is the mean of all losses `>= VaR`.
/// Returns `None` for an empty slice.
pub fn tail_measure(losses: &[f64], confidence: f64, use_tvar: bool) -> Option<f64> {
    let n = losses.len();
    if n == 0 {
        return None;
    }
    let mut sorted = losses.to_vec();
    sorted.sort_by(|a, b| a.total_cmp(b));
    let raw = (confidence * n as f64).ceil() as i64 - 1;
    let idx = raw.max(0).min(n as i64 - 1) as usize;
    let var = sorted[idx];
    if !use_tvar {
        return Some(var);
    }
    let tail = &sorted[idx..];
    let tail: Vec<f64> = tail.iter().copied().filter(|&x| x >= var).collect();
    Some(tail.iter().sum::<f64>() / tail.len() as f64)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::treaty::ContractType;

    fn pass_through() -> LayerSpec {
        LayerSpec {
            layer_id: 1,
            layer_type: ContractType::ExcessOfLoss,
            attachment: 0.0,
            limit: 1e18,
            sum_insured: None,
        }
    }

    #[test]
    fn poisson_high_lambda_terminates_and_is_seeded() {
        let f = Frequency::Poisson { lambda: 1000.0 };
        let s = Severity::Pareto {
            x_m: 1.0,
            alpha: 50.0,
        };
        let a = simulate_ceded_losses(f, s, &[pass_through()], 50, Some(3)).unwrap();
        let b = simulate_ceded_losses(f, s, &[pass_through()], 50, Some(3)).unwrap();
        assert_eq!(a, b);
        let mean = a[0].iter().sum::<f64>() / 50.0;
        assert!((mean / (1000.0 * 50.0 / 49.0) - 1.0).abs() < 0.05);
    }

    #[test]
    fn negative_binomial_bad_parameters_are_invalid_not_zero_claims() {
        let s = Severity::Pareto {
            x_m: 1.0,
            alpha: 50.0,
        };
        for (r, p) in [
            (4.0, 0.0),
            (4.0, 1e-30),
            (4.0, 1.0),
            (4.0, -0.5),
            (4.0, f64::NAN),
            (0.0, 0.5),
            (f64::INFINITY, 0.5),
        ] {
            let f = Frequency::NegativeBinomial { r, p };
            let res = simulate_ceded_losses(f, s, &[pass_through()], 10, Some(1));
            assert!(
                matches!(res, Err(SimError::InvalidParameter(_))),
                "r={r} p={p}: {res:?}"
            );
        }
    }

    #[test]
    fn tail_measure_basic() {
        let l = [1.0, 2.0, 3.0, 4.0];
        assert_eq!(tail_measure(&l, 0.5, false), Some(2.0));
        assert_eq!(tail_measure(&l, 0.5, true), Some(3.0));
        assert_eq!(tail_measure(&[], 0.5, true), None);
    }
}
