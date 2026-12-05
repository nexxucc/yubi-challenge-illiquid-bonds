//! In-scope ISIN-day panel: scope filter, curve, spread, label-quality flags.
//! Port of `research/data/build.py::build_panel` (CONTRACTS/data_schema.md §4–§6).

use crate::date::Day;
use crate::io::{Data, Static};
use crate::schedule::{Bond, Flows};

pub const BURN_IN_END: (i32, u32, u32) = (2023, 12, 31);
pub const PRICE_TOL: f64 = 1.0;
pub const WAP_RANGE: (f64, f64) = (20.0, 200.0);
pub const WAY_MAX: f64 = 30.0;
pub const MIN_TAU_Y: f64 = 0.25;

/// ISIN-level scope (data_schema §4): the reason an ISIN is out of scope, or `None` if in scope.
pub fn isin_out_of_scope(isin: &str, s: Option<&Static>) -> Option<&'static str> {
    let b = isin.as_bytes();
    if !(b.len() == 12 && b.starts_with(b"INE") && matches!(&b[7..9], b"07" | b"08")) {
        return Some("not an INE debenture (ISIN chars 8-9 not 07/08)");
    }
    let Some(s) = s else {
        return Some("ISIN absent from NSE bond reports");
    };
    if s.floating {
        return Some("floating (RESET) coupon");
    }
    let Some(c) = s.coupon_pct else {
        return Some("coupon missing/non-numeric");
    };
    if c <= 0.0 {
        return Some("zero coupon (redemption amount unknown)");
    }
    if c > 25.0 {
        return Some("coupon > 25%");
    }
    if s.maturity.is_none() {
        return Some("no maturity date (incl. perpetuals)");
    }
    if s.coupon_freq.is_none() {
        return Some("frequency not Y/HY/Q/M (cumulative, blank, junk)");
    }
    if s.face_value != Some(100.0) {
        return Some("face value != 100 (amortised)");
    }
    None
}

/// ACT/365 years. Multiplies by 1/365 as the reference data frame does: the results differ from a
/// division in the last bit, which matters where the corrector splits on exact values.
pub fn year_fraction(from: Day, to: Day) -> f64 {
    f64::from(to - from) * (1.0 / 365.0)
}

/// The bond terms of an in-scope static row.
pub fn bond_of(s: &Static) -> Option<Bond> {
    Some(Bond {
        coupon_pct: s.coupon_pct?,
        freq: s.coupon_freq?,
        maturity: s.maturity?,
        issue: s.issue_date,
    })
}

