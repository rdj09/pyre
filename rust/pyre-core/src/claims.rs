//! Claim development history and claim metadata.

use chrono::{Datelike, NaiveDate};

use crate::treaty::ClaimYearType;

/// Failure modes that mirror Python's behaviour on the pre-rewrite dataclass.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DevError {
    /// Python indexed an empty list (`IndexError: list index out of range`).
    EmptyIndex,
    /// `cumulative_reserved_amount` called with lists of unequal length.
    LengthMismatch,
}

/// Cumulative development of one claim. List lengths are checked lazily, as in Python.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct DevHistory {
    pub months: Vec<i64>,
    pub paid: Vec<f64>,
    pub incurred: Vec<f64>,
}

impl DevHistory {
    pub fn reserved(&self) -> Result<Vec<f64>, DevError> {
        if self.months.len() != self.paid.len() || self.months.len() != self.incurred.len() {
            return Err(DevError::LengthMismatch);
        }
        Ok(self
            .incurred
            .iter()
            .zip(&self.paid)
            .map(|(i, p)| i - p)
            .collect())
    }

    pub fn latest_paid(&self) -> f64 {
        self.paid.last().copied().unwrap_or(0.0)
    }

    pub fn latest_incurred(&self) -> f64 {
        self.incurred.last().copied().unwrap_or(0.0)
    }

    /// Guarded on `paid` only (as in Python), so an empty `incurred` list errors.
    pub fn latest_reserved(&self) -> Result<f64, DevError> {
        match self.paid.last() {
            None => Ok(0.0),
            Some(p) => Ok(self.incurred.last().ok_or(DevError::EmptyIndex)? - p),
        }
    }

    pub fn latest_month(&self) -> i64 {
        self.months.last().copied().unwrap_or(0)
    }

    pub fn incremental(cumulative: &[f64]) -> Result<Vec<f64>, DevError> {
        let first = *cumulative.first().ok_or(DevError::EmptyIndex)?;
        let mut out = Vec::with_capacity(cumulative.len());
        out.push(first);
        out.extend(cumulative.windows(2).map(|w| w[1] - w[0]));
        Ok(out)
    }

    pub fn mean_payment_duration(&self) -> Result<Option<f64>, DevError> {
        let latest = self.latest_paid();
        if latest > 0.0 {
            let inc = Self::incremental(&self.paid)?;
            let weighted: f64 = self
                .months
                .iter()
                .zip(&inc)
                .map(|(&m, p)| m as f64 * p)
                .sum();
            Ok(Some(weighted / latest))
        } else {
            Ok(None)
        }
    }
}

/// Claim metadata (the non-textual part needed for kernels).
#[derive(Debug, Clone, PartialEq)]
pub struct ClaimMeta {
    pub claim_id: String,
    pub currency: String,
    pub contract_limit: f64,
    pub contract_deductible: f64,
    pub claim_in_xs_of_deductible: bool,
    pub claim_year_basis: ClaimYearType,
    pub loss_date: NaiveDate,
    pub policy_inception_date: NaiveDate,
    pub report_date: NaiveDate,
    pub line_of_business: Option<String>,
    pub status: Option<String>,
}

impl ClaimMeta {
    /// `None` mirrors Python's "required date missing" branch (unreachable with a
    /// closed enum).
    pub fn modelling_year(&self) -> Option<i32> {
        Some(match self.claim_year_basis {
            ClaimYearType::AccidentYear => self.loss_date.year(),
            ClaimYearType::UnderwritingYear => self.policy_inception_date.year(),
            ClaimYearType::ReportedYear => self.report_date.year(),
        })
    }
}

/// Plain-data snapshot of one claim, taken under the GIL so kernels can run without it.
#[derive(Debug, Clone, PartialEq)]
pub struct ClaimData {
    pub claim_id: String,
    pub currency: String,
    pub modelling_year: i32,
    /// After deductible, before the contract limit.
    pub uncapped: DevHistory,
    /// After deductible and contract limit.
    pub capped: DevHistory,
}

/// Python `max(x, 0.0)` (returns `x` unless `0.0 > x`, so NaN passes through).
pub fn py_max0(x: f64) -> f64 {
    if 0.0 > x {
        0.0
    } else {
        x
    }
}

/// Python `min(x, limit)` (returns `limit` only if `limit < x`).
pub fn py_min(x: f64, limit: f64) -> f64 {
    if limit < x {
        limit
    } else {
        x
    }
}

impl DevHistory {
    /// Uncapped history: deductible removed unless the claim is already in excess of it.
    pub fn uncapped(&self, deductible: f64, in_xs: bool) -> DevHistory {
        if in_xs {
            return self.clone();
        }
        DevHistory {
            months: self.months.clone(),
            paid: self.paid.iter().map(|&p| py_max0(p - deductible)).collect(),
            incurred: self
                .incurred
                .iter()
                .map(|&i| py_max0(i - deductible))
                .collect(),
        }
    }

    /// Cap every value at `limit`.
    pub fn capped(&self, limit: f64) -> DevHistory {
        DevHistory {
            months: self.months.clone(),
            paid: self.paid.iter().map(|&p| py_min(p, limit)).collect(),
            incurred: self.incurred.iter().map(|&i| py_min(i, limit)).collect(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn h(m: &[i64], p: &[f64], i: &[f64]) -> DevHistory {
        DevHistory {
            months: m.to_vec(),
            paid: p.to_vec(),
            incurred: i.to_vec(),
        }
    }

    #[test]
    fn incremental_and_errors() {
        assert_eq!(
            DevHistory::incremental(&[1.0, 3.0, 6.0]).unwrap(),
            vec![1.0, 2.0, 3.0]
        );
        assert_eq!(DevHistory::incremental(&[]), Err(DevError::EmptyIndex));
    }

    #[test]
    fn lazy_length_and_latest() {
        let x = h(&[1, 2], &[1.0], &[2.0, 3.0]);
        assert_eq!(x.reserved(), Err(DevError::LengthMismatch));
        assert_eq!(
            h(&[], &[1.0], &[]).latest_reserved(),
            Err(DevError::EmptyIndex)
        );
        assert_eq!(h(&[], &[], &[5.0]).latest_reserved(), Ok(0.0));
    }

    #[test]
    fn mean_duration() {
        let x = h(&[1, 2], &[10.0, 30.0], &[10.0, 30.0]);
        // payments 10 @1, 20 @2 => 50/30
        assert!((x.mean_payment_duration().unwrap().unwrap() - 50.0 / 30.0).abs() < 1e-12);
        assert_eq!(h(&[], &[], &[]).mean_payment_duration(), Ok(None));
    }

    #[test]
    fn uncapped_and_capped() {
        let x = h(&[1, 2], &[50.0, 120.0], &[80.0, 150.0]);
        let u = x.uncapped(20.0, false);
        assert_eq!(u.paid, vec![30.0, 100.0]);
        assert_eq!(u.capped(100.0).incurred, vec![60.0, 100.0]);
        assert_eq!(x.uncapped(20.0, true), x);
        assert!(py_max0(f64::NAN).is_nan());
    }
}
