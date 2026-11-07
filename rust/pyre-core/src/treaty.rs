//! Scalar layer loss functions and the contract-type enum.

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