/// Panel rows sorted by (date, isin name). Indices refer to `Data`.
#[derive(Debug, Default, Clone)]
pub struct Panel {
    pub trade: Vec<u32>,
    pub date: Vec<Day>,
    pub day_idx: Vec<u32>,
    pub isin: Vec<u32>,
    pub static_idx: Vec<u32>,
    pub way_pct: Vec<f64>,
    pub wap: Vec<f64>,
    pub ttv_lakh: Vec<f64>,
    pub tau_y: Vec<f64>,
    pub mod_duration: Vec<f64>,
    pub accrued: Vec<f64>,
    pub curve_idx: Vec<u32>,
    pub zero_pct: Vec<f64>,
    pub spread_bp: Vec<f64>,
    pub px_err: Vec<f64>,
    pub price_ok: Vec<bool>,
    pub outlier: Vec<bool>,
    pub valid: Vec<bool>,
    /// All raw trading days, ascending (the day_idx calendar).
    pub calendar: Vec<Day>,
    /// (reason, rows removed) per scope step, in order.
    pub removed: Vec<(&'static str, usize)>,
}

impl Panel {
    pub fn len(&self) -> usize {
        self.trade.len()
    }
    pub fn is_empty(&self) -> bool {
        self.trade.is_empty()
    }
    /// Usable observation for the model: valid & price_ok & !outlier.
    pub fn usable(&self, r: usize) -> bool {
        self.valid[r] && self.price_ok[r] && !self.outlier[r]
    }
}

/// Median with the even-length mean convention (polars). Sorts `v` in place.
pub fn median(v: &mut [f64]) -> f64 {
    if v.is_empty() {
        return f64::NAN;
    }
    // Selection, not a sort: the regime multiplier takes this over ~40k scores every day.
    let n = v.len();
    let (below, &mut upper, _) = v.select_nth_unstable_by(n / 2, f64::total_cmp);
    if n % 2 == 1 {
        upper
    } else {
        let lower = below.iter().copied().max_by(f64::total_cmp);
        0.5 * (lower.unwrap_or(upper) + upper)
    }
}

/// Rank of each ISIN id in byte-wise name order (so sorts never compare strings).
pub fn name_rank(d: &Data) -> Vec<u32> {
    let mut ids: Vec<u32> = (0..d.isins.len() as u32).collect();
    ids.sort_unstable_by(|&a, &b| d.isins.name(a).cmp(d.isins.name(b)));
    let mut rank = vec![0u32; ids.len()];
    for (k, &i) in ids.iter().enumerate() {
        rank[i as usize] = k as u32;
    }
    rank
}

/// Rank of each static row's issuer code (dense ids for grouping).
fn issuer_ids(d: &Data) -> Vec<u32> {
    let mut m = std::collections::BTreeMap::new();
    for s in &d.statics {
        m.entry(s.issuer_code()).or_insert(0u32);
    }
    for (k, v) in m.values_mut().enumerate() {
        *v = k as u32;
    }
    d.statics.iter().map(|s| m[s.issuer_code()]).collect()
}

fn add_removed(rem: &mut Vec<(&'static str, usize)>, why: &'static str) {
    match rem.iter_mut().find(|(r, _)| *r == why) {
        Some(e) => e.1 += 1,
        None => rem.push((why, 1)),
    }
}

pub fn build(d: &Data) -> Panel {
    let t = &d.trades;
    let mut cal: Vec<Day> = t.date.clone();
    cal.sort_unstable();
    cal.dedup();
    let mut p = Panel {
        calendar: cal,
        ..Default::default()
    };

    // Row order: (date, isin name) like the final sort in `build.py`.
    let mut order: Vec<u32> = (0..t.len() as u32).collect();
    order.sort_by(|&a, &b| {
        let (a, b) = (a as usize, b as usize);
        t.date[a]
            .cmp(&t.date[b])
            .then_with(|| d.isins.name(t.isin[a]).cmp(d.isins.name(t.isin[b])))
    });

    let mut fl = Flows::default();
    for &r in &order {
        let r = r as usize;
        let (isin, date) = (t.isin[r], t.date[r]);
        let st = d.static_for(isin);
        if let Some(why) = isin_out_of_scope(d.isins.name(isin), st) {
            add_removed(&mut p.removed, why);
            continue;
        }
        let Some(s) = st else { continue };
        let Some(b) = bond_of(s) else { continue };
        let (way, wap) = (t.way_pct[r], t.wap[r]);
        let why = if b.maturity <= date {
            Some("traded on/after maturity")
        } else if !(way > 0.0 && way <= WAY_MAX) {
            Some("WAY missing or outside (0,30]")
        } else if !(wap >= WAP_RANGE.0 && wap <= WAP_RANGE.1) {
            Some("WAP outside [20,200]")
        } else {
            None
        };
        if let Some(why) = why {
            add_removed(&mut p.removed, why);
            continue;
        }
        let Some(ci) = d.curves.at_or_before(date) else {
            add_removed(&mut p.removed, "no curve on or before trade date");
            continue;
        };
        if !fl.build(&b, date) {
            add_removed(&mut p.removed, "unusable schedule");
            continue;
        }
        let (px, md) = fl.price(way);
        let tau = year_fraction(date, b.maturity);
        let zero = d.curves.zero(ci, tau);
        let ttv = t.ttv_lakh[r];
        p.trade.push(r as u32);
        p.date.push(date);
        p.day_idx
            .push(p.calendar.partition_point(|&x| x < date) as u32);
        p.isin.push(isin);
        p.static_idx.push(d.static_of[isin as usize]);
        p.way_pct.push(way);
        p.wap.push(wap);
        p.ttv_lakh.push(ttv);
        p.tau_y.push(tau);
        p.mod_duration.push(md);
        p.accrued.push(fl.accrued);
        p.curve_idx.push(ci as u32);
        p.zero_pct.push(zero);
        p.spread_bp.push((way - zero) * 100.0);
        p.px_err.push(px - wap);
        p.price_ok.push((px - wap).abs() <= PRICE_TOL);
        p.valid.push(ttv > 0.0 && tau > MIN_TAU_Y);
    }
    flag_outliers(d, &mut p);
    p
}

/// Same-day (date, issuer_code, tax_free) groups with ≥ 3 bonds: |s − med| > 5·max(1.4826·MAD, 20).
/// A label-quality flag only (computed from same-day rows; never a feature for that day).
fn flag_outliers(d: &Data, p: &mut Panel) {
    p.outlier = vec![false; p.len()];
    let iss = issuer_ids(d);
    let key = |r: usize| {
        let k = p.static_idx[r] as usize;
        (p.date[r], iss[k], d.statics[k].tax_free)
    };
    let mut idx: Vec<usize> = (0..p.len()).collect();
    idx.sort_unstable_by_key(|&r| (key(r), r));
    let mut buf = Vec::new();
    for g in idx.chunk_by(|&a, &b| key(a) == key(b)) {
        if g.len() < 3 {
            continue;
        }
        buf.clear();
        buf.extend(g.iter().map(|&r| p.spread_bp[r]));
        let med = median(&mut buf);
        buf.clear();
        buf.extend(g.iter().map(|&r| (p.spread_bp[r] - med).abs()));
        let mad = median(&mut buf);
        let thr = 5.0 * (1.4826 * mad).max(20.0);
        for &r in g {
            p.outlier[r] = (p.spread_bp[r] - med).abs() > thr;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn median_even_odd() {
        assert_eq!(median(&mut [3.0, 1.0, 2.0]), 2.0);
        assert_eq!(median(&mut [4.0, 1.0, 2.0, 3.0]), 2.5);
        assert!(median(&mut []).is_nan());
    }

    #[test]
    fn scope_rules() {
        let s = Static {
            isin: "INE001A07AB1".into(),
            coupon_pct: Some(8.0),
            coupon_freq: Some(1),
            face_value: Some(100.0),
            maturity: Some(20_000),
            ..Default::default()
        };
        assert_eq!(isin_out_of_scope("INE001A07AB1", Some(&s)), None);
        assert!(isin_out_of_scope("INE001A01AB1", Some(&s)).is_some());
        assert!(isin_out_of_scope("INE001A07AB1", None).is_some());
        let z = Static {
            coupon_pct: Some(0.0),
            ..s.clone()
        };
        assert!(isin_out_of_scope("INE001A07AB1", Some(&z)).is_some());
        let f = Static {
            face_value: Some(1000.0),
            ..s
        };
        assert!(isin_out_of_scope("INE001A07AB1", Some(&f)).is_some());
    }
}
