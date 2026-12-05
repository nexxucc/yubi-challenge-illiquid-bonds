//! Linear-Gaussian spread filter for one pooling key (port of `research/model/l2.py`).
//! State [u, (w), v_1..v_n]: level, optional tenor slope, one offset per bond; spreads in bp.

/// Filter hyperparameters (variances in bp², time in trading days).
#[derive(Debug, Clone, Copy)]
pub struct Params {
    pub q_u: f64,
    pub q_v: f64,
    pub r_a: f64,
    pub r_b: f64,
    pub p0_u: f64,
    pub p0_v: f64,
    pub huber_c: f64,
    pub q_w: f64,
    pub p0_w: f64,
}

/// Trade size (₹ lakh) assumed for the unknown target observation.
pub const REF_TTV_LAKH: f64 = 500.0;

impl Params {
    /// Observation noise: small trades are noisier.
    pub fn obs_var(&self, ttv_lakh: f64) -> f64 {
        self.r_a + self.r_b / (1.0 + ttv_lakh.max(0.0).ln_1p())
    }
    /// Number of common factors.
    fn factors(&self) -> usize {
        if self.q_w > 0.0 || self.p0_w > 0.0 {
            2
        } else {
            1
        }
    }
}

/// Tenor loading of the slope factor.
pub fn slope_x(tau: f64) -> f64 {
    ((tau - 5.0) / 5.0).clamp(-1.0, 3.0)
}

#[derive(Debug, Clone, Default)]
pub struct Filter {
    /// Mean; empty until the first usable observation.
    m: Vec<f64>,
    /// Row-major covariance, `m.len()` square.
    p: Vec<f64>,
    last_day: u32,
    /// (isin id, state index).
    bonds: Vec<(u32, usize)>,
}

impl Filter {
    pub fn has_state(&self) -> bool {
        !self.m.is_empty()
    }

    fn index(&self, isin: u32) -> Option<usize> {
        self.bonds.iter().find(|b| b.0 == isin).map(|b| b.1)
    }

    /// Loading vector as (state index, weight); returns the used length.
    fn loading(par: &Params, tau: f64, j: usize) -> ([(usize, f64); 3], usize) {
        if par.factors() == 2 {
            ([(0, 1.0), (1, slope_x(tau)), (j, 1.0)], 3)
        } else {
            ([(0, 1.0), (j, 1.0), (0, 0.0)], 2)
        }
    }

    /// Predictive (mean, state variance) of a bond on `day` using only absorbed observations.
    pub fn predict(&self, par: &Params, isin: u32, tau: f64, day: u32) -> Option<(f64, f64)> {
        if !self.has_state() {
            return None;
        }
        let n = self.m.len();
        let f = par.factors();
        let dt = f64::from(day.saturating_sub(self.last_day));
        let j = self.index(isin);
        let xs = slope_x(tau);
        let (h, len) = Self::loading(par, tau, j.unwrap_or(0));
        // A never-seen bond has offset mean 0, variance p0_v, no covariance: drop its term.
        let len = if j.is_some() { len } else { len - 1 };
        let (mut mean, mut var) = (0.0, 0.0);
        for &(a, wa) in &h[..len] {
            mean += wa * self.m[a];
            for &(b, wb) in &h[..len] {
                var += wa * wb * self.p[a * n + b];
            }
        }
        var += par.q_u * dt;
        if f == 2 {
            var += xs * xs * par.q_w * dt;
        }
        var += match j {
            Some(_) => par.q_v * dt,
            None => par.p0_v,
        };
        Some((mean, var))
    }

    /// Start of a day on which this key has rows: random-walk growth.
    pub fn advance(&mut self, par: &Params, day: u32) {
        if !self.has_state() {
            return;
        }
        let dt = f64::from(day.saturating_sub(self.last_day));
        let n = self.m.len();
        let f = par.factors();
        for k in 0..n {
            let q = match k {
                0 => par.q_u,
                1 if f == 2 => par.q_w,
                _ => par.q_v,
            };
            self.p[k * n + k] += q * dt;
        }
        self.last_day = day;
    }

    /// Append a bond offset state if absent (no effect before initialisation).
    pub fn add_bond(&mut self, par: &Params, isin: u32) -> Option<usize> {
        if !self.has_state() {
            return None;
        }
        if let Some(j) = self.index(isin) {
            return Some(j);
        }
        let n = self.m.len();
        let mut p = vec![0.0; (n + 1) * (n + 1)];
        for r in 0..n {
            p[r * (n + 1)..r * (n + 1) + n].copy_from_slice(&self.p[r * n..(r + 1) * n]);
        }
        p[n * (n + 1) + n] = par.p0_v;
        self.p = p;
        self.m.push(0.0);
        self.bonds.push((isin, n));
        Some(n)
    }

    /// Measurement update with Huber-robust innovation variance.
    #[allow(clippy::too_many_arguments)]
    pub fn update(
        &mut self,
        par: &Params,
        isin: u32,
        tau: f64,
        ttv: f64,
        s: f64,
        day: u32,
        ph: &mut Vec<f64>,
    ) {
        if !self.has_state() {
            let f = par.factors();
            self.m = vec![0.0; f];
            self.m[0] = s;
            self.p = vec![0.0; f * f];
            self.p[0] = par.p0_u;
            if f == 2 {
                self.p[3] = par.p0_w;
            }
            self.last_day = day;
        }
        let Some(j) = self.add_bond(par, isin) else {
            return;
        };
        let n = self.m.len();
        let (h, len) = Self::loading(par, tau, j);
        ph.clear();
        ph.resize(n, 0.0);
        for (r, v) in ph.iter_mut().enumerate() {
            *v = h[..len].iter().map(|&(c, w)| self.p[r * n + c] * w).sum();
        }
        let mut sv: f64 = h[..len].iter().map(|&(a, w)| w * ph[a]).sum::<f64>() + par.obs_var(ttv);
        let nu = s - h[..len].iter().map(|&(a, w)| w * self.m[a]).sum::<f64>();
        let c2 = par.huber_c * par.huber_c;
        if nu * nu > c2 * sv {
            sv = nu * nu / c2;
        }
        let inv = 1.0 / sv;
        for r in 0..n {
            let k = ph[r] * inv;
            self.m[r] += k * nu;
            for (c, v) in self.p[r * n..(r + 1) * n].iter_mut().enumerate() {
                *v -= k * ph[c];
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const P: Params = Params {
        q_u: 4.0,
        q_v: 0.5,
        r_a: 100.0,
        r_b: 900.0,
        p0_u: 2500.0,
        p0_v: 2500.0,
        huber_c: 3.0,
        q_w: 1.0,
        p0_w: 400.0,
    };

    #[test]
    fn variance_grows_with_gap_and_shrinks_with_data() {
        let (mut f, mut ph) = (Filter::default(), Vec::new());
        assert!(f.predict(&P, 1, 3.0, 0).is_none());
        f.update(&P, 1, 3.0, 500.0, 120.0, 0, &mut ph);
        let (m1, v1) = f.predict(&P, 1, 3.0, 1).unwrap();
        let (_, v50) = f.predict(&P, 1, 3.0, 50).unwrap();
        assert!(v50 > v1 && m1 > 60.0 && m1 <= 120.0);
        let (_, new_bond) = f.predict(&P, 2, 3.0, 1).unwrap();
        assert!(new_bond > v1);
        f.advance(&P, 1);
        f.update(&P, 1, 3.0, 500.0, 121.0, 1, &mut ph);
        assert!(f.predict(&P, 1, 3.0, 2).unwrap().1 < v1);
    }
}
