//! Monte Carlo aggregate ceded-loss simulation and empirical tail measures.

use rand::{Rng, SeedableRng};
use rand_distr::{Distribution, Gamma, LogNormal, Pareto, Poisson};
use rand_pcg::Pcg64;

use crate::treaty::LayerTerms;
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

/// Frequency and severity samplers for one simulated year.
struct YearSampler {
    counts: CountSampler,
    sevs: SevSampler,
}

impl YearSampler {
    fn new(freq: Frequency, sev: Severity) -> Result<Self, SimError> {
        Ok(YearSampler {
            counts: count_sampler(freq)?,
            sevs: sev_sampler(sev)?,
        })
    }

    /// Append one year's ground-up losses to `out`: a claim count, then that many
    /// severities, all from `rng` (the draw order every seeded result depends on).
    fn sample_year<R: Rng + ?Sized>(
        &self,
        rng: &mut R,
        out: &mut Vec<f64>,
    ) -> Result<(), SimError> {
        let n = self.counts.sample(rng)?;
        for _ in 0..n {
            out.push(self.sevs.sample(rng));
        }
        Ok(())
    }

    fn sample_years_into<R: Rng + ?Sized>(
        &self,
        rng: &mut R,
        n_years: usize,
        out: &mut GroundUp,
    ) -> Result<(), SimError> {
        out.year_offsets.reserve(n_years);
        for _ in 0..n_years {
            self.sample_year(rng, &mut out.losses)?;
            out.year_offsets.push(out.losses.len());
        }
        Ok(())
    }
}

/// Simulated ground-up losses in CSR layout: year `i` owns
/// `losses[year_offsets[i]..year_offsets[i + 1]]` (`year_offsets.len() == n_years + 1`).
#[derive(Debug, Clone, PartialEq, Default)]
pub struct GroundUp {
    pub year_offsets: Vec<usize>,
    pub losses: Vec<f64>,
}

impl GroundUp {
    /// No years.
    pub fn empty() -> Self {
        GroundUp {
            year_offsets: vec![0],
            losses: Vec::new(),
        }
    }

    /// Validate a CSR pair: offsets start at 0, never decrease and end at `losses.len()`.
    pub fn new(year_offsets: Vec<usize>, losses: Vec<f64>) -> Result<Self, SimError> {
        let bad = |m: &str| {
            Err(SimError::InvalidParameter(format!(
                "invalid ground-up losses: {m}"
            )))
        };
        if year_offsets.first() != Some(&0) {
            return bad("year_offsets must start with 0");
        }
        if year_offsets.windows(2).any(|w| w[1] < w[0]) {
            return bad("year_offsets must be non-decreasing");
        }
        if year_offsets.last() != Some(&losses.len()) {
            return bad("the last year offset must equal the number of losses");
        }
        Ok(GroundUp {
            year_offsets,
            losses,
        })
    }

    pub fn n_years(&self) -> usize {
        self.year_offsets.len().saturating_sub(1)
    }

    /// Ground-up losses of year `i` (panics if `i >= n_years`).
    pub fn year(&self, i: usize) -> &[f64] {
        &self.losses[self.year_offsets[i]..self.year_offsets[i + 1]]
    }

    pub fn years(&self) -> impl Iterator<Item = &[f64]> + '_ {
        self.year_offsets
            .windows(2)
            .map(move |w| &self.losses[w[0]..w[1]])
    }

    /// Annual ground-up totals `S`, summed in order from 0.0.
    pub fn annual_totals(&self) -> Vec<f64> {
        self.years()
            .map(|y| y.iter().fold(0.0, |acc, &x| acc + x))
            .collect()
    }

    /// Append `other`'s years after this one's.
    pub fn extend(&mut self, other: &GroundUp) {
        let base = self.losses.len();
        self.losses.extend_from_slice(&other.losses);
        self.year_offsets
            .extend(other.year_offsets.iter().skip(1).map(|o| o + base));
    }

    /// The years of `parts`, in order.
    pub fn concat<'a>(parts: impl IntoIterator<Item = &'a GroundUp>) -> GroundUp {
        let mut out = GroundUp::empty();
        for p in parts {
            out.extend(p);
        }
        out
    }
}

