//! Mondrian conformal with adaptive level (ACI) and a pooled volatility-regime multiplier.
//! model_spec §3 (fallback order) and §6 (C3). Port of `research/model/combo.py` and `calib.aci`.

use crate::panel::median;

pub const WINDOW: u32 = 500;
pub const MIN_N: usize = 50;
pub const GAMMA: f64 = 0.01;
/// Target miss rates: 1 pp / 0.5 pp above nominal (written as `research/model/combo.py` computes them).
pub const ALPHAS: [f64; 2] = [0.10 - 0.01, 0.05 - 0.01 / 2.0];
const REGIME_SHORT: u32 = 10;
const REGIME_CLIP: (f64, f64) = (0.7, 2.0);

/// Past scores in non-decreasing day order.
#[derive(Debug, Default, Clone)]
pub struct Scores {
    day: Vec<u32>,
    score: Vec<f64>,
}

impl Scores {
    pub fn push(&mut self, day: u32, s: f64) {
        if s.is_finite() {
            self.day.push(day);
            self.score.push(s);
        }
    }
    /// Scores dated in [day − len, day − 1].
    fn window(&self, day: u32, len: u32) -> &[f64] {
        let lo = self.day.partition_point(|&d| d < day.saturating_sub(len));
        let hi = self.day.partition_point(|&d| d < day);
        &self.score[lo..hi]
    }
}

/// §6.1: median raw score of the last 10 days over that of the last 500, clipped.
pub fn regime(raw: &Scores, day: u32, buf: &mut Vec<f64>) -> f64 {
    let (short, long) = (raw.window(day, REGIME_SHORT), raw.window(day, WINDOW));
    if short.len() < MIN_N || long.len() < MIN_N {
        return 1.0;
    }
    let mut med = |w: &[f64]| {
        buf.clear();
        buf.extend_from_slice(w);
        median(buf)
    };
    let m = med(short) / med(long);
    if m.is_nan() {
        1.0
    } else {
        m.clamp(REGIME_CLIP.0, REGIME_CLIP.1)
    }
}

/// The ceil((n+1)·level)-th smallest score (at least the 1st); `None` if that exceeds n.
fn quantile(buf: &mut [f64], level: f64) -> Option<f64> {
    let n = buf.len();
    let k = ((n as f64 + 1.0) * level).ceil().max(1.0) as usize;
    if k > n {
        return None;
    }
    Some(*buf.select_nth_unstable_by(k - 1, f64::total_cmp).1)
}

/// Like `quantile`, with the rank clamped to [1, n]. `buf` must not be empty.
fn clamped_quantile(buf: &mut [f64], level: f64) -> f64 {
    let n = buf.len();
    let k = (((n as f64 + 1.0) * level).ceil() as usize).clamp(1, n);
    *buf.select_nth_unstable_by(k - 1, f64::total_cmp).1
}

/// Plain windowed quantile (§3 steps 2 and 3); `None` below `MIN_N` scores.
fn plain(w: &[f64], i: usize, buf: &mut Vec<f64>) -> Option<f64> {
    if w.len() < MIN_N {
        return None;
    }
    buf.clear();
    buf.extend_from_slice(w);
    quantile(buf, 1.0 - ALPHAS[i])
}

/// Quantiles for one group on one day.
#[derive(Debug, Clone, Copy)]
pub struct Q {
    /// [q90, q95] with q95 ≥ q90.
    pub q: [f64; 2],
    /// True when a static artifact quantile had to be used (§3 step 4).
    pub unbounded: bool,
    /// ACI quantiles before the monotone raise; `None` while the group window is still below `MIN_N` (warm-up).
    adaptive: [Option<f64>; 2],
}

fn finish(chosen: [Option<f64>; 2], fixed: [f64; 2], adaptive: [Option<f64>; 2]) -> Q {
    let q90 = chosen[0].unwrap_or(fixed[0]);
    let q95 = chosen[1].unwrap_or(fixed[1]);
    Q {
        q: [q90, q95.max(q90)],
        unbounded: chosen.iter().any(Option::is_none),
        adaptive,
    }
}

/// Pooled-window quantiles, else static: used for NEAR_MATURITY rows.
pub fn pooled_only(pooled: &Scores, day: u32, fixed: [f64; 2], buf: &mut Vec<f64>) -> Q {
    let w = pooled.window(day, WINDOW);
    let chosen = [plain(w, 0, buf), plain(w, 1, buf)];
    finish(chosen, fixed, [None; 2])
}

/// Adaptive miss-rate levels of one Mondrian group.
#[derive(Debug, Clone)]
pub struct Group {
    pub scores: Scores,
    alpha: [f64; 2],
}

impl Default for Group {
    fn default() -> Self {
        Group {
            scores: Scores::default(),
            alpha: ALPHAS,
        }
    }
}

impl Group {
    /// Quantiles for `day`, from scores dated before `day` only. `fixed` is the static fallback.
    pub fn quantiles(&self, pooled: &Scores, day: u32, fixed: [f64; 2], buf: &mut Vec<f64>) -> Q {
        let w = self.scores.window(day, WINDOW);
        let mut adaptive = [None; 2];
        let mut chosen = [None; 2];
        for i in 0..2 {
            if w.len() >= MIN_N {
                // An adapted level beyond the window is clamped to its largest score (§6.2), so
                // the quantile that adapts alpha is always the finite one that is shipped.
                let level = (1.0 - self.alpha[i]).clamp(0.0, 1.0);
                buf.clear();
                buf.extend_from_slice(w);
                adaptive[i] = Some(clamped_quantile(buf, level));
                chosen[i] = adaptive[i];
            } else {
                chosen[i] = plain(pooled.window(day, WINDOW), i, buf);
            }
        }
        finish(chosen, fixed, adaptive)
    }

