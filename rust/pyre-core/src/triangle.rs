//! Development triangle: claim values by origin year and development period.
//!
//! Line-for-line port of the pre-rewrite Python `Triangle`. Cells live in insertion-ordered
//! maps so iteration order matches the Python dicts, and an absent cell is distinct from a
//! cell holding `None`.

use indexmap::IndexMap;

use crate::claims::ClaimData;
use crate::curve_fitting::{self, exp, fdiv, pow, py_sum, CurveError, ErrorAssessment};

pub type Cells = IndexMap<i64, IndexMap<i64, Option<f64>>>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CurveType {
    Exponential,
    Power,
    Weibull,
    InversePower,
    Other,
}

impl CurveType {
    pub fn from_name(name: &str) -> Option<Self> {
        Some(match name {
            "EXPONENTIAL" => Self::Exponential,
            "POWER" => Self::Power,
            "WEIBULL" => Self::Weibull,
            "INVERSE_POWER" => Self::InversePower,
            "OTHER" => Self::Other,
            _ => return None,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ValueType {
    Incurred,
    Paid,
}

/// Outcome of [`Triangle::fit_curve`].
#[derive(Debug, Clone, PartialEq)]
pub struct Fit {
    pub params: Vec<(&'static str, f64)>,
    pub r_squared: f64,
    pub errors: ErrorAssessment,
}

/// Failure modes: a kernel error, or an unfittable `Other` curve type.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TriangleError {
    Curve(CurveError),
    UnknownCurveType,
}

impl From<CurveError> for TriangleError {
    fn from(e: CurveError) -> Self {
        TriangleError::Curve(e)
    }
}

type TResult<T> = Result<T, TriangleError>;

pub const DEFAULT_C_VALUES: [f64; 6] = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0];

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Triangle {
    pub cells: Cells,
    pub origin_years: Vec<i64>,
    pub dev_periods: Vec<i64>,
}

impl Triangle {
    /// Mirrors `Triangle.__init__`: absent axes are inferred, supplied axes are sorted.
    pub fn new(
        cells: Cells,
        origin_years: Option<Vec<i64>>,
        dev_periods: Option<Vec<i64>>,
    ) -> Self {
        let origin_years = match origin_years {
            None => {
                let mut v: Vec<i64> = cells.keys().copied().collect();
                v.sort_unstable();
                v
            }
            Some(mut v) => {
                v.sort_unstable();
                v
            }
        };
        let dev_periods = match dev_periods {
            None => {
                let mut v: Vec<i64> = cells.values().flat_map(|r| r.keys().copied()).collect();
                v.sort_unstable();
                v.dedup();
                v
            }
            Some(mut v) => {
                v.sort_unstable();
                v
            }
        };
        Triangle {
            cells,
            origin_years,
            dev_periods,
        }
    }

    pub fn get_value(&self, origin: i64, dev: i64) -> Option<f64> {
        self.cells
            .get(&origin)
            .and_then(|r| r.get(&dev))
            .copied()
            .flatten()
    }

    /// `triangle[origin, dev] = value`, extending the axes as the Python did.
    pub fn set_value(&mut self, origin: i64, dev: i64, value: Option<f64>) {
        if !self.cells.contains_key(&origin) {
            self.cells.insert(origin, IndexMap::new());
            if !self.origin_years.contains(&origin) {
                self.origin_years.push(origin);
                self.origin_years.sort_unstable();
            }
        }
        self.cells
            .get_mut(&origin)
            .expect("inserted")
            .insert(dev, value);
        if !self.dev_periods.contains(&dev) {
            self.dev_periods.push(dev);
            self.dev_periods.sort_unstable();
        }
    }

    pub fn is_empty(&self) -> bool {
        self.cells.is_empty()
    }

    pub fn display(&self) -> String {
        if self.cells.is_empty() {
            return "Empty Triangle".to_string();
        }
        let header = format!(
            "Origin Year | {}",
            self.dev_periods
                .iter()
                .map(|d| format!("Dev {d}"))
                .collect::<Vec<_>>()
                .join(" | ")
        );
        let rows: Vec<String> = self
            .origin_years
            .iter()
            .map(|oy| {
                let vals: Vec<String> = self
                    .dev_periods
                    .iter()
                    .map(|dp| match self.get_value(*oy, *dp) {
                        Some(v) => fmt_2f(v),
                        None => "N/A".to_string(),
                    })
                    .collect();
                format!("{oy} | {}", vals.join(" | "))
            })
            .collect();
        format!("{header}\n{}", rows.join("\n"))
    }

    pub fn latest_diagonal(&self) -> IndexMap<i64, f64> {
        let mut result = IndexMap::new();
        for &oy in &self.origin_years {
            let max_dev = self
                .dev_periods
                .iter()
                .filter(|dp| self.get_value(oy, **dp).is_some())
                .max();
            if let Some(&md) = max_dev {
                if let Some(v) = self.get_value(oy, md) {
                    result.insert(oy, v);
                }
            }
        }
        result
    }

    pub fn to_incremental(&self) -> Triangle {
        let mut out = Cells::new();
        for &oy in &self.origin_years {
            let mut row = IndexMap::new();
            let mut prev: Option<f64> = None;
            for &dp in &self.dev_periods {
                let cur = self.get_value(oy, dp);
                let v = match (cur, prev) {
                    (None, _) => None,
                    (Some(c), None) => Some(c),
                    (Some(c), Some(p)) => Some(c - p),
                };
                row.insert(dp, v);
                if cur.is_some() {
                    prev = cur;
                }
            }
            out.insert(oy, row);
        }
        Triangle::new(
            out,
            Some(self.origin_years.clone()),
            Some(self.dev_periods.clone()),
        )
    }

    pub fn to_cumulative(&self) -> Triangle {
        let mut out = Cells::new();
        for &oy in &self.origin_years {
            let mut row = IndexMap::new();
            let mut cum = 0.0_f64;
            for &dp in &self.dev_periods {
                match self.get_value(oy, dp) {
                    None => {
                        row.insert(dp, None);
                    }
                    Some(inc) => {
                        cum += inc;
                        row.insert(dp, Some(cum));
                    }
                }
            }
            out.insert(oy, row);
        }
        Triangle::new(
            out,
            Some(self.origin_years.clone()),
            Some(self.dev_periods.clone()),
        )
    }

    /// Aggregate the CAPPED histories of `claims` by modelling year and development month.
    pub fn from_claims(claims: &[ClaimData], value_type: ValueType) -> Triangle {
        let mut origin_years: Vec<i64> = claims.iter().map(|c| c.modelling_year as i64).collect();
        origin_years.sort_unstable();
        origin_years.dedup();

        let mut cells: Cells = origin_years.iter().map(|y| (*y, IndexMap::new())).collect();
        let mut seen: Vec<i64> = Vec::new();
        for c in claims {
            let values = match value_type {
                ValueType::Incurred => &c.capped.incurred,
                ValueType::Paid => &c.capped.paid,
            };
            let row = cells
                .get_mut(&(c.modelling_year as i64))
                .expect("year listed");
            for (dp, v) in c.capped.months.iter().zip(values) {
                seen.push(*dp);
                let cell = row.entry(*dp).or_insert(Some(0.0));
                *cell = Some(cell.unwrap_or(0.0) + v);
            }
        }
        seen.sort_unstable();
        seen.dedup();
        Triangle::new(cells, Some(origin_years), Some(seen))
    }

    pub fn age_to_age_factors(&self) -> IndexMap<i64, IndexMap<i64, f64>> {
        let mut factors: IndexMap<i64, IndexMap<i64, f64>> = IndexMap::new();
        for &oy in &self.origin_years {
            let mut row = IndexMap::new();
            for i in 0..self.dev_periods.len().saturating_sub(1) {
                let cur_dev = self.dev_periods[i];
                let next_dev = self.dev_periods[i + 1];
                if let (Some(c), Some(n)) =
                    (self.get_value(oy, cur_dev), self.get_value(oy, next_dev))
                {
                    if c != 0.0 {
                        row.insert(cur_dev, n / c);
                    }
                }
            }
            factors.insert(oy, row);
        }
        factors
    }

    /// `method` is `"simple"` or `"volume"`; anything else yields an empty map.
    pub fn average_age_to_age_factors(&self, method: &str) -> IndexMap<i64, f64> {
        let factors = self.age_to_age_factors();
        let mut avg = IndexMap::new();
        for idx in 0..self.dev_periods.len().saturating_sub(1) {
            let dev = self.dev_periods[idx];
            if method == "simple" {
                let vals: Vec<f64> = self
                    .origin_years
                    .iter()
                    .filter_map(|oy| factors.get(oy).and_then(|r| r.get(&dev)).copied())
                    .collect();
                if !vals.is_empty() {
                    let n = vals.len() as f64;
                    avg.insert(dev, py_sum(vals.into_iter()) / n);
                }
            } else if method == "volume" {
                let mut num = 0.0;
                let mut den = 0.0;
                for &oy in &self.origin_years {
                    if let (Some(c), Some(n)) = (
                        self.get_value(oy, dev),
                        self.get_value(oy, self.dev_periods[idx + 1]),
                    ) {
                        if c != 0.0 {
                            num += n;
                            den += c;
                        }
                    }
                }
                if den != 0.0 {
                    avg.insert(dev, num / den);
                }
            }
        }
        avg
    }

    pub fn fit_curve(&self, curve: CurveType, c_values: Option<&[f64]>) -> TResult<Fit> {
        let c_values = c_values.unwrap_or(&DEFAULT_C_VALUES);
        let avg = self.average_age_to_age_factors("simple");
        let mut dps: Vec<i64> = avg.keys().copied().collect();
        dps.sort_unstable();
        let factors: Vec<f64> = dps.iter().map(|d| avg[d]).collect();
        let times: Vec<f64> = dps.iter().map(|d| *d as f64).collect();

        let (params, num_params): (Vec<(&'static str, f64)>, i64) = match curve {
            CurveType::Exponential => {
                let (a, b) = curve_fitting::exponential_fit(&factors, &times)?;
                (vec![("a", a), ("b", b)], 2)
            }
            CurveType::Power => {
                let (a, b) = curve_fitting::power_fit(&factors, &times)?;
                (vec![("a", a), ("b", b)], 2)
            }
            CurveType::Weibull => {
                let (a, b) = curve_fitting::weibull_fit(&factors, &times)?;
                (vec![("a", a), ("b", b)], 2)
            }
            CurveType::InversePower => {
                let (a, b, c) = curve_fitting::inverse_power_fit(&factors, &times, c_values)?;
                (vec![("a", a), ("b", b), ("c", c)], 3)
            }
            CurveType::Other => return Err(TriangleError::UnknownCurveType),
        };
        let expected = times
            .iter()
            .map(|t| fitted_factor(curve, &params, *t))
            .collect::<Result<Vec<f64>, _>>()?;
        let r2 = curve_fitting::r_squared(&factors, &expected)?;
        let errors = curve_fitting::assess_error_assumptions(&factors, &expected, num_params)?;
        Ok(Fit {
            params,
            r_squared: r2,
            errors,
        })
    }

    pub fn selected_development_pattern(
        &self,
        curve: CurveType,
        tail_factor: f64,
        c_values: Option<&[f64]>,
    ) -> TResult<IndexMap<i64, f64>> {
        let fit = self.fit_curve(curve, c_values)?;
        let mut fitted: IndexMap<i64, f64> = IndexMap::new();
        let n = self.dev_periods.len();
        for &dp in &self.dev_periods[..n.saturating_sub(1)] {
            fitted.insert(dp, fitted_factor(curve, &fit.params, dp as f64)?);
        }
        let mut pattern = IndexMap::new();
        if self.dev_periods.is_empty() {
            return Ok(pattern);
        }
        let mut rev = self.dev_periods.iter().rev();
        let mut cumulative = tail_factor;
        pattern.insert(*rev.next().expect("non-empty"), cumulative);
        for &dp in rev {
            cumulative *= fitted[&dp];
            pattern.insert(dp, cumulative);
        }
        Ok(pattern)
    }

    pub fn selected_development_pattern_by_origin_year(
        &self,
        curve: CurveType,
        tail_factor: f64,
        c_values: Option<&[f64]>,
    ) -> TResult<IndexMap<i64, f64>> {
        let pattern = self.selected_development_pattern(curve, tail_factor, c_values)?;
        let mut result = IndexMap::new();
        for &oy in &self.origin_years {
            let latest = self.cells.get(&oy).and_then(|r| r.keys().max().copied());
            if let Some(lp) = latest {
                result.insert(oy, pattern.get(&lp).copied().unwrap_or(tail_factor));
            }
        }
        Ok(result)
    }
}

/// The fitted age-to-age factor at development period `t` (shared by `fit_curve`'s expected
/// values and the pattern builder, as in Python).
fn fitted_factor(curve: CurveType, params: &[(&'static str, f64)], t: f64) -> TResult<f64> {
    let p = |name: &str| {
        params
            .iter()
            .find(|(n, _)| *n == name)
            .map(|(_, v)| *v)
            .unwrap_or(0.0)
    };
    Ok(match curve {
        CurveType::Exponential => 1.0 + exp(p("a") + p("b") * t)?,
        CurveType::Power => p("a") * pow(p("b"), t)?,
        CurveType::Weibull => fdiv(1.0, 1.0 - exp(-p("a") * pow(t, p("b"))?)?)?,
        CurveType::InversePower => 1.0 + p("a") * pow(t + p("c"), p("b"))?,
        CurveType::Other => return Err(TriangleError::UnknownCurveType),
    })
}

/// Python `f"{x:.2f}"`.
pub fn fmt_2f(x: f64) -> String {
    if x.is_nan() {
        "nan".to_string()
    } else if x.is_infinite() {
        if x > 0.0 { "inf" } else { "-inf" }.to_string()
    } else {
        format!("{x:.2}")
    }
}

///
/// Extracts an IBNER-sensitive development pattern from a claims `Triangle`.
///
/// The N-triangle / D-triangle terminology and the underlying idea of
/// separating genuine IBNR emergence from IBNER (incurred-but-not-enough-
/// reported) development on already-known claims follow:
///
/// ```text
///     Schnieper, R. (1991), "Separating True IBNR and IBNER Claims,"
///     ASTIN Bulletin, 21(1), pp. 111-127.
///     https://www.casact.org/sites/default/files/database/astin_vol21no1_111.pdf
/// ```
///
/// **This class approximates, rather than reimplements, Schnieper's
/// estimator.** In his paper, N_ij is the amount of genuinely new (IBNR)
/// claims first recorded in development year j, and D_ij is the net
/// decrease in already-known claims amount between development year j-1
/// and j (the IBNER component) -- both derived from claim-level detail
/// (which individual claims were already known versus newly reported
/// each period). That decomposition is not recoverable from an
/// already-aggregated cumulative triangle alone, which is the only input
/// this class ever receives.
///
/// This was checked directly against Schnieper's own worked example
/// (Section 2.1, p.113-114: 3 accident years, E_1=20, E_2=25, E_3=32
/// claims; X-triangle rows [3, 5, 6.5], [2.5, 5], [5.5]; his N-triangle
/// rows [3, 3, 1], [2.5, 3.5], [5.5]; his D-triangle rows [-, 1, -0.5],
/// [-, 1], [-]). Feeding his X-triangle into this class reproduces his
/// X-triangle as `_N_triangle` (because this class's `_N_triangle` is
/// just the raw cumulative input), not his N-triangle, and produces
/// age-to-age *ratios* as `_D_triangle`, not his absolute IBNER
/// decreases -- so no golden-value test against that example is included
/// here; it would not (and should not be made to) pass against this
/// simplified implementation.
///
/// In other words: `_N_triangle` here is the cumulative triangle itself,
/// and `_D_triangle` is the ordinary age-to-age development factor
/// between consecutive cumulative values. `get_IBNER_pattern` applies the
/// average of those ratios across every development period beyond each
/// origin year's latest observation -- a simplified, chain-ladder-style
/// proxy for Schnieper's claim-level IBNER adjustment, useful as a quick
/// IBNER-aware development pattern but not a statistically equivalent
/// estimator to the one in the cited paper.
#[derive(Debug, Clone, PartialEq)]
pub struct IbnerPatternExtractor {
    pub cells: Cells,
    pub origin_years: Vec<i64>,
    pub dev_periods: Vec<i64>,
    pub n_triangle: Cells,
    pub d_triangle: Cells,
}

impl IbnerPatternExtractor {
    /// Snapshot `triangle` and compute N and D eagerly, as the Python `__init__` did.
    pub fn new(triangle: &Triangle) -> Result<Self, CurveError> {
        let empty_rows = || -> Cells {
            triangle
                .origin_years
                .iter()
                .map(|oy| (*oy, IndexMap::new()))
                .collect()
        };
        let mut ex = IbnerPatternExtractor {
            cells: triangle.cells.clone(),
            origin_years: triangle.origin_years.clone(),
            dev_periods: triangle.dev_periods.clone(),
            n_triangle: empty_rows(),
            d_triangle: empty_rows(),
        };
        ex.compute_n_and_d()?;
        Ok(ex)
    }

    /// Compute the N (cumulative) and D (age-to-age development factor) triangles.
    pub fn compute_n_and_d(&mut self) -> Result<(), CurveError> {
        for &oy in &self.origin_years {
            let cumulative: Vec<Option<f64>> = self
                .dev_periods
                .iter()
                .map(|d| {
                    self.cells
                        .get(&oy)
                        .and_then(|r| r.get(d))
                        .copied()
                        .flatten()
                })
                .collect();
            for (idx, &d) in self.dev_periods.iter().enumerate() {
                let n_row = self.n_triangle.entry(oy).or_default();
                let Some(current) = cumulative[idx] else {
                    n_row.insert(d, None);
                    self.d_triangle.entry(oy).or_default().insert(d, None);
                    continue;
                };
                n_row.insert(d, Some(current));
                let value = if idx == 0 {
                    // Raw value here; the normalized D triangle sets the first period to 1.0.
                    Some(current)
                } else {
                    match cumulative[idx - 1] {
                        Some(prev) => Some(fdiv(current, prev)?),
                        None => None,
                    }
                };
                self.d_triangle.entry(oy).or_default().insert(d, value);
            }
        }
        Ok(())
    }

    /// The N triangle (cumulative values).
    pub fn n_triangle(&self) -> Triangle {
        Triangle::new(self.n_triangle.clone(), None, None)
    }

    /// The D triangle cells (age-to-age factors, first period normalized to 1.0).
    pub fn d_triangle_cells(&self) -> Cells {
        let mut normalized = Cells::new();
        for &oy in &self.origin_years {
            let row = normalized.entry(oy).or_default();
            for (idx, d) in self.dev_periods.iter().enumerate() {
                let value = self
                    .d_triangle
                    .get(&oy)
                    .and_then(|r| r.get(d))
                    .copied()
                    .flatten();
                if let Some(v) = value {
                    row.insert(*d, Some(if idx == 0 { 1.0 } else { v }));
                }
            }
        }
        normalized
    }

    pub fn d_triangle_normalized(&self) -> Triangle {
        Triangle::new(self.d_triangle_cells(), None, None)
    }

    /// Per origin year, the product of the average age-to-age factors for every development
    /// period after that year's latest available data.
    pub fn ibner_pattern(&self) -> IndexMap<i64, f64> {
        let d_cells = self.d_triangle_cells();
        let mut avg_ratio: IndexMap<i64, f64> = IndexMap::new();
        for &d in &self.dev_periods {
            let vals: Vec<f64> = self
                .origin_years
                .iter()
                .filter_map(|oy| d_cells.get(oy).and_then(|r| r.get(&d)).copied().flatten())
                .collect();
            if !vals.is_empty() {
                avg_ratio.insert(d, py_sum(vals.iter().copied()) / vals.len() as f64);
            }
        }

        let mut pattern = IndexMap::new();
        for &oy in &self.origin_years {
            let latest = self
                .dev_periods
                .iter()
                .filter(|d| self.cells.get(&oy).is_some_and(|r| r.contains_key(*d)))
                .max()
                .copied();
            let mut factor = 1.0_f64;
            if let Some(latest) = latest {
                for &d in &self.dev_periods {
                    if d > latest {
                        factor *= avg_ratio.get(&d).copied().unwrap_or(1.0);
                    }
                }
            }
            pattern.insert(oy, factor);
        }
        pattern
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tri() -> Triangle {
        let mut t = Triangle::default();
        for (oy, dp, v) in [(2020, 1, 10.0), (2020, 2, 15.0), (2021, 1, 20.0)] {
            t.set_value(oy, dp, Some(v));
        }
        t
    }

    #[test]
    fn absent_differs_from_none() {
        let mut t = tri();
        t.set_value(2021, 2, None);
        assert_eq!(t.cells[&2021].len(), 2);
        assert_eq!(t.cells[&2020].len(), 2);
        assert_eq!(t.get_value(2021, 2), None);
    }

    #[test]
    fn incremental_round_trip() {
        let t = tri();
        assert_eq!(
            t.to_incremental().to_cumulative().get_value(2020, 2),
            Some(15.0)
        );
    }

    #[test]
    fn display_rounds() {
        assert_eq!(fmt_2f(1.005), "1.00");
        assert_eq!(fmt_2f(2.5), "2.50");
    }

    fn ibner_tri() -> Triangle {
        let mut cells = Cells::new();
        for (oy, row) in [
            (2020, vec![(12, 100.0), (24, 150.0), (36, 175.0)]),
            (2021, vec![(12, 120.0), (24, 180.0)]),
            (2022, vec![(12, 110.0)]),
        ] {
            cells.insert(oy, row.into_iter().map(|(d, v)| (d, Some(v))).collect());
        }
        Triangle::new(cells, None, None)
    }

    #[test]
    fn ibner_n_and_d() {
        let ex = IbnerPatternExtractor::new(&ibner_tri()).unwrap();
        assert_eq!(ex.n_triangle[&2020][&24], Some(150.0));
        assert_eq!(ex.d_triangle[&2020][&12], Some(100.0));
        assert_eq!(ex.d_triangle[&2020][&24], Some(1.5));
        assert_eq!(ex.n_triangle[&2022][&36], None);
        let d = ex.d_triangle_normalized();
        assert_eq!(d.get_value(2020, 12), Some(1.0));
        assert_eq!(d.get_value(2020, 36), Some(175.0 / 150.0));
        assert_eq!(ex.n_triangle().get_value(2020, 36), Some(175.0));
    }

    #[test]
    fn ibner_pattern() {
        let ex = IbnerPatternExtractor::new(&ibner_tri()).unwrap();
        let p = ex.ibner_pattern();
        assert_eq!(
            p.keys().copied().collect::<Vec<_>>(),
            vec![2020, 2021, 2022]
        );
        assert_eq!(p[&2020], 1.0);
        assert!((p[&2021] - 175.0 / 150.0).abs() < 1e-12);
        assert!((p[&2022] - 175.0 / 100.0).abs() < 1e-12);
    }

    #[test]
    fn ibner_zero_prev_errors() {
        let mut cells = Cells::new();
        cells.insert(
            2020,
            [(12, Some(0.0)), (24, Some(5.0))].into_iter().collect(),
        );
        let err = IbnerPatternExtractor::new(&Triangle::new(cells, None, None)).unwrap_err();
        assert_eq!(err, CurveError::FloatZeroDivision);
    }
}
