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

impl ContractType {
    /// Per-occurrence covers whose capacity can be reinstated: `EXCESS_OF_LOSS` and
    /// `FRANCHISE_DEDUCTIBLE`. Reinstatements on any other type are ignored.
    pub fn is_excess_of_loss_family(&self) -> bool {
        matches!(
            self,
            ContractType::ExcessOfLoss | ContractType::FranchiseDeductible
        )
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
    /// Share ceded by a QUOTA_SHARE layer (1.0 cedes the whole loss); unused by other types.
    pub cession: f64,
}

impl LayerSpec {
    /// Per-occurrence loss to the layer for `gross`. QUOTA_SHARE returns `cession * gross`.
    pub fn loss(&self, gross: f64) -> Result<f64, CoreError> {
        match self.layer_type {
            ContractType::QuotaShare => Ok(self.cession * gross),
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

/// A layer's occurrence terms plus its annual terms (aggregate deductible and limit,
/// reinstatements). Applies spec section 4.2 steps 2-5 to one year of losses; the
/// conventions follow Clark, D.R. (1996/2014), *Basics of Reinsurance Pricing*, CAS.
#[derive(Debug, Clone, PartialEq)]
pub struct LayerTerms {
    pub occurrence: LayerSpec,
    pub aggregate_attachment: f64,
    /// `> 0` caps the annual ceded loss; `0` means "no explicit aggregate limit".
    pub aggregate_limit: f64,
    pub number_of_reinstatements: u32,
    /// `rate_j` at index `j - 1` for `j = 1..=min(number_of_reinstatements, largest key)`;
    /// a missing `j`, or one past the end, has rate 0.
    pub reinstatement_rates: Vec<f64>,
}

impl LayerTerms {
    /// Terms from the raw layer fields. `reinstatement_cost` maps reinstatement number
    /// `j` (1-based) to its premium rate; a missing `j` is a free reinstatement and keys
    /// outside `1..=number_of_reinstatements` are ignored. A negative number of
    /// reinstatements counts as none.
    pub fn new(
        occurrence: LayerSpec,
        aggregate_attachment: f64,
        aggregate_limit: f64,
        number_of_reinstatements: i64,
        reinstatement_cost: &[(i64, f64)],
    ) -> Self {
        let k = number_of_reinstatements.clamp(0, u32::MAX as i64) as u32;
        let rate = |j: i64| {
            reinstatement_cost
                .iter()
                .find(|(key, _)| *key == j)
                .map_or(0.0, |(_, r)| *r)
        };
        // Rates past the largest key are all 0 (free), so they are not stored: a huge
        // `number_of_reinstatements` costs no memory.
        let largest_key = reinstatement_cost
            .iter()
            .map(|(j, _)| *j)
            .max()
            .unwrap_or(0);
        LayerTerms {
            occurrence,
            aggregate_attachment,
            aggregate_limit,
            number_of_reinstatements: k,
            reinstatement_rates: (1..=largest_key.min(k as i64)).map(rate).collect(),
        }
    }

    /// Occurrence terms only: no aggregate deductible or limit, no reinstatements.
    pub fn occurrence_only(occurrence: LayerSpec) -> Self {
        LayerTerms::new(occurrence, 0.0, 0.0, 0, &[])
    }

    /// Reinstatements that count: `number_of_reinstatements` for the XoL family, else 0.
    pub fn effective_reinstatements(&self) -> u32 {
        if self.occurrence.layer_type.is_excess_of_loss_family() {
            self.number_of_reinstatements
        } else {
            0
        }
    }

    /// Annual capacity (step 4), with `k` the effective reinstatements and
    /// `L = occurrence_limit`:
    ///
    /// * `aggregate_limit > 0` and `k > 0` (XoL family): `min(aggregate_limit, L * (1 + k))`
    ///   -- the reinstatements bound the capacity even when the aggregate limit is larger;
    /// * `aggregate_limit > 0`, `k = 0`: `aggregate_limit`;
    /// * `aggregate_limit = 0`, `k > 0` (XoL family): `L * (1 + k)`;
    /// * otherwise unlimited (`f64::INFINITY`) -- so the legacy `aggregate_limit = 0`, no
    ///   reinstatements, is unlimited.
    ///
    /// `k` is 0 off the XoL family, so a proportional layer or a stop loss is capped by its
    /// aggregate limit alone.
    pub fn capacity(&self) -> f64 {
        let k = self.effective_reinstatements();
        let reinstated = || self.occurrence.limit * (1.0 + k as f64);
        match (self.aggregate_limit > 0.0, k > 0) {
            (true, true) => self.aggregate_limit.min(reinstated()),
            (true, false) => self.aggregate_limit,
            (false, true) => reinstated(),
            (false, false) => f64::INFINITY,
        }
    }

    /// Annual ceded loss (steps 2-4): `min(max(base - aggregate_attachment, 0), capacity)`
    /// where `base` is `ground_up_total` (sum of ground-up losses) for AGGREGATE_STOP_LOSS
    /// -- whose occurrence terms are ignored -- and `recoveries_total` (sum of
    /// per-occurrence recoveries) for every other type.
    pub fn annual_ceded(&self, recoveries_total: f64, ground_up_total: f64) -> f64 {
        let base = if self.occurrence.layer_type == ContractType::AggregateStopLoss {
            ground_up_total
        } else {
            recoveries_total
        };
        (base - self.aggregate_attachment)
            .max(0.0)
            .min(self.capacity())
    }

    /// Reinstatement premium factor (step 5), pro rata as to amount (not time):
    /// `f = sum_{j=1..k} rate_j * min(max(C - (j-1) L, 0), L) / L` with `C` the annual
    /// ceded loss and `L = occurrence_limit`. Reinstatement premium = `f * deposit premium`.
    /// `0` when `L <= 0` or the layer has no (effective) reinstatements.
    pub fn reinstatement_premium_factor(&self, annual_ceded: f64) -> f64 {
        let l = self.occurrence.limit;
        let k = self.effective_reinstatements() as usize;
        if k == 0 || l.is_nan() || l <= 0.0 {
            return 0.0;
        }
        let mut f = 0.0;
        for (j, rate) in self.reinstatement_rates.iter().take(k).enumerate() {
            let used = (annual_ceded - j as f64 * l).max(0.0).min(l);
            f += rate * used / l;
        }
        f
    }

    /// `(annual ceded loss, reinstatement premium factor)` for one year of ground-up
    /// losses. Recoveries are summed in order starting from 0.0, exactly as the
    /// occurrence-only simulation always did, so default terms give identical numbers.
    pub fn apply_year(&self, ground_up: &[f64]) -> Result<(f64, f64), CoreError> {
        let ceded = if self.occurrence.layer_type == ContractType::AggregateStopLoss {
            // Explicit 0.0 start: `Iterator::sum` for floats starts at -0.0.
            let total = ground_up.iter().fold(0.0, |acc, &x| acc + x);
            self.annual_ceded(0.0, total)
        } else {
            let mut total = 0.0;
            for &x in ground_up {
                total += self.occurrence.loss(x)?;
            }
            self.annual_ceded(total, 0.0)
        };
        Ok((ceded, self.reinstatement_premium_factor(ceded)))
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
            cession: 1.0,
        };
        assert_eq!(
            spec.loss(1.0),
            Err(CoreError::MissingSumInsured { layer_id: 3 })
        );
        spec.sum_insured = Some(1000.0);
        assert!((spec.loss(100.0).unwrap() - 30.0).abs() < 1e-12);
        spec.layer_type = ContractType::QuotaShare;
        assert_eq!(spec.loss(7.0), Ok(7.0));
        spec.cession = 0.4;
        assert_eq!(spec.loss(10.0), Ok(4.0));
        spec.layer_type = ContractType::ExcessOfLoss;
        assert_eq!(spec.loss(500.0), Ok(100.0));
    }

    // ---- annual terms (spec 4.2 steps 2-5) -------------------------------------------

    fn spec(layer_type: ContractType, attachment: f64, limit: f64) -> LayerSpec {
        LayerSpec {
            layer_id: 1,
            layer_type,
            attachment,
            limit,
            sum_insured: None,
            cession: 1.0,
        }
    }

    fn close(a: f64, b: f64) -> bool {
        (a - b).abs() <= 1e-9 * b.abs().max(1.0)
    }

    #[test]
    fn xol_with_aggregate_deductible_and_limit() {
        // 100 xs 50, AAD 30, AL 120. Losses 80, 200, 40, 170:
        // recoveries 30, 100, 0, 100 -> R = 230; C = min(max(230 - 30, 0), 120) = 120.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            30.0,
            120.0,
            0,
            &[],
        );
        assert_eq!(t.capacity(), 120.0);
        assert_eq!(t.apply_year(&[80.0, 200.0, 40.0, 170.0]), Ok((120.0, 0.0)));
        // One loss of 80: R = 30 -> C = max(30 - 30, 0) = 0 (all inside the AAD).
        assert_eq!(t.apply_year(&[80.0]), Ok((0.0, 0.0)));
        // Losses 80, 110: R = 30 + 60 = 90 -> C = 90 - 30 = 60.
        assert_eq!(t.apply_year(&[80.0, 110.0]), Ok((60.0, 0.0)));
    }

    #[test]
    fn one_reinstatement_at_100_percent() {
        // 100 xs 50, 1 reinstatement at 100%: capacity 100 * (1 + 1) = 200.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            0.0,
            1,
            &[(1, 1.0)],
        );
        assert_eq!(t.capacity(), 200.0);
        // Losses 110, 90: R = 60 + 40 = 100 -> C = 100; f = 1.0 * min(100, 100)/100 = 1.0.
        assert_eq!(t.apply_year(&[110.0, 90.0]), Ok((100.0, 1.0)));
        // One loss 120: R = C = 70; f = 1.0 * 70/100 = 0.7 (pro rata as to amount).
        let (c, f) = t.apply_year(&[120.0]).unwrap();
        assert_eq!(c, 70.0);
        assert!(close(f, 0.7));
        // Losses 500, 500, 500: R = 300 -> C = min(300, 200) = 200;
        // f = 1.0 * min(max(200 - 0, 0), 100)/100 = 1.0 (only one reinstatement to pay).
        assert_eq!(t.apply_year(&[500.0, 500.0, 500.0]), Ok((200.0, 1.0)));
    }

