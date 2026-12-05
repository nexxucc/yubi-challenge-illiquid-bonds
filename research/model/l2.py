"""L2: per-issuer linear-Gaussian state-space model for credit spreads (real-time filter only).

Issuer k (pooling key = issuer_code x tax_free), bonds j = 1..n_k (added when first seen):
    state  x_t = [u_t, v_1,t, ..., v_n,t]
    u_t   = u_{t-1}   + eta_u,  eta_u ~ N(0, q_u * dt)        issuer spread level
    v_j,t = v_j,t-1   + eta_j,  eta_j ~ N(0, q_v * dt)        bond offset (slow)
    s_jt  = u_t + v_j,t + eps,  eps ~ N(0, R(ttv))            observed spread (bp)
    R(ttv) = r_a + r_b / (1 + ln(1 + ttv_lakh))               small trades are noisier
dt in trading days. New bond: v_j ~ N(0, p0_v) appended uncorrelated. New issuer: u ~ N(s_first, p0_u).

Prediction for (j, t) uses the state after all updates on days < t:
    s_hat = u + v_j,   var_state = P_uu + 2 P_uv + P_vv  (+ dt growth),  var_obs = var_state + R(ttv)
Robust update: innovation nu with |nu| > c * sqrt(S) gets R inflated so the standardized innovation is capped at c (Huber).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict

import numpy as np
import polars as pl


REF_TTV_LAKH = 500.0  # median trade value (lakh) ~ 530


@dataclass
class L2Params:
    q_u: float = 4.0       # bp^2 per trading day, issuer level
    q_v: float = 0.5       # bond offset
    r_a: float = 100.0     # bp^2
    r_b: float = 900.0
    p0_u: float = 2500.0   # prior var of a new issuer level around its first obs
    p0_v: float = 2500.0   # prior var of a new bond offset
    huber_c: float = 3.0
    q_w: float = 0.0       # issuer tenor-slope factor; 0 and p0_w 0 => no slope state
    p0_w: float = 0.0

    def as_dict(self):
        return asdict(self)


def slope_x(tau: np.ndarray) -> np.ndarray:
    """Tenor loading of the issuer slope factor: (tau - 5)/5 clipped to [-1, 3]."""
    return np.clip((tau - 5.0) / 5.0, -1.0, 3.0)


def obs_var(p: L2Params, ttv: np.ndarray) -> np.ndarray:
    return p.r_a + p.r_b / (1.0 + np.log1p(np.maximum(ttv, 0.0)))


def run_filter(df: pl.DataFrame, p: L2Params, update_mask_col: str = "use") -> pl.DataFrame:
    """df: rows with issuer key 'ik', 'isin', 'day', 'spread_bp', 'ttv_lakh', 'tau_y', bool `use`.
    State per issuer: [u, (w), v_1..v_n]; obs loading h = e_u + x(tau) e_w + e_j.
    Returns df + s_hat, var_state, var_obs, n_iss_obs."""
    df = df.sort(["ik", "day", "isin"])
    ik = df["ik"].to_numpy()
    isin = df["isin"].to_numpy()
    day = df["day"].to_numpy().astype(np.int64)
    s = df["spread_bp"].to_numpy().astype(np.float64)
    xs = slope_x(df["tau_y"].to_numpy().astype(np.float64))
    R = obs_var(p, df["ttv_lakh"].to_numpy())
    use = df[update_mask_col].to_numpy()
    N = len(df)
    s_hat = np.full(N, np.nan)
    v_state = np.full(N, np.nan)
    n_prior = np.zeros(N, dtype=np.int64)
    F = 2 if (p.q_w > 0 or p.p0_w > 0) else 1  # number of common factors
    q_common = np.array([p.q_u, p.q_w][:F])

    starts = np.flatnonzero(np.r_[True, ik[1:] != ik[:-1]])
    ends = np.r_[starts[1:], N]
    c2 = p.huber_c ** 2
    for a, b in zip(starts, ends):
        idx_of: dict[str, int] = {}
        m = P = None
        last_day = None
        nobs = 0

        def add_bond(key):
            nonlocal m, P
            n = m.size
            idx_of[key] = n
            m = np.append(m, 0.0)
            P2 = np.zeros((n + 1, n + 1)); P2[:n, :n] = P; P2[n, n] = p.p0_v
            P = P2

        r = a
        while r < b:
            d = day[r]
            e = r
            while e < b and day[e] == d:
                e += 1
            if m is not None:
                dt = float(d - last_day)
                n = m.size
                P[np.arange(F), np.arange(F)] += q_common * dt
                if n > F:
                    P[np.arange(F, n), np.arange(F, n)] += p.q_v * dt
                last_day = d
                for i in range(r, e):
                    if isin[i] not in idx_of:
                        add_bond(isin[i])
                for i in range(r, e):  # predictions: state = info < d
                    j = idx_of[isin[i]]
                    hv = np.array([1.0, xs[i], 1.0]) if F == 2 else np.array([1.0, 1.0])
                    hi = np.array([0, 1, j]) if F == 2 else np.array([0, j])
                    s_hat[i] = float(hv @ m[hi])
                    v_state[i] = float(hv @ P[np.ix_(hi, hi)] @ hv)
                    n_prior[i] = nobs
            for i in range(r, e):
                if not use[i]:
                    continue
                if m is None:
                    m = np.zeros(F); m[0] = s[i]
                    P = np.zeros((F, F)); P[0, 0] = p.p0_u
                    if F == 2:
                        P[1, 1] = p.p0_w
                    last_day = d
                if isin[i] not in idx_of:
                    add_bond(isin[i])
                j = idx_of[isin[i]]
                hv = np.array([1.0, xs[i], 1.0]) if F == 2 else np.array([1.0, 1.0])
                hi = np.array([0, 1, j]) if F == 2 else np.array([0, j])
                Ph = P[:, hi] @ hv
                S = float(hv @ Ph[hi]) + R[i]
                nu = s[i] - float(hv @ m[hi])
                if nu * nu > c2 * S:  # Huber: inflate R so |nu|/sqrt(S) = c
                    S = nu * nu / c2
                K = Ph / S
                m = m + K * nu
                P = P - np.outer(K, Ph)
                P = 0.5 * (P + P.T)
                nobs += 1
            r = e
    out = df.with_columns(pl.Series("s_hat", s_hat).fill_nan(None), pl.Series("var_state", v_state).fill_nan(None),
                          pl.Series("n_iss_obs", n_prior))
    # The target trade's own size is NOT known before t, so predictive noise uses a reference size.
    return out.with_columns((pl.col("var_state") + float(obs_var(p, np.array([REF_TTV_LAKH]))[0])).alias("var_obs"))
