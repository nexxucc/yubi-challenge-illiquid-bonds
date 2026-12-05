"""Baselines B0-B3 + NSE-waterfall-style (NW), walk-forward, online Mondrian conformal intervals.

Information set for a row (isin, t): history rows dated < t only (same-day trades never used);
CCIL curve per --lag (1: latest curve dated < t, 0: curve of day t).

  B0  yield carry:   y_hat = own last yield
  B1  spread carry:  y_hat = z_t(tau) + own last spread
  B2  matrix:        y_hat = z_t(tau) + M_b(<t)          b = segment(tier | tax-free) x tenor bucket
  B3  B1 + matrix move since own last trade: s_last + M_b(<t) - M_b(d_last)
  NW  NSE waterfall: same-issuer similar-maturity trade newer than own -> that level + matrix move;
      else B3; cold start -> B2.
Fallback for missing pieces: own-based -> B2 -> segment level -> market level.
Intervals: |y - y_hat| scores, Mondrian by gap bucket, trailing window of W trading days.

Usage: uv run python baselines.py [--lag 1] [--window 250] [--log]
"""

from __future__ import annotations

import argparse
import time

import numpy as np
import polars as pl

import common as C

LEVEL_SMOOTH_DAYS = 5   # trailing trading days averaged in a bucket level
ISSUER_MAX_AGE = 20     # NW: same-issuer info older than this (trading days) is ignored


def levels(h: pl.DataFrame, key: str) -> pl.DataFrame:
    """Bucket level L_key(d): mean over the trailing LEVEL_SMOOTH_DAYS trading days of daily median spreads."""
    daily = h.group_by(key, "day").agg(pl.col("spread_bp").median().alias("med")).sort(key, "day")
    return (daily.rolling(index_column="day", period=f"{LEVEL_SMOOTH_DAYS}i", group_by=key)
            .agg(pl.col("med").mean().alias("lvl")).sort(key, "day"))


def asof(left: pl.DataFrame, right: pl.DataFrame, by: str | list[str], on_left: str, out: str, strict: bool) -> pl.DataFrame:
    r = right.rename({"day": "_rd", "lvl": out}).with_columns(pl.col("_rd").alias(out + "_day"))
    res = left.sort(on_left).join_asof(r.sort("_rd"), left_on=on_left, right_on="_rd", by=by,
                                       strategy="backward", allow_exact_matches=not strict)
    return res.drop("_rd")


