//! History behind the residual corrector's features (model_spec §9.2). A "score row" is a
//! `valid & price_ok` row; its residual is label minus the uncorrected forecast. Rows are added
//! after all forecasts of their session, so every lookup sees earlier sessions only.

use std::collections::VecDeque;

const RECENT_SESSIONS: u32 = 5;

/// (session, rows, residual sum), one entry per session with rows.
#[derive(Debug, Default, Clone)]
struct Daily(VecDeque<(u32, u32, f64)>);

impl Daily {
    fn add(&mut self, day: u32, residual: f64) {
        match self.0.back_mut() {
            Some(e) if e.0 == day => {
                e.1 += 1;
                e.2 += residual;
            }
            _ => self.0.push_back((day, 1, residual)),
        }
        // Older sessions are never needed again; the latest one always stays.
        while self.0.len() > 1 && self.0[0].0 + RECENT_SESSIONS < day {
            self.0.pop_front();
        }
    }

    /// (rows, residual sum) over sessions [day − len, day − 1].
    fn window(&self, day: u32, len: u32) -> (u32, f64) {
        self.0
            .iter()
            .filter(|e| e.0 < day && e.0 + len >= day)
            .fold((0, 0.0), |a, e| (a.0 + e.1, a.1 + e.2))
    }
}

/// All score rows as a running total. Window means are differences of cumulative sums, the same
/// floating-point operations as `research/model/gbdt.py` (tree thresholds can sit on exact values).
#[derive(Debug, Default)]
struct Market {
    rows: u64,
    sum: f64,
    /// (session, rows before it, sum before it) for recent sessions.
    starts: VecDeque<(u32, u64, f64)>,
}

impl Market {
    fn add(&mut self, day: u32, residual: f64) {
        if self.starts.back().map_or(true, |e| e.0 != day) {
            self.starts.push_back((day, self.rows, self.sum));
        }
        self.rows += 1;
        self.sum += residual;
        while self
            .starts
            .front()
            .is_some_and(|e| e.0 + RECENT_SESSIONS < day)
        {
            self.starts.pop_front();
        }
    }

    /// Mean over sessions [day − len, day − 1]; every added session is before `day`.
    fn mean(&self, day: u32, len: u32) -> f64 {
        match self.starts.iter().find(|e| e.0 + len >= day) {
            Some(&(_, rows, sum)) => (self.sum - sum) / (self.rows - rows) as f64,
            None => f64::NAN,
        }
    }
}

#[derive(Debug, Default, Clone, Copy)]
struct Own {
    /// Residuals of the latest and second-latest score row.
    residual: [Option<f64>; 2],
    /// Zero rate (bp) of the latest score row.
    zref_bp: Option<f64>,
}

/// What the corrector knows about one (session, ISIN).
#[derive(Debug, Clone, Copy)]
pub struct Recent {
    pub r1: f64,
    pub r2: f64,
    pub last_zref_bp: f64,
    pub issuer_r: f64,
    pub issuer_age: f64,
    pub issuer_n5: f64,
    pub market_r1: f64,
    pub market_r5: f64,
}

#[derive(Debug, Default)]
pub struct History {
    own: Vec<Own>,
    issuer: Vec<Daily>,
    market: Market,
}

impl History {
    pub fn new(isins: usize, issuers: usize) -> Self {
        History {
            own: vec![Own::default(); isins],
            issuer: vec![Daily::default(); issuers],
            market: Market::default(),
        }
    }

    pub fn recent(&self, day: u32, isin: u32, issuer: u32) -> Recent {
        let own = &self.own[isin as usize];
        let iss = &self.issuer[issuer as usize];
        let last = iss.0.iter().rev().find(|e| e.0 < day);
        Recent {
            r1: own.residual[0].unwrap_or(f64::NAN),
            r2: own.residual[1].unwrap_or(f64::NAN),
            last_zref_bp: own.zref_bp.unwrap_or(f64::NAN),
            issuer_r: last.map_or(f64::NAN, |e| e.2 / f64::from(e.1)),
            issuer_age: last.map_or(f64::NAN, |e| f64::from(day - e.0)),
            issuer_n5: f64::from(iss.window(day, RECENT_SESSIONS).0),
            market_r1: self.market.mean(day, 1),
            market_r5: self.market.mean(day, RECENT_SESSIONS),
        }
    }

    /// Add one score row. Call in session order.
    pub fn add(&mut self, day: u32, isin: u32, issuer: u32, residual: f64, zref_bp: f64) {
        let own = &mut self.own[isin as usize];
        own.residual = [Some(residual), own.residual[0]];
        own.zref_bp = Some(zref_bp);
        self.issuer[issuer as usize].add(day, residual);
        self.market.add(day, residual);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_exclude_the_session_itself() {
        let mut h = History::new(2, 1);
        h.add(1, 0, 0, 2.0, 700.0);
        h.add(3, 0, 0, 4.0, 710.0);
        h.add(3, 1, 0, 8.0, 720.0);
        let r = h.recent(4, 0, 0);
        assert_eq!((r.r1, r.r2, r.last_zref_bp), (4.0, 2.0, 710.0));
        assert_eq!((r.issuer_r, r.issuer_age, r.issuer_n5), (6.0, 1.0, 3.0));
        assert_eq!(r.market_r1, 6.0);
        assert!((r.market_r5 - 14.0 / 3.0).abs() < 1e-12);
        let far = h.recent(20, 1, 0);
        assert_eq!(
            (far.issuer_r, far.issuer_age, far.issuer_n5),
            (6.0, 17.0, 0.0)
        );
        assert!(far.market_r1.is_nan() && far.r2.is_nan());
    }
}
