//! Scalar layer loss functions, treaty enums and `LayerSpec`.

use crate::CoreError;

/// Mirrors the member names of Python's `pyre.enums.ContractType`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ContractType {
    QuotaShare,
    ExcessOfLoss,
    FranchiseDeductible,
    SurplusShare,
    AggregateStopLoss,
}

impl ContractType {
    /// Python member name (e.g. `"QUOTA_SHARE"`).
    pub fn name(&self) -> &'static str {
        match self {
            ContractType::QuotaShare => "QUOTA_SHARE",
            ContractType::ExcessOfLoss => "EXCESS_OF_LOSS",
            ContractType::FranchiseDeductible => "FRANCHISE_DEDUCTIBLE",
            ContractType::SurplusShare => "SURPLUS_SHARE",
            ContractType::AggregateStopLoss => "AGGREGATE_STOP_LOSS",
        }
    }

    pub fn from_name(name: &str) -> Option<Self> {
        Some(match name {
            "QUOTA_SHARE" => ContractType::QuotaShare,
            "EXCESS_OF_LOSS" => ContractType::ExcessOfLoss,
            "FRANCHISE_DEDUCTIBLE" => ContractType::FranchiseDeductible,
            "SURPLUS_SHARE" => ContractType::SurplusShare,
            "AGGREGATE_STOP_LOSS" => ContractType::AggregateStopLoss,
            _ => return None,
        })
    }
}

