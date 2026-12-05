"""Conformal layer study on a saved prediction file (mu, sigma, y, day, bucket).

Selection rule (no tuning on test): choose variants on 2023 rows only (scores from 2022 onward),
then report the chosen one on test folds F1..F6.

Variants: window W; Mondrian key (bucket | none); ACI (Gibbs & Candes 2021) per group:
    alpha_{t+1} = alpha_t + gamma * (alpha - err_t), err_t = mean miss rate of group rows on day t,
    applied day by day (all rows of a day share alpha_t, which uses misses of days < t only).

Usage: uv run python calib.py out/pred_L2fit_lag1.parquet
"""

from __future__ import annotations

import datetime as dt
import sys

import numpy as np
import polars as pl

import common as C
import metrics as M


def aci(day, group, score, window, alpha, gamma, min_n=50, trace=None, floor=None):
    """ACI on top of an online windowed quantile. Returns per-row quantile at the adapted level.
    floor (optional per-row array): shipped q = max(adaptive q, floor), e.g. q95 >= q90; alpha adapts against
    the shipped q. trace (optional dict) receives alpha after each (group, day) step."""
    q = np.full(day.size, np.inf)
    for g in np.unique(group):
        gi = np.flatnonzero(group == g)
        o = gi[np.argsort(day[gi], kind="stable")]
        d, s = day[o], score[o]
        a_t = alpha
        for u in np.unique(d):
            lo, hi = np.searchsorted(d, u - window), np.searchsorted(d, u)
            sl = s[lo:hi]
            sel = o[hi:np.searchsorted(d, u, side="right")]
            if sl.size >= min_n:
                lvl = min(max(1 - a_t, 0.0), 1.0)
                k = int(np.ceil((sl.size + 1) * lvl))
                # adapted level beyond the window (k > n or lvl >= 1): clamp to the largest calibration score
                kk = min(max(k, 1), sl.size)
                qq = float(np.partition(sl, kk - 1)[kk - 1])
            else:
                qq = np.inf  # insufficient history: caller falls back (group window, then pooled)
            qs = np.maximum(qq, floor[sel]) if floor is not None else np.full(sel.size, qq)
            q[sel] = qs
            if sl.size >= min_n:  # feedback against the quantile actually returned
                err = float(np.mean(score[sel] > qs))
                a_t = a_t + gamma * (alpha - err)
            if trace is not None:
                trace[(g, int(u))] = a_t
    return q


def evaluate_q(t: pl.DataFrame, q90, q95, label, period):
    mu, sig, y = t["mu"].to_numpy(), t["sigma"].to_numpy(), t["y"].to_numpy()
    q95 = np.maximum(q95, q90)
    r = t.with_columns(pl.Series("lo90", mu - q90 * sig), pl.Series("hi90", mu + q90 * sig),
                       pl.Series("lo95", mu - q95 * sig), pl.Series("hi95", mu + q95 * sig))
    if period == "2023":
        x = r.filter(pl.col("date").is_between(dt.date(2023, 1, 1), dt.date(2023, 12, 31)))
    else:
        x = r.filter(pl.col("fold").str.starts_with("F"))
    x = x.filter(pl.col("lo90").is_finite() & pl.col("hi90").is_finite())
    s = M.score(x["y"], x["mu"], x["lo90"], x["hi90"], x["lo95"], x["hi95"])
    print(f"{period} {label:38s} n={s.n:6d} cov90={s.cov90:.4f} cov95={s.cov95:.4f} w90={s.width90_bp:7.2f} wink90={s.winkler90:7.2f} wink95={s.winkler95:7.2f}")
    return s


def main():
    t = pl.read_parquet(sys.argv[1]).sort("day")
    day, b, y = t["day"].to_numpy(), t["bucket"].to_numpy(), t["y"].to_numpy()
    score = np.abs(y - t["mu"].to_numpy()) / t["sigma"].to_numpy()
    for period in ("2023", "test"):
        for W in (60, 120, 250, 500):
            for key, grp in (("bucket", b), ("none", np.zeros(day.size, dtype=np.int64))):
                q = C.online_conformal(day, grp, score, W)
                evaluate_q(t, q[0.10], q[0.05], f"W={W} mondrian={key}", period)
        for gamma in (0.002, 0.005, 0.01):
            q90 = aci(day, b, score, 250, 0.10, gamma)
            q95 = aci(day, b, score, 250, 0.05, gamma)
            evaluate_q(t, q90, q95, f"ACI W=250 gamma={gamma}", period)


if __name__ == "__main__":
    main()