/// SplitMix64 finaliser (Steele, Lea and Flood 2014): a bijective 64-bit mixer.
pub fn splitmix64(x: u64) -> u64 {
    let mut z = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

/// Seed of chunk `chunk_index`: `splitmix64(splitmix64(seed) ^ chunk_index)`.
///
/// The seed is mixed before the chunk index is folded in. With `splitmix64(seed ^ k)`
/// seeds that differ only in their low bits would share chunk streams: seeds 42 and 43
/// both run chunks `{42 ^ k} = {43 ^ k}` for `k < 10` (in another order), i.e. the very
/// same simulated years and so identical results. Mixing first spreads nearby seeds
/// apart, so two seeds share a chunk stream only with probability ~`2^-64` per pair.
pub fn chunk_seed(seed: u64, chunk_index: u64) -> u64 {
    splitmix64(splitmix64(seed) ^ chunk_index)
}

fn chunk_rng(seed: u64, chunk_index: usize) -> Pcg64 {
    Pcg64::seed_from_u64(chunk_seed(seed, chunk_index as u64))
}

fn check_chunk_size(chunk_size: usize) -> Result<(), SimError> {
    if chunk_size == 0 {
        return Err(SimError::InvalidParameter(
            "chunk_size must be at least 1".to_string(),
        ));
    }
    Ok(())
}

/// Simulate `n_years` years of ground-up losses.
///
/// `chunk_size = None` draws every year from one PCG64 stream seeded with `seed` (the
/// stream `simulate_ceded_losses` has always used). `chunk_size = Some(c)` splits the
/// years into chunks of `c`; chunk `k` draws from its own stream seeded with
/// `chunk_seed(seed, k)`, so concatenating `simulate_ground_up_chunk(.., k, c)` for
/// `k = 0..m` equals `simulate_ground_up(m * c, .., Some(c))` exactly, and a shorter run
/// is a prefix of a longer one. `seed = None` draws entropy from the OS.
pub fn simulate_ground_up(
    freq: Frequency,
    sev: Severity,
    n_years: usize,
    seed: Option<u64>,
    chunk_size: Option<usize>,
) -> Result<GroundUp, SimError> {
    let sampler = YearSampler::new(freq, sev)?;
    let mut out = GroundUp::empty();
    match chunk_size {
        None => {
            let mut rng = match seed {
                Some(s) => Pcg64::seed_from_u64(s),
                None => Pcg64::from_os_rng(),
            };
            sampler.sample_years_into(&mut rng, n_years, &mut out)?;
        }
        Some(c) => {
            check_chunk_size(c)?;
            let base = seed.unwrap_or_else(|| Pcg64::from_os_rng().random());
            let mut done = 0;
            let mut k = 0;
            while done < n_years {
                let years = c.min(n_years - done);
                sampler.sample_years_into(&mut chunk_rng(base, k), years, &mut out)?;
                done += years;
                k += 1;
            }
        }
    }
    Ok(out)
}

/// Chunk `chunk_index` (`chunk_size` years) of the chunked run seeded with `seed`.
pub fn simulate_ground_up_chunk(
    freq: Frequency,
    sev: Severity,
    seed: u64,
    chunk_index: usize,
    chunk_size: usize,
) -> Result<GroundUp, SimError> {
    check_chunk_size(chunk_size)?;
    let sampler = YearSampler::new(freq, sev)?;
    let mut out = GroundUp::empty();
    sampler.sample_years_into(&mut chunk_rng(seed, chunk_index), chunk_size, &mut out)?;
    Ok(out)
}

/// Per-year results of one layer: annual ceded loss and reinstatement premium factor.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct LayerYears {
    pub ceded: Vec<f64>,
    pub reinstatement_premium_factor: Vec<f64>,
}

