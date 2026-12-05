//! Cash-flow schedules and the NSE price/yield convention (verified on the data):
//! price CLEAN per 100 face, yield ANNUAL EFFECTIVE, time ACT/365, settlement = trade date,
//! coupon = rate / frequency per period, accrued = rate × days since last coupon / 365.
//! Odd first period (previous schedule date < issue date ≤ settle): interest accrues from the issue
//! date and the first coupon is rate × (first coupon date − issue date) / 365.
//! Port of `research/data/schedule.py` (parity reference).

use crate::date::{civil_from_days, days_from_civil, days_in_month, Day};

/// Shift by whole months, clamping the day to the month length.
pub fn add_months(d: Day, months: i32) -> Day {
    let (y, m, dd) = civil_from_days(d);
    let t = y * 12 + (m as i32 - 1) + months;
    let (ny, nm) = (t.div_euclid(12), t.rem_euclid(12) as u32 + 1);
    days_from_civil(ny, nm, dd.min(days_in_month(ny, nm)))
}

/// Months between coupons; `None` unless freq ∈ {1, 2, 4, 12}.
pub fn step_months(freq: u32) -> Option<i32> {
    match freq {
        1 | 2 | 4 | 12 => Some(12 / freq as i32),
        _ => None,
    }
}

/// (previous coupon date ≤ settle, coupon dates > settle ascending), stepped back from maturity
/// (each date = maturity − k·step, clamped, not cumulative). Empty when maturity ≤ settle.
pub fn coupon_dates(settle: Day, maturity: Day, freq: u32, out: &mut Vec<Day>) -> Option<Day> {
    let step = step_months(freq)?;
    out.clear();
    let mut k = 0;
    loop {
        let d = add_months(maturity, -step * k);
        if d <= settle {
            out.reverse();
            return Some(d);
        }
        out.push(d);
        k += 1;
        if k > 12 * 200 {
            return None; // > 200 years: junk terms
        }
    }
}

/// A bond's fixed terms.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Bond {
    pub coupon_pct: f64,
    pub freq: u32,
    pub maturity: Day,
    pub issue: Option<Day>,
}

/// Cash flows strictly after `settle`: times (ACT/365 years) and amounts per 100 face.
#[derive(Debug, Default, Clone)]
pub struct Flows {
    pub t: Vec<f64>,
    pub cf: Vec<f64>,
    /// Accrued interest per 100 at settle.
    pub accrued: f64,
    dates: Vec<Day>,
}

impl Flows {
    /// Fill for `bond` at `settle`; `false` if the terms are unusable or the bond has matured.
    pub fn build(&mut self, b: &Bond, settle: Day) -> bool {
        self.t.clear();
        self.cf.clear();
        let Some(prev) = coupon_dates(settle, b.maturity, b.freq, &mut self.dates) else {
            return false;
        };
        if self.dates.is_empty() {
            return false;
        }
        let c = b.coupon_pct / b.freq as f64;
        let odd = b.issue.filter(|&i| prev < i && i <= settle);
        for (k, &d) in self.dates.iter().enumerate() {
            let coupon = match odd {
                Some(i) if k == 0 => b.coupon_pct * (d - i) as f64 / 365.0,
                _ => c,
            };
            self.t.push((d - settle) as f64 / 365.0);
            self.cf
                .push(coupon + if d == b.maturity { 100.0 } else { 0.0 });
        }
        self.accrued = b.coupon_pct * (settle - odd.unwrap_or(prev)) as f64 / 365.0;
        true
    }

    /// (dirty, dP/dy, Σ t·PV) at annual-effective yield `y` (decimal).
    fn dirty(&self, y: f64) -> (f64, f64, f64) {
        let (mut p, mut dp, mut w) = (0.0, 0.0, 0.0);
        let ly = (1.0 + y).ln();
        for (&t, &cf) in self.t.iter().zip(&self.cf) {
            let pv = cf * (-t * ly).exp();
            p += pv;
            w += t * pv;
            dp -= t * pv / (1.0 + y);
        }
        (p, dp, w)
    }

    /// (clean price, modified duration) at annual-effective yield in percent.
    pub fn price(&self, ytm_pct: f64) -> (f64, f64) {
        let y = ytm_pct / 100.0;
        let (p, _, w) = self.dirty(y);
        (p - self.accrued, w / p / (1.0 + y))
    }

