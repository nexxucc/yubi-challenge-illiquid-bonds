//! Market-implied credit tier ranked at run time (model_spec §4.0). Not a rating.
//! For session `d`: issuers with >= 10 usable non-tax-free rows in sessions [d-250, d-1], sorted by
//! (median spread, issuer code), cut into five equal rank groups (1 = tightest); others are 0.

use crate::panel::median;
use std::collections::VecDeque;

const WINDOW_SESSIONS: u32 = 250;
const MIN_ROWS: usize = 10;
const N_TIERS: usize = 5;

/// Issuer ids must be assigned in issuer-code order, so that ties break by code.
#[derive(Debug, Default)]
pub struct Tiers {
    /// (session, issuer id, spread) in session order.
    rows: VecDeque<(u32, u32, f64)>,
    tier: Vec<i32>,
    spreads: Vec<Vec<f64>>,
}

impl Tiers {
    pub fn new(issuers: usize) -> Self {
        Tiers {
            rows: VecDeque::new(),
            tier: vec![0; issuers],
            spreads: vec![Vec::new(); issuers],
        }
    }

    /// Add a usable non-tax-free row. Call in session order, after `rank` for that session.
    pub fn push(&mut self, day: u32, issuer: u32, spread_bp: f64) {
        self.rows.push_back((day, issuer, spread_bp));
    }

    /// Rank issuers for session `day` from rows of earlier sessions only.
    pub fn rank(&mut self, day: u32) {
        let first = day.saturating_sub(WINDOW_SESSIONS);
        while self.rows.front().is_some_and(|r| r.0 < first) {
            self.rows.pop_front();
        }
        self.spreads.iter_mut().for_each(Vec::clear);
        for &(d, i, s) in &self.rows {
            if d < day {
                self.spreads[i as usize].push(s);
            }
        }
        let mut ranked: Vec<(f64, usize)> = self
            .spreads
            .iter_mut()
            .enumerate()
            .filter(|(_, v)| v.len() >= MIN_ROWS)
            .map(|(i, v)| (median(v), i))
            .collect();
        ranked.sort_unstable_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
        self.tier.fill(0);
        let n = ranked.len();
        for (r, &(_, i)) in ranked.iter().enumerate() {
            self.tier[i] = (r * N_TIERS / n) as i32 + 1;
        }
    }

    pub fn get(&self, issuer: u32) -> i32 {
        self.tier[issuer as usize]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranks_by_trailing_median_before_the_session() {
        let mut t = Tiers::new(6);
        for i in 0..6u32 {
            let rows = if i == 5 { MIN_ROWS - 1 } else { MIN_ROWS };
            for _ in 0..rows {
                t.push(10, i, f64::from(100 - i));
            }
        }
        t.rank(10); // same-session rows are not visible
        assert_eq!(t.get(0), 0);
        t.rank(11);
        assert_eq!([0, 1, 2, 3, 4, 5].map(|i| t.get(i)), [5, 4, 3, 2, 1, 0]);
        t.rank(10 + WINDOW_SESSIONS);
        assert_eq!(t.get(4), 1);
        t.rank(11 + WINDOW_SESSIONS);
        assert_eq!(t.get(4), 0);
    }
}
