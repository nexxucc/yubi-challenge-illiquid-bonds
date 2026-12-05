//! Frozen model C5 (model_spec v2.0): own-bond filter + pooled issuer filter, stacked by
//! liquidity bucket, regime-scaled sigma, then conformal intervals.
//!
//! Four stages: (1) Kalman filters, one task per issuer pool (pools share no state), in parallel;
//! (2) tiers, fallback levels and history, in session order; (3) the residual corrector, a pure
//! function of each row, in parallel; (4) conformal intervals, in session order. Every stage
//! forecasts a session before absorbing it, so no-lookahead holds by construction.

use crate::artifacts::{
    BURNIN_MEDIAN_SPREAD_BP, LIQ_GROUPS, PRIOR_SPREAD_BP, Q_STATIC, RISK_GROUPS,
};
use crate::conformal::{self, Group, Scores, Q};
use crate::date::{self, Day};
use crate::dict::FxMap;
use crate::features::History;
use crate::gbdt::{Ensemble, N_FEATURES};
use crate::io::Data;
use crate::kalman::{Filter, Params, REF_TTV_LAKH};
use crate::panel::{median, Panel, BURN_IN_END, MIN_TAU_Y};
use crate::par;
use crate::tiers::Tiers;
use crate::timing;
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
/// Bucket as the corrector sees it.
const BUCKET_CODE: [f64; 7] = [1.0, 2.0, 3.0, 4.0, 5.0, 0.0, 0.0];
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
    /// CCIL zero rate (percent) at `tau_y` on the curve used for `date`.
    pub zero_pct: f64,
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
    /// Residual correction (bp) included in `spread_bp`; 0 inside the burn-in.
    pub corr_bp: f64,
    /// Corrector inputs (model_spec §9.2); NaN = missing.
    pub features: [f64; N_FEATURES],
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