macro_rules! name_enum {
    ($(#[$m:meta])* $ty:ident { $($var:ident => $s:literal),+ $(,)? }) => {
        $(#[$m])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $ty { $($var),+ }

        impl $ty {
            /// Python member name.
            pub fn name(&self) -> &'static str {
                match self { $($ty::$var => $s),+ }
            }

            pub fn from_name(name: &str) -> Option<Self> {
                Some(match name { $($s => $ty::$var,)+ _ => return None })
            }
        }
    };
}

name_enum!(
    /// Mirrors `pyre.enums.ClaimTriggerBasis`.
    ClaimTriggerBasis { Lod => "LOD", Rad => "RAD", Cmb => "CMB" }
);
name_enum!(
    /// Mirrors `pyre.enums.ExposureBasis`.
    ExposureBasis { Earned => "EARNED", Written => "WRITTEN" }
);
name_enum!(
    /// Mirrors `pyre.enums.IndexationClauseType`.
    IndexationClauseType { FullIndexation => "FULL_INDEXATION", Fic => "FIC", Sic => "SIC" }
);
name_enum!(
    /// Mirrors `pyre.enums.ClaimYearType`.
    ClaimYearType {
        AccidentYear => "ACCIDENT_YEAR",
        UnderwritingYear => "UNDERWRITING_YEAR",
        ReportedYear => "REPORTED_YEAR",
    }
);

impl ClaimTriggerBasis {
    /// Claim year basis implied by the trigger basis.
    pub fn claim_year(&self) -> Option<ClaimYearType> {
        match self {
            ClaimTriggerBasis::Rad => Some(ClaimYearType::UnderwritingYear),
            ClaimTriggerBasis::Cmb => Some(ClaimYearType::ReportedYear),
            ClaimTriggerBasis::Lod => Some(ClaimYearType::AccidentYear),
        }
    }
}

/// Snapshot of the fields of a layer needed to compute loss to the layer.
#[derive(Debug, Clone, PartialEq)]
pub struct LayerSpec {
    pub layer_id: i64,
    pub layer_type: ContractType,
    pub attachment: f64,
    pub limit: f64,
    pub sum_insured: Option<f64>,
}

impl LayerSpec {
    /// Loss to the layer for `gross`. QUOTA_SHARE returns gross unscaled (quirk preserved).
    pub fn loss(&self, gross: f64) -> Result<f64, CoreError> {
        match self.layer_type {
            ContractType::QuotaShare => Ok(gross),
            ContractType::SurplusShare => {
                let si = self.sum_insured.ok_or(CoreError::MissingSumInsured {
                    layer_id: self.layer_id,
                })?;
                Ok(surplus_share(gross, si, self.attachment, self.limit))
            }
            ContractType::FranchiseDeductible => Ok(franchise(gross, self.attachment, self.limit)),
            ContractType::ExcessOfLoss | ContractType::AggregateStopLoss => {
                Ok(xol(gross, self.attachment, self.limit))
            }
        }
    }
}

/// `max(min(gross - attachment, limit), 0)`
pub fn xol(gross: f64, attachment: f64, limit: f64) -> f64 {
    (gross - attachment).min(limit).max(0.0)
}

/// `max(gross * cession, 0)`
pub fn qs(gross: f64, cession: f64) -> f64 {
    (gross * cession).max(0.0)
}

/// Franchise deductible (quirk preserved): `min(gross, limit)` once gross exceeds attachment.
pub fn franchise(gross: f64, attachment: f64, limit: f64) -> f64 {
    if gross > attachment {
        gross.min(limit)
    } else {
        0.0
    }
}

pub fn surplus_share(gross: f64, sum_insured: f64, retained_line: f64, surplus_limit: f64) -> f64 {
    if sum_insured <= 0.0 {
        return 0.0;
    }
    let over = (sum_insured - retained_line).max(0.0);
    let ceded = over.min(surplus_limit);
    (ceded / sum_insured) * gross
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xol_boundaries() {
        assert_eq!(xol(100.0, 100.0, 50.0), 0.0);
        assert_eq!(xol(50.0, 100.0, 50.0), 0.0);
        assert_eq!(xol(120.0, 100.0, 50.0), 20.0);
        assert_eq!(xol(500.0, 100.0, 50.0), 50.0);
    }

    #[test]
    fn qs_boundaries() {
        assert_eq!(qs(100.0, 0.25), 25.0);
        assert_eq!(qs(-100.0, 0.25), 0.0);
        assert_eq!(qs(0.0, 0.5), 0.0);
    }

    #[test]
    fn franchise_boundaries() {
        assert_eq!(franchise(100.0, 100.0, 500.0), 0.0);
        assert_eq!(franchise(150.0, 100.0, 500.0), 150.0);
        assert_eq!(franchise(900.0, 100.0, 500.0), 500.0);
    }

    #[test]
    fn surplus_share_boundaries() {
        assert_eq!(surplus_share(10.0, 0.0, 1.0, 1.0), 0.0);
        assert_eq!(surplus_share(10.0, -5.0, 1.0, 1.0), 0.0);
        // SI 1000, retained 400, limit 300 -> ceded 300/1000
        assert!((surplus_share(100.0, 1000.0, 400.0, 300.0) - 30.0).abs() < 1e-12);
        // SI below retained -> 0
        assert_eq!(surplus_share(100.0, 300.0, 400.0, 300.0), 0.0);
        // limit exceeds surplus
        assert!((surplus_share(100.0, 1000.0, 400.0, 5000.0) - 60.0).abs() < 1e-12);
    }

    #[test]
    fn layer_spec_dispatch() {
        let mut spec = LayerSpec {
            layer_id: 3,
            layer_type: ContractType::SurplusShare,
            attachment: 400.0,
            limit: 300.0,
            sum_insured: None,
        };
        assert_eq!(
            spec.loss(1.0),
            Err(CoreError::MissingSumInsured { layer_id: 3 })
        );
        spec.sum_insured = Some(1000.0);
        assert!((spec.loss(100.0).unwrap() - 30.0).abs() < 1e-12);
        spec.layer_type = ContractType::QuotaShare;
        assert_eq!(spec.loss(7.0), Ok(7.0));
        spec.layer_type = ContractType::ExcessOfLoss;
        assert_eq!(spec.loss(500.0), Ok(100.0));
    }

    #[test]
    fn enum_names_round_trip() {
        for b in [
            ClaimTriggerBasis::Lod,
            ClaimTriggerBasis::Rad,
            ClaimTriggerBasis::Cmb,
        ] {
            assert_eq!(ClaimTriggerBasis::from_name(b.name()), Some(b));
            assert!(b.claim_year().is_some());
        }
        assert_eq!(
            IndexationClauseType::from_name("FIC"),
            Some(IndexationClauseType::Fic)
        );
        assert_eq!(ClaimYearType::from_name("x"), None);
    }

    #[test]
    fn contract_type_names_round_trip() {
        for c in [
            ContractType::QuotaShare,
            ContractType::ExcessOfLoss,
            ContractType::FranchiseDeductible,
            ContractType::SurplusShare,
            ContractType::AggregateStopLoss,
        ] {
            assert_eq!(ContractType::from_name(c.name()), Some(c));
        }
        assert_eq!(ContractType::from_name("NOPE"), None);
    }
}
