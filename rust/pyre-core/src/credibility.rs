//! Variance helpers behind `CredibilityWeight` (sample, process and hypothetical-means
//! variance). Float operations follow the pre-rewrite Python order exactly, and the
//! same `CurveError` variants stand in for the exceptions Python's arithmetic raises.

use crate::curve_fitting::{py_sum, sq, CurveError};

type R = Result<f64, CurveError>;

/// `sum(values) / len(values)`; callers guarantee at least one value.
fn mean(values: &[f64]) -> f64 {
    py_sum(values.iter().copied()) / values.len() as f64
}

/// `sum((x - mean) ** 2 for x in values)`.
fn sum_squared_deviations(values: &[f64], mean: f64) -> R {
    let mut squares = Vec::with_capacity(values.len());
    for &x in values {
        squares.push(sq(x - mean)?);
    }
    Ok(py_sum(squares.into_iter()))
}

/// Sample variance (n - 1 divisor); fewer than two points is `0.0`.
pub fn sample_variance(data: &[f64]) -> R {
    if data.len() < 2 {
        return Ok(0.0);
    }
    let m = mean(data);
    Ok(sum_squared_deviations(data, m)? / (data.len() - 1) as f64)
}

/// Weighted mean of the within-group population variances; groups with fewer than two
/// points are skipped.
pub fn process_variance(groups: &[Vec<f64>]) -> R {
    let mut total_variance = 0.0;
    let mut total_weight = 0.0;
    for values in groups {
        if values.len() < 2 {
            continue;
        }
        let group_mean = mean(values);
        let group_variance = sum_squared_deviations(values, group_mean)? / values.len() as f64;
        let weight = values.len() as f64;
        total_variance += group_variance * weight;
        total_weight += weight;
    }
    if total_weight <= 0.0 {
        return Ok(0.0);
    }
    Ok(total_variance / total_weight)
}

/// Between-group variance of the group means, net of the process-variance contribution.
pub fn variance_of_hypothetical_means(groups: &[Vec<f64>]) -> R {
    let all_values: Vec<f64> = groups.iter().flatten().copied().collect();
    if all_values.is_empty() {
        return Ok(0.0);
    }
    let overall_mean = mean(&all_values);
    let mut weighted_sum_squared_diff = 0.0;
    let mut total_weight = 0.0;
    let mut sizes = Vec::new();
    for values in groups.iter().filter(|v| !v.is_empty()) {
        let weight = values.len() as f64;
        weighted_sum_squared_diff += weight * sq(mean(values) - overall_mean)?;
        total_weight += weight;
        sizes.push(weight);
    }
    if total_weight <= 0.0 {
        return Ok(0.0);
    }
    let raw_between_variance = weighted_sum_squared_diff / total_weight;
    let pv = process_variance(groups)?;
    let avg_group_size = py_sum(sizes.iter().copied()) / sizes.len() as f64;
    let adjusted = raw_between_variance - pv / avg_group_size;
    // Python max(0, x) keeps 0 unless x is strictly greater
    Ok(if adjusted > 0.0 { adjusted } else { 0.0 })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(a: f64, b: f64) {
        assert!((a - b).abs() <= 1e-9 * b.abs().max(1e-12), "{a} vs {b}");
    }

    fn groups() -> Vec<Vec<f64>> {
        vec![
            vec![10.0, 12.0, 11.0, 15.0],
            vec![20.0, 25.0, 22.0],
            vec![5.0],
            vec![],
        ]
    }

    #[test]
    fn sample_variance_golden_and_degenerate() {
        let data = [100.0, 150.0, 120.0, 180.0, 90.0, 210.0];
        close(sample_variance(&data).unwrap(), 2216.666666666667);
        assert_eq!(sample_variance(&[1.0]).unwrap(), 0.0);
        assert_eq!(sample_variance(&[]).unwrap(), 0.0);
    }

    #[test]
    fn sample_variance_overflow_is_pow_range() {
        assert_eq!(
            sample_variance(&[0.0, 1e200]).unwrap_err(),
            CurveError::PowRange
        );
    }

    #[test]
    fn process_variance_golden_and_degenerate() {
        close(process_variance(&groups()).unwrap(), 3.8095238095238098);
        assert_eq!(process_variance(&[]).unwrap(), 0.0);
        assert_eq!(process_variance(&[vec![1.0], vec![]]).unwrap(), 0.0);
    }

    #[test]
    fn vhm_golden_and_degenerate() {
        close(
            variance_of_hypothetical_means(&groups()).unwrap(),
            35.73809523809523,
        );
        assert_eq!(variance_of_hypothetical_means(&[]).unwrap(), 0.0);
        assert_eq!(variance_of_hypothetical_means(&[vec![]]).unwrap(), 0.0);
        // identical groups: raw between variance is 0, so the adjusted value clamps to 0
        let same = vec![vec![1.0, 3.0], vec![1.0, 3.0]];
        assert_eq!(variance_of_hypothetical_means(&same).unwrap(), 0.0);
    }
}