/// Conformal group (§6.2): coarse liquidity × risk (TF, R12, R3, R4, R5, R0).
fn conformal_group(bucket: usize, tier: i32, tax_free: bool) -> usize {
    let liq = [0, 1, 2, 3, 3, 4, 4][bucket];
    let risk = match tier {
        _ if tax_free => 0,
        1 | 2 => 1,
        3 => 2,
        4 => 3,
        5 => 4,
        _ => 5,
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

/// Daily medians of one fallback segment, oldest first.
#[derive(Debug, Default, Clone)]
struct Level {
    daily: VecDeque<(u32, f64)>,
}

impl Level {
    /// Add the median of session `day`. Call in session order.
    fn push(&mut self, day: u32, med: f64) {
        self.daily.push_back((day, med));
        while self
            .daily
            .front()
            .is_some_and(|&(d, _)| d + FALLBACK_DAYS < day)
        {
            self.daily.pop_front();
        }
    }

    /// Median of the daily medians in sessions [day − FALLBACK_DAYS, day − 1]; `None` if empty.
    fn at(&self, day: u32) -> Option<f64> {
        let mut v: Vec<f64> = self
            .daily
            .iter()
            .filter(|x| x.0 < day && x.0 + FALLBACK_DAYS >= day)
            .map(|x| x.1)
            .collect();
        (!v.is_empty()).then(|| median(&mut v))
    }
}

/// Last day of the burn-in window.
fn burn_end() -> Day {
    let (y, m, d) = BURN_IN_END;
    date::days_from_civil(y, m, d)
}

/// What the filters say about one row before its session is absorbed.
#[derive(Debug, Clone, Copy, Default)]
struct Filtered {
    pooled: Option<(f64, f64)>,
    own: Option<(f64, f64)>,
    /// Sessions since the ISIN's own last usable trade.
    days_since: Option<u32>,
}

/// The work of one issuer pool: indices into the score rows and into the targets, in session order.
#[derive(Debug, Default)]
struct Pool {
    rows: Vec<usize>,
    targets: Vec<usize>,
}

/// Run the pooled filter of one issuer and the own filters of its bonds over all their sessions.
/// Returns the forecasts for `pool.rows` and for `pool.targets`, in the same order.
fn filter_pool(
    p: &Panel,
    rows: &[usize],
    targets: &[Target],
    tday: &[u32],
    pool: &Pool,
) -> (Vec<Filtered>, Vec<Filtered>) {
    let mut issuer = Filter::default();
    // Per ISIN: own filter and the session of its last usable trade.
    let mut bonds: FxMap<u32, (Filter, Option<u32>)> = FxMap::default();
    let mut ph = Vec::new();
    let predict = |issuer: &Filter,
                   bonds: &FxMap<u32, (Filter, Option<u32>)>,
                   isin: u32,
                   tau_y: f64,
                   day: u32| {
        let bond = bonds.get(&isin);
        Filtered {
            pooled: issuer.predict(&POOL, isin, tau_y, day),
            own: bond.and_then(|b| b.0.predict(&OWN, isin, tau_y, day)),
            days_since: bond.and_then(|b| b.1).map(|l| day.saturating_sub(l)),
        }
    };
    let mut for_rows = Vec::with_capacity(pool.rows.len());
    let mut for_targets = Vec::with_capacity(pool.targets.len());
    let (mut r, mut t) = (0, 0);
    loop {
        let row_day = pool.rows.get(r).map(|&i| p.day_idx[rows[i]]);
        let target_day = pool.targets.get(t).map(|&i| tday[i]);
        let Some(day) = row_day.into_iter().chain(target_day).min() else {
            break;
        };
        while pool.targets.get(t).is_some_and(|&i| tday[i] == day) {
            let tg = &targets[pool.targets[t]];
            for_targets.push(predict(&issuer, &bonds, tg.isin, tg.tau_y, day));
            t += 1;
        }
        let start = r;
        while pool.rows.get(r).is_some_and(|&i| p.day_idx[rows[i]] == day) {
            let k = rows[pool.rows[r]];
            for_rows.push(predict(&issuer, &bonds, p.isin[k], p.tau_y[k], day));
            r += 1;
        }
        let today = &pool.rows[start..r];
        if today.is_empty() {
            continue;
        }
        if issuer.has_state() {
            issuer.advance(&POOL, day);
            for &i in today {
                issuer.add_bond(&POOL, p.isin[rows[i]]);
            }
        }
        for &i in today {
            let k = rows[i];
            if !p.outlier[k] {
                issuer.update(
                    &POOL,
                    p.isin[k],
                    p.tau_y[k],
                    p.ttv_lakh[k],
                    p.spread_bp[k],
                    day,
                    &mut ph,
                );
            }
        }
        for &i in today {
            let k = rows[i];
            let (own, last_use) = bonds.entry(p.isin[k]).or_default();
            own.advance(&OWN, day);
            if p.outlier[k] {
                continue;
            }
            own.update(
                &OWN,
                p.isin[k],
                p.tau_y[k],
                p.ttv_lakh[k],
                p.spread_bp[k],
                day,
                &mut ph,
            );
            *last_use = Some(day);
        }
    }
    (for_rows, for_targets)
}

/// Cross-sectional state accumulated from sessions already processed.
struct State {
    levels: Vec<Level>,
    history: History,
}

struct Point {
    spread: f64,
    sigma: f64,
    bucket: usize,
    days_since: Option<u32>,
    tier: i32,
    /// The two filters' forecasts (after the §4.3 fallback) and the own-filter weight used.
    pool: (f64, f64),
    own: (f64, f64),
    w: f64,
}

impl State {
    fn point(&self, d: &Data, f: &Filtered, t: &Target, day: u32, tier: i32) -> Point {
        let s = &d.statics[t.static_idx as usize];
        let days_since = f.days_since;
        let mut bucket = gap_bucket(days_since);
        let ref_var = |p: &Params| p.obs_var(REF_TTV_LAKH);
        if f.pooled.is_none() {
            bucket = COLD_ISSUER;
        }
        let fallback = || {
            let key = fallback_key(tier, s.tax_free, t.tau_y);
            let lvl = self.levels[key].at(day).unwrap_or(if t.date > burn_end() {
                BURNIN_MEDIAN_SPREAD_BP
            } else {
                PRIOR_SPREAD_BP
            });
            (lvl, COLD_SIGMA_BP)
        };
        let pool = f
            .pooled
            .map_or_else(fallback, |(m, v)| (m, (v + ref_var(&POOL)).sqrt()));
        let w = if f.own.is_some() {
            OWN_WEIGHT[bucket]
        } else {
            0.0
        };
        let own = f
            .own
            .map_or_else(fallback, |(m, v)| (m, (v + ref_var(&OWN)).sqrt()));
        let (mut spread, mut sigma) = pool;
        if w > 0.0 {
            spread = w * own.0 + (1.0 - w) * spread;
            sigma = w * own.1 + (1.0 - w) * sigma;
        }
        Point {
            spread,
            sigma,
            bucket,
            days_since,
            tier,
            pool,
            own,
            w,
        }
    }

    /// §9.2 corrector inputs.
    fn features(
        &self,
        d: &Data,
        t: &Target,
        pt: &Point,
        day: u32,
        issuer: u32,
    ) -> [f64; N_FEATURES] {
        let s = &d.statics[t.static_idx as usize];
        let h = self.history.recent(day, t.isin, issuer);
        // Same floating-point route as the reference: blend in yield bp, then subtract.
        let z = t.zero_pct * 100.0;
        let gap = match pt.days_since {
            Some(g) if pt.bucket < COLD => f64::from(g),
            _ => f64::NAN,
        };
        [
            gap,
            t.tau_y,
            s.coupon_pct.unwrap_or(f64::NAN),
            f64::from(pt.tier),
            f64::from(u8::from(s.tax_free)),
            pt.w,
            pt.sigma,
            (pt.own.1 / pt.pool.1).ln(),
            (z + pt.own.0) - (z + pt.pool.0),
            blended_yield_bp(t.zero_pct, pt) - z,
            h.r1,
            h.r2,
            z - h.last_zref_bp,
            h.issuer_r,
            h.issuer_age,
            h.issuer_n5,
            h.market_r1,
            h.market_r5,
            BUCKET_CODE[pt.bucket],
        ]
    }
}

/// The uncorrected forecast as a yield in bp (§4.4).
fn blended_yield_bp(zero_pct: f64, pt: &Point) -> f64 {
    let z = zero_pct * 100.0;
    let y_pool = z + pt.pool.0;
    if pt.w > 0.0 {
        pt.w * (z + pt.own.0) + (1.0 - pt.w) * y_pool
    } else {
        y_pool
    }
}

/// Value every target. Output is in input order.
pub fn value(d: &Data, p: &Panel, targets: &[Target]) -> Vec<Valuation> {
    value_with_threads(d, p, targets, par::threads())
}

/// One row after stage 2: its point forecast and corrector inputs.
struct Prepared {
    pt: Point,
    x: [f64; N_FEATURES],
    date: Day,
}

/// `value` on a chosen number of threads; the result is the same for every choice.
pub fn value_with_threads(
    d: &Data,
    p: &Panel,
    targets: &[Target],
    threads: usize,
) -> Vec<Valuation> {
    let clock = std::time::Instant::now();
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

    let tday: Vec<u32> = targets
        .iter()
        .map(|t| day_index(&p.calendar, t.date))
        .collect();
    let mut order: Vec<usize> = (0..targets.len()).collect();
    order.sort_by_key(|&i| tday[i]);
    let last_target = order.last().map_or(0, |&i| tday[i]);

    // Model rows: valid & price_ok, already in (date, isin name) order, up to the last target.
    let rows: Vec<usize> = (0..p.len())
        .filter(|&r| p.valid[r] && p.price_ok[r] && p.day_idx[r] <= last_target)
        .collect();

    // 1. Filters, one task per pool.
    let mut pools: Vec<Pool> = Vec::new();
    pools.resize_with(keys.len(), Pool::default);
    for (i, &r) in rows.iter().enumerate() {
        pools[pool_id[p.static_idx[r] as usize] as usize]
            .rows
            .push(i);
    }
    for &i in &order {
        pools[pool_id[targets[i].static_idx as usize] as usize]
            .targets
            .push(i);
    }
    // Largest pools first, so the longest task does not start last.
    pools.sort_by_key(|x| std::cmp::Reverse(x.rows.len()));
    let filtered = par::map(&pools, threads, |pool| {
        filter_pool(p, &rows, targets, &tday, pool)
    });
    let mut row_f = vec![Filtered::default(); rows.len()];
    let mut target_f = vec![Filtered::default(); targets.len()];
    for (pool, (for_rows, for_targets)) in pools.iter().zip(filtered) {
        for (&i, f) in pool.rows.iter().zip(for_rows) {
            row_f[i] = f;
        }
        for (&i, f) in pool.targets.iter().zip(for_targets) {
            target_f[i] = f;
        }
    }

    // 2. Tiers, fallback levels and history, session by session.
    let mut days: Vec<u32> = rows
        .iter()
        .map(|&r| p.day_idx[r])
        .chain(tday.iter().copied())
        .collect();
    days.sort_unstable();
    days.dedup();

    let mut tiers = Tiers::new(codes.len());
    let mut st = State {
        levels: vec![Level::default(); 35],
        history: History::new(d.isins.len(), codes.len()),
    };
    // Prepared rows in session order: each session's targets, then its score rows.
    let mut prepared: Vec<Prepared> = Vec::with_capacity(rows.len() + targets.len());
    // Per session: (day, number of targets, number of score rows).
    let mut sessions = Vec::with_capacity(days.len());
    let (mut next_row, mut next_t) = (0, 0);
    let mut residuals = Vec::new();
    for day in days {
        if day > last_target {
            break;
        }
        let start = next_row;
        while next_row < rows.len() && p.day_idx[rows[next_row]] == day {
            next_row += 1;
        }
        let today = &rows[start..next_row];
        tiers.rank(day);

        let first_t = next_t;
        while next_t < order.len() && tday[order[next_t]] == day {
            let i = order[next_t];
            next_t += 1;
            let t = &targets[i];
            let k = t.static_idx as usize;
            let pt = st.point(d, &target_f[i], t, day, tiers.get(issuer[k]));
            let x = st.features(d, t, &pt, day, issuer[k]);
            prepared.push(Prepared {
                pt,
                x,
                date: t.date,
            });
        }
        residuals.clear();
        for (j, &r) in today.iter().enumerate() {
            let t = Target {
                date: p.date[r],
                isin: p.isin[r],
                static_idx: p.static_idx[r],
                tau_y: p.tau_y[r],
                zero_pct: p.zero_pct[r],
            };
            let k = t.static_idx as usize;
            let pt = st.point(d, &row_f[start + j], &t, day, tiers.get(issuer[k]));
            let x = st.features(d, &t, &pt, day, issuer[k]);
            // History keeps the uncorrected residual; scores use the corrected forecast.
            let residual = p.way_pct[r] * 100.0 - blended_yield_bp(p.zero_pct[r], &pt);
            residuals.push((p.isin[r], issuer[k], residual, p.zero_pct[r]));
            prepared.push(Prepared {
                pt,
                x,
                date: t.date,
            });
        }
        sessions.push((day, next_t - first_t, today.len()));

        // Absorb the session.
        for &(isin, iss, res, zero) in &residuals {
            st.history.add(day, isin, iss, res, zero * 100.0);
        }
        let mut lv: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
        for &r in today {
            if p.outlier[r] {
                continue;
            }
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

    // 3. §9.3 correction (0 for dates inside the burn-in).
    // Compiled in and covered by a test, so this cannot depend on the input.
    let corrector = Ensemble::embedded().expect("compiled-in corrector model");
    let chunks: Vec<&[Prepared]> = prepared.chunks(512).collect();
    let corr: Vec<f64> = par::map(&chunks, threads, |c| {
        c.iter()
            .map(|r| {
                if r.date > burn_end() {
                    corrector.predict(&r.x)
                } else {
                    0.0
                }
            })
            .collect::<Vec<f64>>()
    })
    .concat();

    let clock = timing::lap("filter", clock);

    // 4. Conformal intervals, session by session.
    let blank = Valuation {
        spread_bp: 0.0,
        sigma_bp: 1.0,
        q: [1.0; 2],
        unbounded: true,
        bucket: COLD_ISSUER,
        days_since: None,
        tier: 0,
        corr_bp: 0.0,
        features: [f64::NAN; N_FEATURES],
    };
    let mut out = vec![blank; targets.len()];
    let mut groups = vec![Group::default(); GROUPS];
    // Scores with the final sigma (calibration) and with the blend sigma (regime).
    let mut pooled = Scores::default();
    let mut raw = Scores::default();
    let mut buf = Vec::new();
    // Per group: (blend-sigma score, final-sigma score) of today's rows.
    let mut todays: Vec<Vec<(f64, f64)>> = vec![Vec::new(); GROUPS];
    let mut finals = Vec::new();
    let mut ready = prepared.iter().zip(corr);
    let (mut next_row, mut next_t) = (0, 0);
    for (day, n_targets, n_rows) in sessions {
        let mut qs: [Option<Q>; GROUPS] = [None; GROUPS];
        let m = conformal::regime(&raw, day, &mut buf);

        // Requests of this day.
        for (&i, (r, corr)) in order[next_t..next_t + n_targets].iter().zip(ready.by_ref()) {
            let t = &targets[i];
            let g = conformal_group(
                r.pt.bucket,
                r.pt.tier,
                d.statics[t.static_idx as usize].tax_free,
            );
            let q = if t.tau_y <= MIN_TAU_Y {
                conformal::pooled_only(&pooled, day, Q_STATIC[g], &mut buf)
            } else {
                *qs[g]
                    .get_or_insert_with(|| groups[g].quantiles(&pooled, day, Q_STATIC[g], &mut buf))
            };
            out[i] = Valuation {
                spread_bp: r.pt.spread + corr,
                corr_bp: corr,
                features: r.x,
                sigma_bp: r.pt.sigma * m,
                q: q.q,
                unbounded: q.unbounded,
                bucket: r.pt.bucket,
                days_since: r.pt.days_since,
                tier: r.pt.tier,
            };
        }
        next_t += n_targets;

        // Calibration scores of this day's trades (predicted from earlier days only).
        todays.iter_mut().for_each(Vec::clear);
        for (&k, (r, corr)) in rows[next_row..next_row + n_rows].iter().zip(ready.by_ref()) {
            let tax_free = d.statics[p.static_idx[k] as usize].tax_free;
            let g = conformal_group(r.pt.bucket, r.pt.tier, tax_free);
            let err = (p.spread_bp[k] - (r.pt.spread + corr)).abs();
            todays[g].push((err / r.pt.sigma, err / (r.pt.sigma * m)));
        }
        next_row += n_rows;
        for (g, v) in todays.iter().enumerate() {
            if v.is_empty() {
                continue;
            }
            let q = *qs[g]
                .get_or_insert_with(|| groups[g].quantiles(&pooled, day, Q_STATIC[g], &mut buf));
            finals.clear();
            finals.extend(v.iter().map(|x| x.1));
            groups[g].adapt(&q, &finals);
        }
        // Appended only after every group of the day has its quantile.
        for (g, v) in todays.iter().enumerate() {
            for &(blend, s) in v {
                groups[g].scores.push(day, s);
                pooled.push(day, s);
                raw.push(day, blend);
            }
        }
    }
    timing::lap("calibration", clock);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fallback_level_expires() {
        let mut l = Level::default();
        l.push(10, 100.0);
        l.push(15, 200.0);
        assert_eq!(l.at(10), None);
        assert_eq!(l.at(16), Some(150.0));
        assert_eq!(l.at(10 + FALLBACK_DAYS), Some(150.0));
        assert_eq!(l.at(11 + FALLBACK_DAYS), Some(200.0));
        assert_eq!(l.at(16 + FALLBACK_DAYS), None);
    }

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
        assert_eq!(conformal_group(4, 5, false), 3 * 6 + 4);
        assert_eq!(conformal_group(6, 2, true), 4 * 6);
        assert_eq!(conformal_group(0, 0, false), 5);
        assert_eq!(conformal_group(0, 3, false), 2);
        assert_eq!(conformal_group(0, 4, false), 3);
    }
}