    #[test]
    fn two_reinstatements_at_100_and_50_percent() {
        // 100 xs 50, 2 reinstatements: 1st at 100%, 2nd at 50%: capacity 300.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            0.0,
            2,
            &[(1, 1.0), (2, 0.5)],
        );
        assert_eq!(t.capacity(), 300.0);
        // Losses 200, 130: R = 100 + 80 = 180 -> C = 180;
        // f = 1.0 * min(180, 100)/100 + 0.5 * min(180 - 100, 100)/100 = 1.0 + 0.4 = 1.4.
        let (c, f) = t.apply_year(&[200.0, 130.0]).unwrap();
        assert_eq!(c, 180.0);
        assert!(close(f, 1.4));
        // Four full losses: R = 400 -> C = 300; f = 1.0 + 0.5 = 1.5.
        let (c, f) = t.apply_year(&[150.0, 150.0, 150.0, 150.0]).unwrap();
        assert_eq!(c, 300.0);
        assert!(close(f, 1.5));
        // A missing rate is a free reinstatement: {1: 0.5} with k = 2 and C = 180 ->
        // f = 0.5 * 100/100 + 0 * 80/100 = 0.5.
        let free_second = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            0.0,
            2,
            &[(1, 0.5), (7, 9.0)],
        );
        assert_eq!(free_second.reinstatement_rates, vec![0.5, 0.0]);
        assert!(close(free_second.reinstatement_premium_factor(180.0), 0.5));
    }

    #[test]
    fn aggregate_limit_overrides_reinstatement_capacity() {
        // 100 xs 0, 2 reinstatements at 100% each, AL 150 (< 300): C = min(250, 150) = 150;
        // f = 1.0 * 100/100 + 1.0 * min(150 - 100, 100)/100 = 1.5.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 0.0, 100.0),
            0.0,
            150.0,
            2,
            &[(1, 1.0), (2, 1.0)],
        );
        assert_eq!(t.capacity(), 150.0);
        let (c, f) = t.apply_year(&[100.0, 100.0, 50.0]).unwrap();
        assert_eq!(c, 150.0);
        assert!(close(f, 1.5));
    }

    #[test]
    fn reinstatements_cap_an_aggregate_limit_above_them() {
        // 100 xs 50, 1 reinstatement at 100%, AL 500: capacity = min(500, 100 * (1 + 1))
        // = 200 (before: the AL alone, 500).
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            500.0,
            1,
            &[(1, 1.0)],
        );
        assert_eq!(t.capacity(), 200.0);
        // Losses 200, 200, 200, 200: r = 100 x 4 -> R = 400 -> C = min(400, 200) = 200
        // (the AL alone would give 400); f = 1.0 * min(200, 100)/100 = 1.0.
        assert_eq!(t.apply_year(&[200.0; 4]), Ok((200.0, 1.0)));
        // Below the cap nothing changes: losses 150, 120 -> R = 100 + 70 = 170 -> C = 170;
        // f = 1.0 * 100/100 = 1.0.
        assert_eq!(t.apply_year(&[150.0, 120.0]), Ok((170.0, 1.0)));
        // With an AAD of 30: R = 400 -> max(400 - 30, 0) = 370 -> min(370, 200) = 200.
        let aad = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            30.0,
            500.0,
            1,
            &[(1, 1.0)],
        );
        assert_eq!(aad.apply_year(&[200.0; 4]), Ok((200.0, 1.0)));
        // AL exactly (1 + k) L, and AL just below it: the smaller of the two.
        let equal = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            200.0,
            1,
            &[],
        );
        assert_eq!(equal.capacity(), 200.0);
        let below = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 50.0, 100.0),
            0.0,
            199.0,
            1,
            &[],
        );
        assert_eq!(below.capacity(), 199.0);
        // Franchise 200 attachment, 300 limit, 2 reinstatements, AL 1,000:
        // capacity = min(1,000, 300 * 3) = 900. Losses 400 x 4: r = 300 x 4 = 1,200 -> 900.
        let franchise = LayerTerms::new(
            spec(ContractType::FranchiseDeductible, 200.0, 300.0),
            0.0,
            1_000.0,
            2,
            &[],
        );
        assert_eq!(franchise.capacity(), 900.0);
        assert_eq!(franchise.apply_year(&[400.0; 4]), Ok((900.0, 0.0)));
        // Off the XoL family the reinstatements are ignored: the AL alone.
        let stop_loss = LayerTerms::new(
            spec(ContractType::AggregateStopLoss, 0.0, 100.0),
            0.0,
            5_000.0,
            1,
            &[],
        );
        assert_eq!(stop_loss.capacity(), 5_000.0);
        let mut qs_spec = spec(ContractType::QuotaShare, 0.0, 100.0);
        qs_spec.cession = 0.5;
        assert_eq!(
            LayerTerms::new(qs_spec, 0.0, 5_000.0, 1, &[]).capacity(),
            5_000.0
        );
    }

    #[test]
    fn stop_loss_uses_annual_ground_up_sum() {
        // Stop loss 500 xs 1,000 annual: occurrence terms (here 10 xs 20) ignored.
        // Losses 300, 400, 600: S = 1,300 -> C = min(max(1,300 - 1,000, 0), 500) = 300.
        let t = LayerTerms::new(
            spec(ContractType::AggregateStopLoss, 20.0, 10.0),
            1_000.0,
            500.0,
            3,
            &[(1, 1.0)],
        );
        assert_eq!(t.capacity(), 500.0);
        assert_eq!(t.apply_year(&[300.0, 400.0, 600.0]), Ok((300.0, 0.0)));
        // S = 2,000 -> capped at 500; reinstatements never apply to a stop loss: f = 0.
        assert_eq!(t.apply_year(&[1_000.0, 1_000.0]), Ok((500.0, 0.0)));
        // S = 900 below the attachment -> 0. An empty year -> exactly +0.0.
        assert_eq!(t.apply_year(&[900.0]), Ok((0.0, 0.0)));
        let (empty, _) = t.apply_year(&[]).unwrap();
        assert!(empty == 0.0 && empty.is_sign_positive());
        // aggregate_limit 0 -> unlimited (no occurrence-based capacity for a stop loss).
        let unlimited = LayerTerms::new(
            spec(ContractType::AggregateStopLoss, 20.0, 10.0),
            1_000.0,
            0.0,
            3,
            &[],
        );
        assert_eq!(unlimited.capacity(), f64::INFINITY);
        assert_eq!(unlimited.apply_year(&[5_000.0]), Ok((4_000.0, 0.0)));
    }

    #[test]
    fn quota_share_with_cession_0_4() {
        // QS 40%: losses 100, 250 -> r = 40, 100 -> C = 140. With AL 120 -> C = 120.
        let mut qs_spec = spec(ContractType::QuotaShare, 0.0, 0.0);
        qs_spec.cession = 0.4;
        let t = LayerTerms::occurrence_only(qs_spec.clone());
        let (c, f) = t.apply_year(&[100.0, 250.0]).unwrap();
        assert!(close(c, 140.0));
        assert_eq!(f, 0.0);
        let capped = LayerTerms::new(qs_spec, 0.0, 120.0, 2, &[(1, 1.0)]);
        // Reinstatements are ignored on a proportional layer: capacity is AL only, f = 0.
        assert_eq!(capped.apply_year(&[100.0, 250.0]), Ok((120.0, 0.0)));
    }

    #[test]
    fn franchise_with_reinstatement() {
        // Franchise 200 attachment, 300 limit, 1 reinstatement at 50%: capacity 600.
        // Losses 150 (below: 0), 250 (pierces: 250), 400 (pierces: min(400, 300) = 300):
        // R = 550 -> C = 550; f = 0.5 * min(550, 300)/300 = 0.5.
        let t = LayerTerms::new(
            spec(ContractType::FranchiseDeductible, 200.0, 300.0),
            0.0,
            0.0,
            1,
            &[(1, 0.5)],
        );
        assert_eq!(t.capacity(), 600.0);
        let (c, f) = t.apply_year(&[150.0, 250.0, 400.0]).unwrap();
        assert_eq!(c, 550.0);
        assert!(close(f, 0.5));
        // Loss 250 only: C = 250 -> f = 0.5 * 250/300 = 0.41666...
        assert!(close(
            t.apply_year(&[250.0]).unwrap().1,
            0.5 * 250.0 / 300.0
        ));
    }

    #[test]
    fn surplus_share_with_aggregate_deductible() {
        // SI 1,000, retained 400, surplus limit 300 -> 30% of each loss.
        // Losses 100, 200 -> r = 30, 60 -> R = 90; AAD 20 -> C = 70.
        let mut s = spec(ContractType::SurplusShare, 400.0, 300.0);
        s.sum_insured = Some(1_000.0);
        let t = LayerTerms::new(s.clone(), 20.0, 0.0, 0, &[]);
        let (c, f) = t.apply_year(&[100.0, 200.0]).unwrap();
        assert!(close(c, 70.0));
        assert_eq!(f, 0.0);
        s.sum_insured = None;
        let missing = LayerTerms::occurrence_only(s);
        assert_eq!(
            missing.apply_year(&[1.0]),
            Err(CoreError::MissingSumInsured { layer_id: 1 })
        );
    }

    #[test]
    fn legacy_zero_zero_is_unlimited_and_identical() {
        // aggregate_limit 0 and no reinstatements: unlimited, AAD 0 -> C = R exactly.
        let t = LayerTerms::occurrence_only(spec(ContractType::ExcessOfLoss, 50.0, 100.0));
        assert_eq!(t.capacity(), f64::INFINITY);
        let losses = [80.0, 1e9, 51.5, 0.0, 150.25];
        let mut r = 0.0;
        for &x in &losses {
            r += xol(x, 50.0, 100.0);
        }
        assert_eq!(t.apply_year(&losses), Ok((r, 0.0)));
        // Zero or negative occurrence limit never divides by zero.
        let zero = LayerTerms::new(spec(ContractType::ExcessOfLoss, 0.0, 0.0), 0.0, 0.0, 2, &[]);
        assert_eq!(zero.capacity(), 0.0);
        assert_eq!(zero.reinstatement_premium_factor(10.0), 0.0);
        // A negative number of reinstatements counts as none.
        let neg = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 0.0, 100.0),
            0.0,
            0.0,
            -3,
            &[],
        );
        assert_eq!(neg.number_of_reinstatements, 0);
        assert_eq!(neg.capacity(), f64::INFINITY);
    }

    #[test]
    fn huge_reinstatement_count_stores_only_keyed_rates() {
        // k = 10^9 with rates for j = 1, 2 only: capacity 100 * (1 + 10^9); C = 250 ->
        // f = 1.0 * 100/100 + 0.5 * 100/100 + 0 (j = 3 is free) = 1.5.
        let t = LayerTerms::new(
            spec(ContractType::ExcessOfLoss, 0.0, 100.0),
            0.0,
            0.0,
            1_000_000_000,
            &[(1, 1.0), (2, 0.5), (0, 9.0), (-4, 9.0)],
        );
        assert_eq!(t.reinstatement_rates, vec![1.0, 0.5]);
        assert_eq!(t.capacity(), 100.0 * (1.0 + 1e9));
        assert!(close(t.reinstatement_premium_factor(250.0), 1.5));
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
