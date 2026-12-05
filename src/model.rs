//! Frozen model C3 (model_spec v1.5): own-bond filter + pooled issuer filter, stacked by
//! liquidity bucket, regime-scaled sigma, then conformal intervals. One pass over trading days: for each day, predict from state built on
//! earlier days only, then absorb that day's rows. No-lookahead holds by construction.

use crate::artifacts::{
    BURNIN_MEDIAN_SPREAD_BP, LIQ_GROUPS, PRIOR_SPREAD_BP, Q_STATIC, RISK_GROUPS,
};
use crate::conformal::{self, Group, Scores, Q};
use crate::date::{self, Day};
use crate::io::Data;
use crate::kalman::{Filter, Params, REF_TTV_LAKH};
use crate::panel::{median, Panel, BURN_IN_END, MIN_TAU_Y};
use crate::tiers::Tiers;
use std::collections::{BTreeMap, VecDeque};

/// Own-bond filter (pooling key = ISIN). Source: `c3_params.json` (`own`).
pub const OWN: Params = Params {
    q_u: 31.51773878377581,
    q_v: 0.5860047301662465,
    r_a: 10.907663432979685,
    r_b: 263.1539583233475,
    p0_u: 2500.0,
    p0_v: 1331.8054580636203,
    huber_c: 3.0,
    q_w: 0.0,
    p0_w: 0.0,
};
/// Pooled issuer filter with tenor slope. Source: `c3_params.json` (`pool`).
pub const POOL: Params = Params {
    q_u: 24.880314665274167,
    q_v: 0.6440404111313623,
    r_a: 15.723128231091444,
    r_b: 337.8305800958804,
    p0_u: 2500.0,
    p0_v: 395.5943673329684,
    huber_c: 3.0,
    q_w: 1.0005089988608253,
    p0_w: 1498.4917463718448,
};

pub const BUCKETS: [&str; 7] = [
    "g1",
    "g2-5",
    "g6-20",
    "g21-60",
    "g61+",
    "cold",
    "cold_issuer",
];
/// Weight of the own-bond filter per bucket (fit on 2023). Source: `c3_params.json`.
pub const OWN_WEIGHT: [f64; 7] = [0.7, 0.4, 0.4, 0.3, 0.3, 0.0, 0.0];
const COLD: usize = 5;
const COLD_ISSUER: usize = 6;
const COLD_SIGMA_BP: f64 = 80.0;
const GROUPS: usize = LIQ_GROUPS * RISK_GROUPS;
const FALLBACK_DAYS: u32 = 20;
const TENOR_EDGES: [f64; 4] = [1.0, 3.0, 5.0, 10.0];

/// A row to value: `day` = number of trading days before the valuation date.
#[derive(Debug, Clone, Copy)]
pub struct Target {
    pub date: Day,
    pub isin: u32,
    pub static_idx: u32,
    pub tau_y: f64,
}

#[derive(Debug, Clone, Copy)]
pub struct Valuation {
    pub spread_bp: f64,
    pub sigma_bp: f64,
    pub q: [f64; 2],
    pub unbounded: bool,
    pub bucket: usize,
    /// Trading days since the ISIN's own last usable trade.
    pub days_since: Option<u32>,
    pub tier: i32,
}

/// Position of `t` on the trading-day axis: the number of sessions in the input before `t`.
/// Counting only past sessions keeps the value unchanged when later data is appended (I9);
/// far beyond the last session, gaps therefore stop growing.
pub fn day_index(calendar: &[Day], t: Day) -> u32 {
    calendar.partition_point(|&d| d < t) as u32
}

fn gap_bucket(gap: Option<u32>) -> usize {
    match gap {
        Some(1) => 0,
        Some(2..=5) => 1,
        Some(6..=20) => 2,
        Some(21..=60) => 3,
        Some(g) if g > 60 => 4,
        _ => COLD,
    }
}

