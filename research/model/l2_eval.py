"""Fit (burn-in only) and evaluate L2 + normalized Mondrian conformal, walk-forward.

Usage: uv run python l2_eval.py [--lag 1] [--fit] [--log] [--name L2]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time

import numpy as np
import polars as pl
from scipy.optimize import minimize

import common as C
import metrics as M
from l2 import L2Params, run_filter

PARAM_KEYS = ["q_u", "q_v", "r_a", "r_b", "p0_v"]


def prepare(lag: int) -> pl.DataFrame:
    p = C.load_panel().with_columns(
        pl.col("day_idx").cast(pl.Int64).alias("day"),
        (pl.col("way_pct") * 100.0).alias("y"),
        (pl.col("isin") if os.environ.get("L2_POOL") == "isin" else pl.concat_str("issuer_code", "tax_free", separator="|")).alias("ik"),
        (~pl.col("outlier")).alias("use"),
        C.fold_of(pl.col("date")).alias("fold"),
    )
    z = C.zero_at(C.load_curve(), p["date"].to_numpy(), p["tau_y"].to_numpy(), lag) * 100.0
    p = p.with_columns(pl.Series("zref", z)).filter(pl.col("zref").is_not_null() & pl.col("zref").is_not_nan())
    # own gap (trading days since own last usable trade, strictly before t)
    own = p.filter(pl.col("use")).select("isin", pl.col("day").alias("last_day"))
    p = p.sort("day").join_asof(own.sort("last_day"), left_on="day", right_on="last_day", by="isin",
                                strategy="backward", allow_exact_matches=False)
    return p.with_columns((pl.col("day") - pl.col("last_day")).alias("gap")).with_columns(
        C.gap_bucket(pl.col("gap")).alias("bucket"))


FALLBACK_DAYS = 20  # sessions
PRIOR_SPREAD_BP = 100.0  # fixed, not data-derived (model_spec v1.3 §4.3)


def fallback_matrix(t: pl.DataFrame) -> pl.DataFrame:
    """Rows with no issuer history: segment (tier|TF) x tenor median spread over the FALLBACK_DAYS sessions before t."""
    seg = pl.when(pl.col("tax_free")).then(pl.lit("TF")).otherwise(pl.format("c{}", pl.col("credit_tier")))
    t = t.with_columns(pl.concat_str(seg, C.tenor_bucket(pl.col("tau_y")), separator="|").alias("key"))
    h = t.filter(pl.col("use"))
    daily = h.group_by("key", "day").agg(pl.col("spread_bp").median().alias("med")).sort("key", "day")
    # level for day t = median of the key's daily medians over sessions [t - FALLBACK_DAYS, t - 1]; none -> default below
    days = np.arange(int(t["day"].min()), int(t["day"].max()) + 1)
    rows = []
    for (k,), g in daily.group_by("key"):
        d, m = g["day"].to_numpy(), g["med"].to_numpy()
        lo, hi = np.searchsorted(d, days - FALLBACK_DAYS), np.searchsorted(d, days)
        for t_, i, j in zip(days, lo, hi):
            if j > i:
                rows.append((k, int(t_), float(np.median(m[i:j]))))
    lv = pl.DataFrame(rows, schema={"key": pl.String, "_t": pl.Int64, "lvl": pl.Float64}, orient="row")
    t = t.join(lv, left_on=["key", "day"], right_on=["key", "_t"], how="left", maintain_order="left")
    # last resort (no segment level yet): fixed prior on dates <= BURN_IN_END, burn-in market median after
    burn_med = float(h.filter(pl.col("fold") == "burn")["spread_bp"].median())
    t = t.with_columns(pl.col("lvl").fill_null(pl.when(pl.col("date") <= C.BURN_IN_END).then(PRIOR_SPREAD_BP).otherwise(burn_med)))
    miss = pl.col("s_hat").is_null()
    return t.with_columns(
        pl.when(miss).then(pl.col("lvl")).otherwise(pl.col("s_hat")).alias("s_hat"),
        pl.when(miss).then(pl.lit(80.0**2)).otherwise(pl.col("var_obs")).alias("var_obs"),
        pl.when(miss).then(pl.lit("cold_issuer")).otherwise(pl.col("bucket")).alias("bucket"),
    )


def crps_objective(t: pl.DataFrame) -> float:
    x = t.filter(pl.col("s_hat").is_not_null() & pl.col("use"))
    return float(np.mean(M.crps_gaussian(x["spread_bp"].to_numpy(), x["s_hat"].to_numpy(),
                                         np.sqrt(x["var_obs"].to_numpy()))))


def fit(p: pl.DataFrame, base: L2Params, keys=PARAM_KEYS) -> L2Params:
    burn = p.filter(pl.col("fold") == "burn")
    PARAM_KEYS = keys

    def f(theta):
        kw = base.as_dict() | {k: float(math.exp(v)) for k, v in zip(PARAM_KEYS, theta)}
        val = crps_objective(run_filter(burn, L2Params(**kw)))
        print("  fit", {k: round(kw[k], 3) for k in PARAM_KEYS}, round(val, 4), flush=True)
        return val

    x0 = [math.log(getattr(base, k)) for k in PARAM_KEYS]
    res = minimize(f, x0, method="Nelder-Mead", options={"maxfev": 60, "xatol": 0.05, "fatol": 0.01})
    return L2Params(**(base.as_dict() | {k: float(math.exp(v)) for k, v in zip(PARAM_KEYS, res.x)}))


def conformalize(t: pl.DataFrame, window: int) -> pl.DataFrame:
    mu = (t["zref"] + t["s_hat"]).to_numpy()
    sig = np.sqrt(t["var_obs"].to_numpy())
    y = t["y"].to_numpy()
    q = C.online_conformal(t["day"].to_numpy(), t["bucket"].to_numpy(), np.abs(y - mu) / sig, window)
    q90, q95 = q[0.10], np.maximum(q[0.05], q[0.10])
    return t.select("isin", "date", "day", "fold", "bucket", "y", "zref", "s_hat").with_columns(
        pl.Series("mu", mu), pl.Series("sigma", sig),
        pl.Series("lo90", mu - q90 * sig), pl.Series("hi90", mu + q90 * sig),
        pl.Series("lo95", mu - q95 * sig), pl.Series("hi95", mu + q95 * sig))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lag", type=int, default=1)
    ap.add_argument("--window", type=int, default=250)
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--params", default="")
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--name", default="L2")
    ap.add_argument("--slope", action="store_true", help="fit issuer tenor-slope factor too")
    a = ap.parse_args()
    t0 = time.time()
    p = prepare(a.lag)
    par = L2Params(**json.loads(a.params)) if a.params else L2Params()
    if a.fit:
        if a.slope and par.q_w == 0:
            par.q_w, par.p0_w = 1.0, 400.0
        par = fit(p, par, PARAM_KEYS + (["q_w", "p0_w"] if a.slope else []))
        print("fitted", par.as_dict())
        (C.OUT / f"{a.name}_params.json").write_text(json.dumps(par.as_dict(), indent=1))
    t1 = time.time()
    t = run_filter(p, par)
    print(f"filter {time.time()-t1:.1f}s; burn-in CRPS(spread) {crps_objective(t.filter(pl.col('fold')=='burn')):.3f}")
    t = fallback_matrix(t)
    r = conformalize(t, a.window)
    r.write_parquet(C.OUT / f"pred_{a.name}_lag{a.lag}.parquet")
    inc = pl.read_parquet(C.OUT / f"pred_B1_lag{a.lag}.parquet") if (C.OUT / f"pred_B1_lag{a.lag}.parquet").exists() else None
    C.evaluate(r, f"{a.name}_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
               notes=f"L2 issuer+bond Kalman; norm. Mondrian gap conformal W={a.window}; params {json.dumps(par.as_dict())}; p vs B1_lag{a.lag}")


if __name__ == "__main__":
    main()
