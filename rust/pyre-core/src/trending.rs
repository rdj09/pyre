//! Trend-factor lookup. Each factor is a cumulative index relative to the base year.

use indexmap::IndexMap;

/// Failure to look up a trend factor.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrendError {
    /// The origin year is neither the base year nor present in the factors.
    MissingYear(i64),
}

/// 1.0 at the base year, otherwise a direct lookup of `origin_year`.
pub fn trend_factor(
    factors: &IndexMap<i64, f64>,
    base_year: Option<i64>,
    origin_year: i64,
) -> Result<f64, TrendError> {
    if base_year == Some(origin_year) {
        return Ok(1.0);
    }
    factors
        .get(&origin_year)
        .copied()
        .ok_or(TrendError::MissingYear(origin_year))
}

/// Divide each value by `factor`; `None` when the factor is zero (Python `ZeroDivisionError`).
pub fn detrend(values: &[f64], factor: f64) -> Option<Vec<f64>> {
    if factor == 0.0 {
        return None;
    }
    Some(values.iter().map(|v| v / factor).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookup() {
        let f: IndexMap<i64, f64> = [(2021, 0.8)].into_iter().collect();
        assert_eq!(trend_factor(&f, Some(2022), 2022), Ok(1.0));
        assert_eq!(trend_factor(&f, Some(2022), 2021), Ok(0.8));
        assert_eq!(
            trend_factor(&f, Some(2022), 1999),
            Err(TrendError::MissingYear(1999))
        );
        assert_eq!(detrend(&[1.0], 0.0), None);
        assert_eq!(detrend(&[2.0], 0.5), Some(vec![4.0]));
    }
}