/// Conformal group (§6.2): coarse liquidity × risk (TF, R12, R34, R5, R0).
fn conformal_group(bucket: usize, tier: i32, tax_free: bool) -> usize {
    let liq = [0, 1, 2, 3, 3, 4, 4][bucket];
    let risk = match tier {
        _ if tax_free => 0,
        1 | 2 => 1,
        3 | 4 => 2,
        5 => 3,
        _ => 4,
    };
    liq * RISK_GROUPS + risk
}

/// Segment (tier, or 5+1 for tax-free) × tenor bucket.
fn fallback_key(tier: i32, tax_free: bool, tau: f64) -> usize {
    let seg = if tax_free {
        6
    } else {
        tier.clamp(0, 5) as usize
    };
    seg * 5 + TENOR_EDGES.iter().filter(|&&e| tau >= e).count()
}

/// Trailing daily medians of one fallback segment.
#[derive(Debug, Default, Clone)]
struct Level {
    daily: VecDeque<(u32, f64)>,
    level: Option<f64>,
}

impl Level {
    fn push(&mut self, day: u32, med: f64) {
        self.daily.push_back((day, med));
        while self
            .daily
            .front()
            .is_some_and(|&(d, _)| d + FALLBACK_DAYS <= day)
        {
            self.daily.pop_front();
        }
        let mut v: Vec<f64> = self.daily.iter().map(|x| x.1).collect();
        self.level = Some(median(&mut v));
    }
}

/// Last day of the burn-in window.
fn burn_end() -> Day {
    let (y, m, d) = BURN_IN_END;
    date::days_from_civil(y, m, d)
}

/// Everything accumulated from days already processed.
struct State {
    own: Vec<Filter>,
    pool: Vec<Filter>,
    last_use: Vec<Option<u32>>,
    levels: Vec<Level>,
    groups: Vec<Group>,
    /// Scores with the final sigma (calibration) and with the blend sigma (regime).
    pooled: Scores,
    raw: Scores,
}

struct Point {
    spread: f64,
    sigma: f64,
    bucket: usize,
    days_since: Option<u32>,
    tier: i32,
}

impl State {
    fn point(&self, d: &Data, pool_id: &[u32], t: &Target, day: u32, tier: i32) -> Point {
        let s = &d.statics[t.static_idx as usize];
        let days_since = self.last_use[t.isin as usize].map(|l| day.saturating_sub(l));
        let mut bucket = gap_bucket(days_since);
        let ref_var = |p: &Params| p.obs_var(REF_TTV_LAKH);
        let pooled =
            self.pool[pool_id[t.static_idx as usize] as usize].predict(&POOL, t.isin, t.tau_y, day);
        let (mut spread, mut sigma) = match pooled {
            Some((m, v)) => (m, (v + ref_var(&POOL)).sqrt()),
            None => {
                bucket = COLD_ISSUER;
                let key = fallback_key(tier, s.tax_free, t.tau_y);
                let lvl = self.levels[key].level.unwrap_or(if t.date > burn_end() {
                    BURNIN_MEDIAN_SPREAD_BP
                } else {
                    PRIOR_SPREAD_BP
                });
                (lvl, COLD_SIGMA_BP)
            }
        };
        let w = OWN_WEIGHT[bucket];
        if w > 0.0 {
            if let Some((m, v)) = self.own[t.isin as usize].predict(&OWN, t.isin, t.tau_y, day) {
                spread = w * m + (1.0 - w) * spread;
                sigma = w * (v + ref_var(&OWN)).sqrt() + (1.0 - w) * sigma;
            }
        }
        Point {
            spread,
            sigma,
            bucket,
            days_since,
            tier,
        }
    }
}

