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
}