def build(lag: int) -> pl.DataFrame:
    p = C.load_panel().with_columns(
        pl.col("day_idx").cast(pl.Int64).alias("day"),
        (pl.col("way_pct") * 100.0).alias("y"),
        pl.when(pl.col("tax_free")).then(pl.lit("TF")).otherwise(pl.format("c{}", pl.col("credit_tier"))).alias("seg"),
    )
    p = p.with_columns(pl.concat_str("seg", C.tenor_bucket(pl.col("tau_y")), separator="|").alias("key"),
                       pl.concat_str("issuer_code", "tax_free", C.tenor_bucket(pl.col("tau_y")), separator="|").alias("ikey"),
                       pl.lit("all").alias("mkt"))
    h = p.filter(~pl.col("outlier"))

    # own last trade strictly before t
    own = h.select("isin", pl.col("day").alias("last_day"), pl.col("spread_bp").alias("s_last"), pl.col("y").alias("y_last"))
    t = p.sort("day").join_asof(own.sort("last_day"), left_on="day", right_on="last_day", by="isin",
                                strategy="backward", allow_exact_matches=False)
    t = t.with_columns((pl.col("day") - 1).alias("day_m1"))

    # bucket levels before t (strict) and at own last day (inclusive)
    for k in ("key", "seg", "mkt"):
        L = levels(h, k)
        t = asof(t, L, k, "day_m1", f"M_{k}", strict=False)
        t = asof(t.with_columns(pl.col("last_day").fill_null(-1)), L, k, "last_day", f"Mlast_{k}", strict=False)
    t = t.with_columns(pl.when(pl.col("last_day") < 0).then(None).otherwise(pl.col("last_day")).alias("last_day"))
    # same issuer, same tenor bucket: last daily median strictly before t
    iss = h.group_by("ikey", "day").agg(pl.col("spread_bp").median().alias("lvl"))
    t = asof(t, iss, "ikey", "day_m1", "S_iss", strict=False)
    # matrix level at the issuer-info day
    Lk = levels(h, "key")
    t = asof(t.with_columns(pl.col("S_iss_day").fill_null(-1)), Lk, "key", "S_iss_day", "Miss_key", strict=False)

    z = C.zero_at(C.load_curve(), t["date"].to_numpy(), t["tau_y"].to_numpy(), lag) * 100.0
    t = t.with_columns(pl.Series("zref", z))

    M_now = pl.coalesce("M_key", "M_seg", "M_mkt")
    move = pl.coalesce(pl.col("M_key") - pl.col("Mlast_key"), pl.col("M_seg") - pl.col("Mlast_seg"),
                       pl.col("M_mkt") - pl.col("Mlast_mkt"), pl.lit(0.0))
    b2 = pl.col("zref") + M_now
    b3 = pl.col("zref") + pl.col("s_last") + move
    iss_ok = (pl.col("S_iss_day").is_not_null() & (pl.col("S_iss_day") >= 0)
              & (pl.col("day") - pl.col("S_iss_day") <= ISSUER_MAX_AGE)
              & (pl.col("last_day").is_null() | (pl.col("S_iss_day") > pl.col("last_day"))))
    nw_iss = pl.col("zref") + pl.col("S_iss") + pl.coalesce(pl.col("M_key") - pl.col("Miss_key"), pl.lit(0.0))
    t = t.with_columns(
        pl.coalesce(pl.col("y_last"), b2).alias("B0"),
        pl.coalesce(pl.col("zref") + pl.col("s_last"), b2).alias("B1"),
        b2.alias("B2"),
        pl.coalesce(b3, b2).alias("B3"),
        pl.when(iss_ok).then(nw_iss).otherwise(pl.coalesce(b3, b2)).alias("NW"),
        (pl.col("day") - pl.col("last_day")).alias("gap"),
        C.fold_of(pl.col("date")).alias("fold"),
    ).with_columns(C.gap_bucket(pl.col("gap")).alias("bucket"))
    return t.filter(pl.col("zref").is_not_null() & pl.col("zref").is_not_nan())


def with_intervals(t: pl.DataFrame, col: str, window: int) -> pl.DataFrame:
    mu = t[col].to_numpy()
    y = t["y"].to_numpy()
    q = C.online_conformal(t["day"].to_numpy(), t["bucket"].to_numpy(), np.abs(y - mu), window)
    q90, q95 = q[0.10], np.maximum(q[0.05], q[0.10])
    return t.select("isin", "date", "day", "fold", "bucket", "y").with_columns(
        pl.Series("mu", mu), pl.Series("lo90", mu - q90), pl.Series("hi90", mu + q90),
        pl.Series("lo95", mu - q95), pl.Series("hi95", mu + q95))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lag", type=int, default=1)
    ap.add_argument("--window", type=int, default=250)
    ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    t = build(a.lag)
    print(f"rows {t.height}, test rows {t.filter(pl.col('fold').str.starts_with('F')).height}, build {time.time()-t0:.1f}s")
    print(t.filter(pl.col("fold").str.starts_with("F"))["bucket"].value_counts().sort("bucket"))
    inc = None
    for b in ("B0", "B1", "B2", "B3", "NW"):
        r = with_intervals(t, b, a.window)
        r.write_parquet(C.OUT / f"pred_{b}_lag{a.lag}.parquet") if C.OUT.exists() else None
        C.evaluate(r, f"{b}_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
                   notes=f"baseline {b}; mondrian gap-bucket conformal W={a.window}; p vs B3" if inc is not None else
                   f"baseline {b}; mondrian gap-bucket conformal W={a.window}")
        if b == "B3":
            inc = r


if __name__ == "__main__":
    main()
