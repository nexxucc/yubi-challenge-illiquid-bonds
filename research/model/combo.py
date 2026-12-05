"""Stacking of two L2 filters by liquidity bucket + conformal (ACI) layer.

  mu = w_b * mu_own + (1 - w_b) * mu_pool,   sigma = w_b * sig_own + (1 - w_b) * sig_pool
w_b per liquidity bucket, chosen on 2023 rows only (grid 0..1 step 0.05, min MAE).
Buckets without own history (cold, cold_issuer) use the pooled model (w = 0).
Then normalized Mondrian conformal by bucket, W=250, optional ACI (gamma chosen on 2023).

Usage: uv run python combo.py out/pred_L2own_lag1.parquet out/pred_L2slope_lag1.parquet --name C1 [--aci 0.002] [--log]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import time

import numpy as np
import polars as pl

import common as C
from calib import aci


def regime_multiplier(day: np.ndarray, score: np.ndarray, short: int, long: int,
                      lo: float = 0.7, hi: float = 2.0) -> np.ndarray:
    """Pooled volatility regime factor m_t = median(score, days [t-short, t-1]) / median(score, [t-long, t-1]),
    clipped to [lo, hi]; 1 when either window has < 50 scores or both medians are 0. Uses only scores dated < t."""
    o = np.argsort(day, kind="stable"); d, s = day[o], score[o]
    ok = np.isfinite(s); d, s = d[ok], s[ok]
    m = np.ones(day.size)
    for u in np.unique(day):
        i0, i1, j0 = np.searchsorted(d, u - short), np.searchsorted(d, u), np.searchsorted(d, u - long)
        if i1 - i0 >= 50 and i1 - j0 >= 50:
            num, den = np.median(s[i0:i1]), np.median(s[j0:i1])
            # both medians 0: no regime signal (1.0); x/0 with x > 0 clips to hi
            m[day == u] = 1.0 if num == 0 and den == 0 else np.clip(num / den if den > 0 else np.inf, lo, hi)
    return m


def mondrian_group(bucket: pl.Expr, tier: pl.Expr, tax_free: pl.Expr, mode: str) -> pl.Expr:
    """Conformal group. bucket_risk = coarse liquidity (g1, g2-5, g6-20, g21+, cold) x risk group
    (TF = tax-free, R12 = tiers 1-2, R34 = tiers 3-4, R5 = tier 5, R0 = unranked)."""
    if mode == "bucket":
        return bucket
    split = mode == "bucket_risk4"  # tiers 3 and 4 in separate groups (R3, R4) instead of R34
    liq = (pl.when(bucket.is_in(["g21-60", "g61+"])).then(pl.lit("g21+"))
           .when(bucket.str.starts_with("cold")).then(pl.lit("cold")).otherwise(bucket))
    risk = (pl.when(tax_free).then(pl.lit("TF")).when(tier.is_in([1, 2])).then(pl.lit("R12"))
            .when(tier.is_in([3, 4]) if not split else pl.lit(False)).then(pl.lit("R34"))
            .when(tier == 3).then(pl.lit("R3")).when(tier == 4).then(pl.lit("R4")).when(tier == 5).then(pl.lit("R5")).otherwise(pl.lit("R0")))
    return pl.concat_str(liq, risk, separator="|")


def conformal_layer(t: pl.DataFrame, mondrian: str, window: int, gamma: float, shift: float, regime: int,
                    regime_clip: tuple[float, float] = (0.7, 2.0)):
    """Groups, regime multiplier and (ACI) conformal quantiles. t needs day, y, mu, sigma, bucket, credit_tier,
    tax_free; every row is a score row (y known), scores used only for later days. Returns t sorted by day
    with column group, and numpy mu, final sigma, q90, q95 (q95 >= q90)."""
    t = t.with_columns(mondrian_group(pl.col("bucket"), pl.col("credit_tier"), pl.col("tax_free"), mondrian).alias("group")).sort("day")
    day, b = t["day"].to_numpy(), t["group"].to_numpy()
    mu, sig, y = t["mu"].to_numpy(), t["sigma"].to_numpy(), t["y"].to_numpy()
    score = np.abs(y - mu) / sig
    if regime > 0:
        sig = sig * regime_multiplier(day, score, regime, window, *regime_clip)
        score = np.abs(y - mu) / sig
    if gamma > 0:
        q90 = aci(day, b, score, window, 0.10 - shift, gamma)
        q95 = aci(day, b, score, window, 0.05 - shift / 2, gamma, floor=q90)  # adapts against max(q95, q90)
        # rows whose group window has < 50 scores (ACI q = inf): plain online quantile (group, then pooled)
        q = C.online_conformal(day, b, score, window, alphas=(0.10 - shift, 0.05 - shift / 2))
        q90 = np.where(np.isfinite(q90), q90, q[0.10 - shift]); q95 = np.where(np.isfinite(q95), q95, q[0.05 - shift / 2])
    else:
        q = C.online_conformal(day, b, score, window, alphas=(0.10 - shift, 0.05 - shift / 2))
        q90, q95 = q[0.10 - shift], q[0.05 - shift / 2]
    return t, mu, sig, q90, np.maximum(q95, q90)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("own"); ap.add_argument("pool")
    ap.add_argument("--name", default="C1")
    ap.add_argument("--window", type=int, default=250)
    ap.add_argument("--aci", type=float, default=0.0)
    ap.add_argument("--lag", type=int, default=0)
    ap.add_argument("--alpha-shift", type=float, default=0.0, help="target alpha0 = nominal - shift")
    ap.add_argument("--mondrian", default="bucket", choices=["bucket", "bucket_risk", "bucket_risk4"])
    ap.add_argument("--incumbent", default="B1")
    ap.add_argument("--regime", type=int, default=0, help="short window (days) of pooled vol multiplier; 0 = off")
    ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    o = pl.read_parquet(a.own).select("isin", "date", pl.col("mu").alias("mu_o"), pl.col("sigma").alias("sg_o"))
    p = pl.read_parquet(a.pool)
    t = p.join(o, on=["isin", "date"], how="left").sort("day")
    sel = t.filter(pl.col("date").is_between(dt.date(2023, 1, 1), dt.date(2023, 12, 31)) & pl.col("mu_o").is_not_null())
    weights = {}
    for (bk,), g in sel.group_by("bucket"):
        if bk.startswith("cold"):
            continue
        y, mo, mp = g["y"].to_numpy(), g["mu_o"].to_numpy(), g["mu"].to_numpy()
        grid = np.linspace(0, 1, 21)
        maes = [np.mean(np.abs(y - (w * mo + (1 - w) * mp))) for w in grid]
        weights[bk] = float(grid[int(np.argmin(maes))])
    print("weights (2023):", dict(sorted(weights.items())))
    w = t["bucket"].replace_strict(weights, default=0.0, return_dtype=pl.Float64)
    t = t.with_columns(w.alias("w")).with_columns(
        pl.when(pl.col("mu_o").is_null()).then(0.0).otherwise(pl.col("w")).alias("w"))
    t = t.with_columns(pl.col("mu").alias("mu_pool"), pl.col("sigma").alias("sig_pool"))
    t = t.with_columns((pl.col("w") * pl.col("mu_o").fill_null(0) + (1 - pl.col("w")) * pl.col("mu")).alias("mu"),
                       (pl.col("w") * pl.col("sg_o").fill_null(0) + (1 - pl.col("w")) * pl.col("sigma")).alias("sigma"))
    t = t.join(C.load_panel().select("isin", "date", "credit_tier", "tax_free"), on=["isin", "date"], how="left")
    t, mu, sig, q90, q95 = conformal_layer(t, a.mondrian, a.window, a.aci, a.alpha_shift, a.regime)
    r = t.select("isin", "date", "day", "fold", "bucket", "group", "y", "zref", "mu_pool", "sig_pool",
                 pl.col("mu_o").alias("mu_own"), pl.col("sg_o").alias("sig_own"), "w").with_columns(
        pl.Series("mu", mu), pl.Series("sigma", sig), pl.Series("q90", q90), pl.Series("q95", q95),
        pl.Series("lo90", mu - q90 * sig), pl.Series("hi90", mu + q90 * sig),
        pl.Series("lo95", mu - q95 * sig), pl.Series("hi95", mu + q95 * sig))
    r.write_parquet(C.OUT / f"pred_{a.name}_lag{a.lag}.parquet")
    (C.OUT / f"{a.name}_weights.json").write_text(json.dumps(weights, indent=1))
    inc = pl.read_parquet(C.OUT / f"pred_{a.incumbent}_lag{a.lag}.parquet")
    C.evaluate(r, f"{a.name}_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
               notes=f"stack own-bond L2 + pooled issuer(+slope) L2; bucket weights (2023) {json.dumps(weights)}; Mondrian({a.mondrian}) conformal W={a.window} ACI={a.aci} shift={a.alpha_shift} regime={a.regime} tier={os.environ.get('TIER', 'online')}; p vs {a.incumbent}_lag{a.lag}")


if __name__ == "__main__":
    main()
