//! Development triangle: claim values by origin year and development period.
//!
//! Line-for-line port of the pre-rewrite Python `Triangle`. Cells live in insertion-ordered
//! maps so iteration order matches the Python dicts, and an absent cell is distinct from a
//! cell holding `None`.

use indexmap::IndexMap;

use crate::claims::ClaimData;
use crate::curve_fitting::{
    self, exp, fdiv, pow, py_sum, CurveError, ErrorAssessment,
};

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
        self.cells.get(&origin).and_then(|r| r.get(&dev)).copied().flatten()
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
        self.cells.get_mut(&origin).expect("inserted").insert(dev, value);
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
        Triangle::new(out, Some(self.origin_years.clone()), Some(self.dev_periods.clone()))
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
        Triangle::new(out, Some(self.origin_years.clone()), Some(self.dev_periods.clone()))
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
            let row = cells.get_mut(&(c.modelling_year as i64)).expect("year listed");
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
                    if let (Some(c), Some(n)) =
                        (self.get_value(oy, dev), self.get_value(oy, self.dev_periods[idx + 1]))
                    {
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
    let p = |name: &str| params.iter().find(|(n, _)| *n == name).map(|(_, v)| *v).unwrap_or(0.0);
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
        assert_eq!(t.to_incremental().to_cumulative().get_value(2020, 2), Some(15.0));
    }

    #[test]
    fn display_rounds() {
        assert_eq!(fmt_2f(1.005), "1.00");
        assert_eq!(fmt_2f(2.5), "2.50");
    }
}