/// Value every target. Output is in input order.
pub fn value(d: &Data, p: &Panel, targets: &[Target]) -> Vec<Valuation> {
    // Pooling key id per static row: issuer code × tax-free.
    let mut keys: BTreeMap<(&str, bool), u32> = BTreeMap::new();
    let pool_id: Vec<u32> = d
        .statics
        .iter()
        .map(|s| {
            let next = keys.len() as u32;
            *keys.entry((s.issuer_code(), s.tax_free)).or_insert(next)
        })
        .collect();

    // Issuer ids in issuer-code order (tier ties break by code).
    let mut codes: BTreeMap<&str, u32> = d.statics.iter().map(|s| (s.issuer_code(), 0)).collect();
    for (i, id) in codes.values_mut().enumerate() {
        *id = i as u32;
    }
    let issuer: Vec<u32> = d.statics.iter().map(|s| codes[s.issuer_code()]).collect();
    let mut tiers = Tiers::new(codes.len());

    let tday: Vec<u32> = targets
        .iter()
        .map(|t| day_index(&p.calendar, t.date))
        .collect();
    let mut order: Vec<usize> = (0..targets.len()).collect();
    order.sort_by_key(|&i| tday[i]);

    // Model rows: valid & price_ok, already in (date, isin name) order.
    let rows: Vec<usize> = (0..p.len())
        .filter(|&r| p.valid[r] && p.price_ok[r])
        .collect();

    let mut st = State {
        own: vec![Filter::default(); d.isins.len()],
        pool: vec![Filter::default(); keys.len()],
        last_use: vec![None; d.isins.len()],
        levels: vec![Level::default(); 35],
        groups: vec![Group::default(); GROUPS],
        pooled: Scores::default(),
        raw: Scores::default(),
    };
    let blank = Valuation {
        spread_bp: 0.0,
        sigma_bp: 1.0,
        q: [1.0; 2],
        unbounded: true,
        bucket: COLD_ISSUER,
        days_since: None,
        tier: 0,
    };
    let mut out = vec![blank; targets.len()];

    let mut days: Vec<u32> = rows
        .iter()
        .map(|&r| p.day_idx[r])
        .chain(tday.iter().copied())
        .collect();
    days.sort_unstable();
    days.dedup();
    let last_target = order.last().map_or(0, |&i| tday[i]);

    let (mut next_row, mut next_t) = (0, 0);
    let (mut buf, mut ph) = (Vec::new(), Vec::new());
    // Per group: (blend-sigma score, final-sigma score) of today's rows.
    let mut todays: Vec<Vec<(f64, f64)>> = vec![Vec::new(); GROUPS];
    let mut finals = Vec::new();
    for day in days {
        if day > last_target {
            break;
        }
        let start = next_row;
        while next_row < rows.len() && p.day_idx[rows[next_row]] == day {
            next_row += 1;
        }
        let today = &rows[start..next_row];
        let mut qs: [Option<Q>; GROUPS] = [None; GROUPS];
        tiers.rank(day);
        let m = conformal::regime(&st.raw, day, &mut buf);

        // 1. Requests of this day.
        while next_t < order.len() && tday[order[next_t]] == day {
            let i = order[next_t];
            next_t += 1;
            let t = &targets[i];
            let k = t.static_idx as usize;
            let pt = st.point(d, &pool_id, t, day, tiers.get(issuer[k]));
            let g = conformal_group(pt.bucket, pt.tier, d.statics[k].tax_free);
            let q = if t.tau_y <= MIN_TAU_Y {
                conformal::pooled_only(&st.pooled, day, Q_STATIC[g], &mut buf)
            } else {
                *qs[g].get_or_insert_with(|| {
                    st.groups[g].quantiles(&st.pooled, day, Q_STATIC[g], &mut buf)
                })
            };
            out[i] = Valuation {
                spread_bp: pt.spread,
                sigma_bp: pt.sigma * m,
                q: q.q,
                unbounded: q.unbounded,
                bucket: pt.bucket,
                days_since: pt.days_since,
                tier: pt.tier,
            };
        }

        // 2. Calibration scores of this day's trades (predicted from earlier days only).
        todays.iter_mut().for_each(Vec::clear);
        for &r in today {
            let t = Target {
                date: p.date[r],
                isin: p.isin[r],
                static_idx: p.static_idx[r],
                tau_y: p.tau_y[r],
            };
            let k = t.static_idx as usize;
            let pt = st.point(d, &pool_id, &t, day, tiers.get(issuer[k]));
            let g = conformal_group(pt.bucket, pt.tier, d.statics[k].tax_free);
            let err = (p.spread_bp[r] - pt.spread).abs();
            todays[g].push((err / pt.sigma, err / (pt.sigma * m)));
        }
        for (g, v) in todays.iter().enumerate() {
            if v.is_empty() {
                continue;
            }
            let q = *qs[g].get_or_insert_with(|| {
                st.groups[g].quantiles(&st.pooled, day, Q_STATIC[g], &mut buf)
            });
            finals.clear();
            finals.extend(v.iter().map(|x| x.1));
            st.groups[g].adapt(&q, &finals);
        }
        // Appended only after every group of the day has its quantile.
        for (g, v) in todays.iter().enumerate() {
            for &(raw, s) in v {
                st.groups[g].scores.push(day, s);
                st.pooled.push(day, s);
                st.raw.push(day, raw);
            }
        }

        // 3. Absorb this day's observations.
        let mut by_pool: Vec<(u32, usize)> = today
            .iter()
            .map(|&r| (pool_id[p.static_idx[r] as usize], r))
            .collect();
        by_pool.sort_by_key(|x| x.0); // stable: rows stay in ISIN order within a key
        for g in by_pool.chunk_by(|a, b| a.0 == b.0) {
            let f = &mut st.pool[g[0].0 as usize];
            if f.has_state() {
                f.advance(&POOL, day);
                for &(_, r) in g {
                    f.add_bond(&POOL, p.isin[r]);
                }
            }
            for &(_, r) in g {
                if !p.outlier[r] {
                    f.update(
                        &POOL,
                        p.isin[r],
                        p.tau_y[r],
                        p.ttv_lakh[r],
                        p.spread_bp[r],
                        day,
                        &mut ph,
                    );
                }
            }
        }
        let mut lv: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
        for &r in today {
            let isin = p.isin[r];
            let f = &mut st.own[isin as usize];
            f.advance(&OWN, day);
            if p.outlier[r] {
                continue;
            }
            f.update(
                &OWN,
                isin,
                p.tau_y[r],
                p.ttv_lakh[r],
                p.spread_bp[r],
                day,
                &mut ph,
            );
            st.last_use[isin as usize] = Some(day);
            let k = p.static_idx[r] as usize;
            let tier = tiers.get(issuer[k]);
            if !d.statics[k].tax_free {
                tiers.push(day, issuer[k], p.spread_bp[r]);
            }
            lv.entry(fallback_key(tier, d.statics[k].tax_free, p.tau_y[r]))
                .or_default()
                .push(p.spread_bp[r]);
        }
        for (k, mut v) in lv {
            st.levels[k].push(day, median(&mut v));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn day_axis_and_buckets() {
        let cal = [100, 101, 104];
        assert_eq!(day_index(&cal, 100), 0);
        assert_eq!(day_index(&cal, 103), 2);
        assert_eq!(day_index(&cal, 105), 3);
        assert_eq!(day_index(&cal, 120), 3);
        assert_eq!(day_index(&[], 5), 0);
        assert_eq!(gap_bucket(None), COLD);
        assert_eq!(gap_bucket(Some(5)), 1);
        assert_eq!(gap_bucket(Some(500)), 4);
        assert_eq!(conformal_group(4, 5, false), 3 * 5 + 3);
        assert_eq!(conformal_group(6, 2, true), 4 * 5);
        assert_eq!(conformal_group(0, 0, false), 4);
    }
}