/// Apply each layer's occurrence and annual terms to every simulated year (outer vec in
/// `layers` order). See `LayerTerms::apply_year`.
pub fn apply_layers(
    ground_up: &GroundUp,
    layers: &[LayerTerms],
) -> Result<Vec<LayerYears>, CoreError> {
    let n = ground_up.n_years();
    let mut out: Vec<LayerYears> = layers
        .iter()
        .map(|_| LayerYears {
            ceded: Vec::with_capacity(n),
            reinstatement_premium_factor: Vec::with_capacity(n),
        })
        .collect();
    for year in ground_up.years() {
        for (o, l) in out.iter_mut().zip(layers) {
            let (c, f) = l.apply_year(year)?;
            o.ceded.push(c);
            o.reinstatement_premium_factor.push(f);
        }
    }
    Ok(out)
}

/// Simulate `n_simulations` years of annual ceded loss for each layer (outer vec is in
/// `layers` order). Equal to `apply_layers(simulate_ground_up(.., seed, None))`'s ceded
/// losses -- streamed one year at a time, so memory does not grow with the claim count.
/// For default terms these are the per-occurrence sums this function always returned.
/// `seed = None` draws entropy from the OS.
pub fn simulate_ceded_losses(
    freq: Frequency,
    sev: Severity,
    layers: &[LayerTerms],
    n_simulations: usize,
    seed: Option<u64>,
) -> Result<Vec<Vec<f64>>, SimError> {
    let sampler = YearSampler::new(freq, sev)?;
    // Fail eagerly (before sampling) on a layer that cannot be evaluated.
    for l in layers {
        l.occurrence.loss(0.0)?;
    }
    let mut rng = match seed {
        Some(s) => Pcg64::seed_from_u64(s),
        None => Pcg64::from_os_rng(),
    };
    let mut out: Vec<Vec<f64>> = vec![Vec::with_capacity(n_simulations); layers.len()];
    let mut year = Vec::new();
    for _ in 0..n_simulations {
        year.clear();
        sampler.sample_year(&mut rng, &mut year)?;
        for (o, l) in out.iter_mut().zip(layers) {
            o.push(l.apply_year(&year)?.0);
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
    use crate::treaty::{ContractType, LayerSpec};

    fn spec(layer_type: ContractType, attachment: f64, limit: f64) -> LayerSpec {
        LayerSpec {
            layer_id: 1,
            layer_type,
            attachment,
            limit,
            sum_insured: Some(5e5),
            cession: 1.0,
        }
    }

    fn pass_through() -> LayerTerms {
        LayerTerms::occurrence_only(spec(ContractType::ExcessOfLoss, 0.0, 1e18))
    }

    const FREQ: Frequency = Frequency::Poisson { lambda: 4.0 };
    const SEV: Severity = Severity::LogNormal {
        mu: 10.0,
        sigma: 1.2,
    };

    /// The pre-split `simulate_ceded_losses` loop, verbatim, as the reference.
    fn legacy_ceded(layers: &[LayerSpec], n: usize, seed: u64) -> Vec<Vec<f64>> {
        let counts = count_sampler(FREQ).unwrap();
        let sevs = sev_sampler(SEV).unwrap();
        let mut rng = Pcg64::seed_from_u64(seed);
        let mut out: Vec<Vec<f64>> = vec![Vec::with_capacity(n); layers.len()];
        let mut totals = vec![0.0f64; layers.len()];
        for _ in 0..n {
            totals.iter_mut().for_each(|t| *t = 0.0);
            let k = counts.sample(&mut rng).unwrap();
            for _ in 0..k {
                let gross = sevs.sample(&mut rng);
                for (t, l) in totals.iter_mut().zip(layers) {
                    *t += l.loss(gross).unwrap();
                }
            }
            for (o, t) in out.iter_mut().zip(&totals) {
                o.push(*t);
            }
        }
        out
    }

    fn default_specs() -> Vec<LayerSpec> {
        vec![
            spec(ContractType::ExcessOfLoss, 2e4, 5e4),
            spec(ContractType::QuotaShare, 0.0, 0.0),
            spec(ContractType::FranchiseDeductible, 3e4, 1e5),
            spec(ContractType::SurplusShare, 1e5, 3e5),
        ]
    }

    #[test]
    fn default_terms_identical_to_legacy_simulation() {
        let specs = default_specs();
        let terms: Vec<LayerTerms> = specs
            .iter()
            .cloned()
            .map(LayerTerms::occurrence_only)
            .collect();
        let legacy = legacy_ceded(&specs, 2_000, 42);
        let streamed = simulate_ceded_losses(FREQ, SEV, &terms, 2_000, Some(42)).unwrap();
        assert_eq!(streamed, legacy);
        let gu = simulate_ground_up(FREQ, SEV, 2_000, Some(42), None).unwrap();
        let split: Vec<Vec<f64>> = apply_layers(&gu, &terms)
            .unwrap()
            .into_iter()
            .map(|ly| {
                assert!(ly.reinstatement_premium_factor.iter().all(|&f| f == 0.0));
                ly.ceded
            })
            .collect();
        assert_eq!(split, legacy);
    }

    #[test]
    fn streamed_equals_split_for_non_default_terms() {
        let terms = vec![
            LayerTerms::new(
                spec(ContractType::ExcessOfLoss, 2e4, 5e4),
                1e4,
                0.0,
                2,
                &[(1, 1.0), (2, 0.5)],
            ),
            LayerTerms::new(
                spec(ContractType::AggregateStopLoss, 0.0, 0.0),
                1e5,
                2e5,
                0,
                &[],
            ),
        ];
        let streamed = simulate_ceded_losses(FREQ, SEV, &terms, 1_000, Some(9)).unwrap();
        let gu = simulate_ground_up(FREQ, SEV, 1_000, Some(9), None).unwrap();
        let split = apply_layers(&gu, &terms).unwrap();
        for (s, ly) in streamed.iter().zip(&split) {
            assert_eq!(s, &ly.ceded);
        }
        // Stop loss: C = min(max(S - 1e5, 0), 2e5) for the year's ground-up sum S.
        for (i, s) in gu.annual_totals().iter().enumerate() {
            assert_eq!(split[1].ceded[i], (s - 1e5).clamp(0.0, 2e5));
        }
        // XoL capacity 5e4 * 3; some year must use reinstatements.
        assert!(split[0].ceded.iter().all(|&c| c <= 1.5e5));
        assert!(split[0]
            .reinstatement_premium_factor
            .iter()
            .any(|&f| f > 0.0));
    }

    #[test]
    fn chunks_concatenate_to_the_chunked_run() {
        let (seed, c, m) = (20240101u64, 250usize, 4usize);
        let chunks: Vec<GroundUp> = (0..m)
            .map(|k| simulate_ground_up_chunk(FREQ, SEV, seed, k, c).unwrap())
            .collect();
        assert!(chunks.iter().all(|g| g.n_years() == c));
        let joined = GroundUp::concat(&chunks);
        let one_shot = simulate_ground_up(FREQ, SEV, m * c, Some(seed), Some(c)).unwrap();
        assert_eq!(joined, one_shot);
        // A partial last chunk is a prefix of the full chunk: shorter runs are prefixes.
        let short = simulate_ground_up(FREQ, SEV, 610, Some(seed), Some(c)).unwrap();
        assert_eq!(short.n_years(), 610);
        assert_eq!(short.year_offsets[..], one_shot.year_offsets[..=610]);
        assert_eq!(short.losses[..], one_shot.losses[..short.losses.len()]);
        // Chunks draw from distinct streams; a different seed differs.
        assert_ne!(chunks[0].losses, chunks[1].losses);
        let other = simulate_ground_up(FREQ, SEV, m * c, Some(seed + 1), Some(c)).unwrap();
        assert_ne!(other, one_shot);
        // The unchunked stream is a different (the legacy) one.
        let single = simulate_ground_up(FREQ, SEV, m * c, Some(seed), None).unwrap();
        assert_ne!(single, one_shot);
        assert_eq!(
            simulate_ground_up_chunk(FREQ, SEV, seed, 0, 0),
            Err(SimError::InvalidParameter(
                "chunk_size must be at least 1".into()
            ))
        );
        assert!(simulate_ground_up(FREQ, SEV, 5, Some(1), Some(0)).is_err());
        // OS-seeded chunked runs still have the right shape.
        assert_eq!(
            simulate_ground_up(FREQ, SEV, 7, None, Some(3))
                .unwrap()
                .n_years(),
            7
        );
    }

    #[test]
    fn chunk_seed_mixes_the_seed_before_the_index() {
        // First SplitMix64 output for state 0 (reference value of the published algorithm).
        assert_eq!(splitmix64(0), 0xE220_A839_7B1D_CDAF);
        assert_eq!(chunk_seed(5, 3), splitmix64(splitmix64(5) ^ 3));
        assert_ne!(chunk_seed(5, 0), chunk_seed(5, 1));
        // Nearby seeds share no chunk stream (seed ^ k alone made seeds 42 and 43 run the
        // same chunks 0..10 in another order).
        let streams = |seed: u64| -> std::collections::HashSet<u64> {
            (0..64).map(|k| chunk_seed(seed, k)).collect()
        };
        for seed in [0u64, 1, 42, 20240101] {
            for other in [seed + 1, seed + 2, seed + 8, seed ^ 63] {
                assert!(streams(seed).is_disjoint(&streams(other)), "{seed} vs {other}");
            }
        }
    }

    #[test]
    fn ground_up_csr_helpers() {
        let gu = GroundUp::new(vec![0, 2, 2, 3], vec![10.0, 20.0, 5.0]).unwrap();
        assert_eq!(gu.n_years(), 3);
        assert_eq!(gu.year(0), &[10.0, 20.0]);
        assert!(gu.year(1).is_empty());
        assert_eq!(gu.annual_totals(), vec![30.0, 0.0, 5.0]);
        let both = GroundUp::concat([&gu, &GroundUp::empty(), &gu]);
        assert_eq!(both.year_offsets, vec![0, 2, 2, 3, 5, 5, 6]);
        assert_eq!(both.n_years(), 6);
        assert_eq!(GroundUp::empty().n_years(), 0);
        for (offsets, losses) in [
            (vec![], vec![]),
            (vec![1, 1], vec![1.0]),
            (vec![0, 2, 1], vec![1.0]),
            (vec![0, 1], vec![1.0, 2.0]),
        ] {
            assert!(GroundUp::new(offsets, losses).is_err());
        }
        // apply_layers on hand-built years: 100 xs 50 with AAD 30.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            30.0,
            0.0,
            0,
            &[],
        );
        let out = apply_layers(&gu, &[t]).unwrap();
        // year 0: r = 0 + 0 -> 0; year 1: empty -> 0; year 2: 0 -> 0.
        assert_eq!(out[0].ceded, vec![0.0, 0.0, 0.0]);
        let big = GroundUp::new(vec![0, 2], vec![120.0, 90.0]).unwrap();
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            30.0,
            0.0,
            0,
            &[],
        );
        // r = 70 + 40 = 110 -> C = 110 - 30 = 80.
        assert_eq!(apply_layers(&big, &[t]).unwrap()[0].ceded, vec![80.0]);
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