    /// ACI step after the day's outcomes are known, against the quantile that was shipped.
    pub fn adapt(&mut self, q: &Q, todays: &[f64]) {
        if todays.is_empty() {
            return;
        }
        for i in 0..2 {
            // Past warm-up only. The reference is the quantile as shipped, so q95 raised to
            // q90 also counts as covering what it covers.
            if q.adaptive[i].is_some() {
                let qq = q.q[i];
                let err = todays.iter().filter(|&&s| s > qq).count() as f64 / todays.len() as f64;
                self.alpha[i] += GAMMA * (ALPHAS[i] - err);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finite_sample_quantile_window_and_static_fallback() {
        let mut g = Group::default();
        let mut pooled = Scores::default();
        let mut buf = Vec::new();
        let fixed = [7.0, 9.0];
        let q = g.quantiles(&pooled, 10, fixed, &mut buf);
        assert!(q.unbounded);
        assert_eq!(q.q, fixed);
        for i in 1..=99 {
            g.scores.push(5, f64::from(i));
            pooled.push(5, f64::from(i));
        }
        let q = g.quantiles(&pooled, 10, fixed, &mut buf);
        assert_eq!(q.q, [91.0, 96.0]);
        assert!(!q.unbounded);
        // A thin group falls back to the pooled window without being UNBOUNDED.
        let thin = Group::default().quantiles(&pooled, 10, fixed, &mut buf);
        assert!(!thin.unbounded);
        assert_eq!(thin.q, [91.0, 96.0]);
        // Same-day scores are not visible, and old ones fall out of the window.
        assert!(g.quantiles(&pooled, 5, fixed, &mut buf).unbounded);
        assert!(
            g.quantiles(&pooled, 5 + WINDOW + 1, fixed, &mut buf)
                .unbounded
        );
        g.adapt(&q, &[1000.0]);
        assert!(g.quantiles(&pooled, 10, fixed, &mut buf).q[0] >= 91.0);
    }

    #[test]
    fn alpha_goes_through_zero_and_back() {
        // Twin of research/model/test_calib.py: 1000 scores 0..999, then 14 days with one
        // ever-larger miss, then 56 days with one small score.
        let mut g = Group::default();
        let pooled = Scores::default();
        let mut buf = Vec::new();
        for i in 0..1000 {
            g.scores.push(0, f64::from(i));
        }
        let (mut alpha, mut q90) = (Vec::new(), Vec::new());
        for day in 1..=70 {
            let q = g.quantiles(&pooled, day, [1.0, 1.0], &mut buf);
            let score = if day <= 14 { 1e9 + f64::from(day) } else { 0.5 };
            g.adapt(&q, &[score]);
            g.scores.push(day, score);
            alpha.push(g.alpha[0]);
            q90.push(q.q[0]);
            assert!(!q.unbounded && q.q.iter().all(|v| v.is_finite()));
        }
        // alpha < 0: the largest score in the window, not infinity.
        assert_eq!(q90[10], 1e9 + 10.0);
        let want = [
            (9, 0.0081),
            (10, -0.001),
            (11, -0.0101),
            (14, -0.0374),
            (55, -0.0005),
            (56, 0.0004),
            (70, 0.013),
        ];
        for (day, a) in want {
            assert!(
                (alpha[day - 1] - a).abs() < 1e-12,
                "day {day}: {}",
                alpha[day - 1]
            );
        }
    }

    #[test]
    fn alpha_follows_the_shipped_quantile_when_q95_is_raised() {
        let mut g = Group::default();
        let pooled = Scores::default();
        let mut buf = Vec::new();
        for i in 0..1000 {
            g.scores.push(0, f64::from(i));
        }
        for (day, score) in [(1, 950.0), (2, 950.0), (3, 950.0), (4, 950.0), (5, 952.0)] {
            let q = g.quantiles(&pooled, day, [1.0, 1.0], &mut buf);
            g.adapt(&q, &[score]);
            g.scores.push(day, score);
        }
        let q = g.quantiles(&pooled, 6, [1.0, 1.0], &mut buf);
        assert_eq!(q.adaptive, [Some(956.0), Some(953.0)]);
        assert_eq!(q.q, [956.0, 956.0]);
        let before = g.alpha[1];
        g.adapt(&q, &[954.0]); // above the unraised q95, inside the shipped one
        assert!((g.alpha[1] - before - GAMMA * ALPHAS[1]).abs() < 1e-15);
    }

    #[test]
    fn regime_needs_data_and_is_clipped() {
        let mut raw = Scores::default();
        let mut buf = Vec::new();
        assert_eq!(regime(&raw, 100, &mut buf), 1.0);
        for _ in 0..200 {
            raw.push(1, 1.0);
        }
        for _ in 0..60 {
            raw.push(95, 10.0);
        }
        assert_eq!(regime(&raw, 100, &mut buf), 2.0);
    }
}
