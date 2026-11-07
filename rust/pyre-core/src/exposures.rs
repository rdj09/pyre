//! Exposure metadata and values.

use chrono::NaiveDate;

use crate::treaty::ExposureBasis;

/// Validation failures; messages match the pre-rewrite Python exactly.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExposureError {
    StartAfterEnd,
    NegativeAttachment,
    NegativeLimit,
}

impl ExposureError {
    pub fn message(&self) -> &'static str {
        match self {
            ExposureError::StartAfterEnd => "Exposure period start date cannot be after end date",
            ExposureError::NegativeAttachment => "attachment_point cannot be negative",
            ExposureError::NegativeLimit => "limit cannot be negative",
        }
    }
}

/// Identification, period and classification of one exposure.
#[derive(Debug, Clone, PartialEq)]
pub struct ExposureMeta {
    pub exposure_id: String,
    pub exposure_name: String,
    pub exposure_period_start: NaiveDate,
    pub exposure_period_end: NaiveDate,
    pub currency: String,
    pub aggregate: bool,
    pub line_of_business: Option<String>,
    pub stacking_id: Option<String>,
    pub exposure_type: Option<ExposureBasis>,
    pub location: Option<String>,
    pub peril: Option<String>,
    pub occupancy: Option<String>,
}

/// `start <= end` is required.
pub fn check_period(start: NaiveDate, end: NaiveDate) -> Result<(), ExposureError> {
    if start > end {
        Err(ExposureError::StartAfterEnd)
    } else {
        Ok(())
    }
}

impl ExposureMeta {
    pub fn term_length_days(&self) -> i64 {
        (self.exposure_period_end - self.exposure_period_start).num_days()
    }
}

/// `attachment` and `limit` must be non-negative (checked in that order).
pub fn check_values(attachment: f64, limit: f64) -> Result<(), ExposureError> {
    if attachment < 0.0 {
        return Err(ExposureError::NegativeAttachment);
    }
    if limit < 0.0 {
        return Err(ExposureError::NegativeLimit);
    }
    Ok(())
}

/// Plain-data view of one exposure for kernels that run without the GIL.
#[derive(Debug, Clone, PartialEq)]
pub struct ExposureData {
    pub exposure_id: String,
    pub currency: String,
    pub modelling_year: i32,
    pub period_start: NaiveDate,
    pub period_end: NaiveDate,
    pub aggregate: bool,
    pub exposure_type: Option<ExposureBasis>,
    pub exposure_value: f64,
    pub attachment_point: f64,
    pub limit: f64,
}

/// Earned fraction of an exposure at `analysis`; matches the pre-rewrite Python
/// float-for-float. A zero-day term earns nothing; `aggregate` uses the parallelogram
/// method (see `parallelogram_earned_pct`), otherwise earning is linear and clamped.
pub fn earned_pct(start: NaiveDate, end: NaiveDate, analysis: NaiveDate, aggregate: bool) -> f64 {
    let term = (end - start).num_days();
    if term == 0 {
        return 0.0;
    }
    if aggregate {
        return parallelogram_earned_pct(start, end, analysis);
    }
    let raw = (analysis - start).num_days() as f64 / term as f64;
    raw.clamp(0.0, 1.0)
}

/// Uniform writing over `[start, end]` with terms of `end - start` days: the CDF of the
/// sum of two independent uniforms, exactly 0.5 at `analysis == end`.
fn parallelogram_earned_pct(start: NaiveDate, end: NaiveDate, analysis: NaiveDate) -> f64 {
    let term = (end - start).num_days();
    if analysis <= start {
        return 0.0;
    }
    let full = end
        .checked_add_signed(chrono::Duration::days(term))
        .unwrap_or(NaiveDate::MAX);
    if analysis >= full {
        return 1.0;
    }
    let t = (analysis - start).num_days();
    let term_f = term as f64;
    if t <= term {
        return (t * t) as f64 / (2.0 * term_f * term_f);
    }
    let rem = 2 * term - t;
    1.0 - (rem * rem) as f64 / (2.0 * term_f * term_f)
}

/// Written exposure value: for EARNED-basis exposures the stored value is divided by the
/// earned fraction (returned as is when that fraction is not positive); otherwise the
/// stored value is already written.
pub fn written_value(
    exposure_type: Option<ExposureBasis>,
    exposure_value: f64,
    earned_pct: f64,
) -> f64 {
    if exposure_type == Some(ExposureBasis::Earned) && earned_pct > 0.0 {
        exposure_value / earned_pct
    } else {
        exposure_value
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn d(y: i32, m: u32, day: u32) -> NaiveDate {
        NaiveDate::from_ymd_opt(y, m, day).unwrap()
    }

    #[test]
    fn period_order() {
        assert!(check_period(d(2020, 1, 1), d(2020, 1, 1)).is_ok());
        assert_eq!(
            check_period(d(2020, 1, 2), d(2020, 1, 1)),
            Err(ExposureError::StartAfterEnd)
        );
    }

    #[test]
    fn values_order() {
        assert!(check_values(0.0, 0.0).is_ok());
        assert_eq!(
            check_values(-1.0, -1.0),
            Err(ExposureError::NegativeAttachment)
        );
        assert_eq!(check_values(1.0, -1.0), Err(ExposureError::NegativeLimit));
    }

    #[test]
    fn term_length() {
        let m = ExposureMeta {
            exposure_id: "a".into(),
            exposure_name: "b".into(),
            exposure_period_start: d(2020, 1, 1),
            exposure_period_end: d(2020, 12, 31),
            currency: "USD".into(),
            aggregate: false,
            line_of_business: None,
            stacking_id: None,
            exposure_type: Some(ExposureBasis::Earned),
            location: None,
            peril: None,
            occupancy: None,
        };
        assert_eq!(m.term_length_days(), 365);
    }

    #[test]
    fn parallelogram_half_at_end_and_bounds() {
        let (s, e) = (d(2020, 1, 1), d(2020, 12, 31));
        assert_eq!(earned_pct(s, e, e, true), 0.5);
        assert_eq!(earned_pct(s, e, s, true), 0.0);
        assert_eq!(earned_pct(s, e, d(2022, 1, 1), true), 1.0);
        assert_eq!(earned_pct(s, e, d(2020, 7, 1), false), 182.0 / 365.0);
        assert_eq!(earned_pct(s, s, d(2020, 7, 1), true), 0.0);
        assert_eq!(written_value(Some(ExposureBasis::Earned), 5.0, 0.5), 10.0);
        assert_eq!(written_value(Some(ExposureBasis::Earned), 5.0, 0.0), 5.0);
        assert_eq!(written_value(None, 5.0, 0.5), 5.0);
    }
}