    /// Yield (percent) whose clean price equals `clean`. Safeguarded Newton on (−99%, 1000%).
    pub fn yield_pct(&self, clean: f64) -> Option<f64> {
        let target = clean + self.accrued;
        if !(target.is_finite() && target > 0.0) || self.t.is_empty() {
            return None;
        }
        let (mut lo, mut hi) = (-0.99, 10.0); // price is decreasing in y
        let mut y = 0.08;
        for _ in 0..200 {
            let (p, dp, _) = self.dirty(y);
            let f = p - target;
            if f.abs() < 1e-12 * target.max(1.0) {
                return Some(y * 100.0);
            }
            if f > 0.0 {
                lo = y;
            } else {
                hi = y;
            }
            let mut ny = y - f / dp;
            if !(ny > lo && ny < hi) || !ny.is_finite() {
                ny = 0.5 * (lo + hi);
            }
            if (ny - y).abs() < 1e-15 {
                return Some(ny * 100.0);
            }
            y = ny;
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::date::ymd;

    fn d(y: i32, m: u32, dd: u32) -> Day {
        ymd(y, m, dd).unwrap()
    }

    #[test]
    fn months() {
        assert_eq!(add_months(d(2024, 1, 31), 1), d(2024, 2, 29));
        assert_eq!(add_months(d(2024, 3, 31), -1), d(2024, 2, 29));
        assert_eq!(add_months(d(2024, 12, 15), 1), d(2025, 1, 15));
        assert_eq!(add_months(d(2024, 1, 15), -13), d(2022, 12, 15));
    }

    #[test]
    fn schedule_steps_from_maturity() {
        let mut v = Vec::new();
        // Maturity on the 31st: dates clamp per month but don't drift (not cumulative).
        let prev = coupon_dates(d(2026, 1, 10), d(2026, 8, 31), 4, &mut v).unwrap();
        assert_eq!(prev, d(2025, 11, 30));
        assert_eq!(v, vec![d(2026, 2, 28), d(2026, 5, 31), d(2026, 8, 31)]);
        assert!(
            coupon_dates(d(2026, 1, 1), d(2026, 1, 1), 2, &mut v).unwrap() == d(2026, 1, 1)
                && v.is_empty()
        );
        assert!(coupon_dates(d(2026, 1, 1), d(2027, 1, 1), 3, &mut v).is_none());
    }

    #[test]
    fn odd_first_coupon() {
        let b = Bond {
            coupon_pct: 8.0,
            freq: 1,
            maturity: d(2027, 6, 1),
            issue: Some(d(2025, 9, 1)),
        };
        let mut f = Flows::default();
        assert!(f.build(&b, d(2025, 10, 1)));
        assert!((f.accrued - 8.0 * 30.0 / 365.0).abs() < 1e-12);
        assert!((f.cf[0] - 8.0 * 273.0 / 365.0).abs() < 1e-12);
        assert!((f.cf[1] - 108.0).abs() < 1e-12);
        // After the first coupon date the schedule is regular again.
        assert!(f.build(&b, d(2026, 7, 1)));
        assert!((f.accrued - 8.0 * 30.0 / 365.0).abs() < 1e-12);
        assert!((f.cf[0] - 108.0).abs() < 1e-12);
    }

    #[test]
    fn par_bond_and_roundtrip() {
        // Annual coupon on a coupon date: clean price at ytm = coupon is 100 when all periods are 365 days.
        let b = Bond {
            coupon_pct: 8.0,
            freq: 1,
            maturity: d(2027, 6, 1),
            issue: None,
        };
        let mut f = Flows::default();
        assert!(f.build(&b, d(2025, 6, 1)));
        let (p, md) = f.price(8.0);
        assert!((p - 100.0).abs() < 1e-9, "{p}");
        assert!(md > 1.7 && md < 1.9);
        for (settle, px) in [
            (d(2025, 9, 17), 97.25),
            (d(2026, 12, 31), 101.0),
            (d(2025, 6, 2), 80.0),
        ] {
            assert!(f.build(&b, settle));
            let y = f.yield_pct(px).unwrap();
            assert!((f.price(y).0 - px).abs() < 1e-9);
        }
        assert!(!f.build(&b, d(2027, 6, 1)));
        assert!(f.yield_pct(-200.0).is_none());
    }
}
