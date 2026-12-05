//! Walk-forward scores of the shipped model on the loaded data (post burn-in trades).

use crate::io::Data;
use crate::model::{self, Target};
use crate::panel::{Panel, BURN_IN_END};

#[derive(Debug, Clone, Copy, Default)]
pub struct Scores {
    pub n: usize,
    pub rmse_bp: f64,
    pub mae_bp: f64,
    pub cov90: f64,
    pub cov95: f64,
    pub winkler90: f64,
}

pub fn run(d: &Data, p: &Panel) -> Scores {
    let (y, m, dd) = BURN_IN_END;
    let end = crate::date::days_from_civil(y, m, dd);
    let rows: Vec<usize> = (0..p.len())
        .filter(|&r| p.valid[r] && p.price_ok[r])
        .collect();
    let t: Vec<Target> = rows
        .iter()
        .map(|&r| Target {
            date: p.date[r],
            isin: p.isin[r],
            static_idx: p.static_idx[r],
            tau_y: p.tau_y[r],
            zero_pct: p.zero_pct[r],
        })
        .collect();
    let v = model::value(d, p, &t);
    let mut s = Scores::default();
    for (&r, v) in rows.iter().zip(&v).filter(|(&r, _)| p.date[r] > end) {
        let e = p.spread_bp[r] - v.spread_bp;
        let (h90, h95) = (v.q[0] * v.sigma_bp, v.q[1] * v.sigma_bp);
        s.n += 1;
        s.rmse_bp += e * e;
        s.mae_bp += e.abs();
        s.cov90 += f64::from(u8::from(e.abs() <= h90));
        s.cov95 += f64::from(u8::from(e.abs() <= h95));
        s.winkler90 += 2.0 * h90 + 20.0 * (e.abs() - h90).max(0.0);
    }
    if s.n > 0 {
        let n = s.n as f64;
        s.rmse_bp = (s.rmse_bp / n).sqrt();
        s.mae_bp /= n;
        s.cov90 /= n;
        s.cov95 /= n;
        s.winkler90 /= n;
    }
    s
}
