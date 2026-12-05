"""C6 candidates: C5 + (a) asymmetric conformal intervals and/or (b) recent own trading frequency (freq60).

(a) Asymmetric split conformal (signed-score variant, cf. Romano, Patterson and Candes 2019, CQR with separate
    lower/upper quantiles): signed score z = (y - mu) / sigma per Mondrian group; upper quantile of z and of -z,
    each at miscoverage alpha/2, each with its own ACI state adapting against its own shipped quantile; 95 % sides
    are floored at the 90 % sides; side quantiles are floored at 0 so the point stays inside the interval.
(b) freq60 = the ISIN's score rows in [t - 60, t - 1]: as a corrector feature (point model C4f, gbdt.py --extra
    freq60), as a conformal group dimension (f0, f1-3, f4-15, f16+), or as an online sigma scale per frequency
    bucket (median |score| of the bucket / pooled median over the conformal window, clamped to [0.7, 2]).

Every choice is made on 2023 rows only: among variants whose 2023 coverage at 90 and 95 % is at least C5's 2023
coverage (floor fixed before running), take the lowest 2023 winkler90; error if none qualifies.
`python c6.py [--lag 0] [--log]`."""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import time

import numpy as np
import polars as pl

import common as C
import metrics as M
from calib import aci
from combo import mondrian_group, regime_multiplier

SEL = (dt.date(2023, 1, 1), dt.date(2023, 12, 31))
W, GAMMA, SHIFT, REGIME = 500, 0.01, 0.01, 10


def freq_bucket(f: pl.Expr) -> pl.Expr:
    return (pl.when(f <= 0).then(pl.lit("f0")).when(f <= 3).then(pl.lit("f1-3"))
            .when(f <= 15).then(pl.lit("f4-15")).otherwise(pl.lit("f16+")))


def freq_scale(day, fb, score, window, lo=0.7, hi=2.0, min_n=50) -> np.ndarray:
    """Per row: median score of rows in the same frequency bucket over [t - window, t - 1] / pooled median."""
    o = np.argsort(day, kind="stable"); d, s, b = day[o], score[o], fb[o]
    m = np.ones(day.size)
    for u in np.unique(day):
        i0, i1 = np.searchsorted(d, u - window), np.searchsorted(d, u)
        if i1 - i0 < min_n:
            continue
        med = np.median(s[i0:i1]); sel = day == u
        for k in np.unique(fb[sel]):
            sk = s[i0:i1][b[i0:i1] == k]
            if sk.size >= min_n and med > 0:
                m[sel & (fb == k)] = np.clip(np.median(sk) / med, lo, hi)
    return m


def side_q(day, grp, z, alpha, floor=None):
    """ACI quantile of signed score z at miscoverage alpha, floored, with group-then-pooled fallback (< 50 scores)."""
    q = aci(day, grp, z, W, alpha, GAMMA, floor=floor)
    fb = C.online_conformal(day, grp, z, W, alphas=(alpha,))[alpha]
    q = np.where(np.isfinite(q), q, fb)
    return np.maximum(q, floor) if floor is not None else q


def conformal(t: pl.DataFrame, mondrian: str, asym: bool, freq: str) -> pl.DataFrame:
    g = mondrian_group(pl.col("bucket"), pl.col("credit_tier"), pl.col("tax_free"), mondrian)
    if freq == "group":
        g = pl.concat_str(g, freq_bucket(pl.col("freq60")), separator="|")
    t = t.with_columns(g.alias("group"), freq_bucket(pl.col("freq60")).alias("fb")).sort("day")
    day, grp = t["day"].to_numpy(), t["group"].to_numpy()
    mu, sig, y = t["mu"].to_numpy(), t["sigma"].to_numpy(), t["y"].to_numpy()
    score = np.abs(y - mu) / sig
    if freq == "scale":
        sig = sig * freq_scale(day, t["fb"].to_numpy(), score, W); score = np.abs(y - mu) / sig
    sig = sig * regime_multiplier(day, score, REGIME, W)
    a90, a95 = 0.10 - SHIFT, 0.05 - SHIFT / 2
    if asym:
        z = (y - mu) / sig
        hi90 = np.maximum(side_q(day, grp, z, a90 / 2), 0.0); lo90 = np.maximum(side_q(day, grp, -z, a90 / 2), 0.0)
        hi95 = side_q(day, grp, z, a95 / 2, floor=hi90); lo95 = side_q(day, grp, -z, a95 / 2, floor=lo90)
    else:
        e = np.abs(y - mu) / sig
        hi90 = lo90 = side_q(day, grp, e, a90); hi95 = lo95 = side_q(day, grp, e, a95, floor=hi90)
    return t.with_columns(pl.Series("sigma", sig), pl.Series("lo90", mu - lo90 * sig), pl.Series("hi90", mu + hi90 * sig),
                          pl.Series("lo95", mu - lo95 * sig), pl.Series("hi95", mu + hi95 * sig),
                          pl.Series("qlo90", lo90), pl.Series("qhi90", hi90), pl.Series("qlo95", lo95), pl.Series("qhi95", hi95))


def inputs(base: str, lag: int) -> pl.DataFrame:
    r = pl.read_parquet(C.OUT / f"pred_{base}_lag{lag}.parquet").select("isin", "date", "day", "fold", "bucket", "y", "zref", "mu")
    f = pl.read_parquet(C.OUT / f"feat_{base}_lag{lag}.parquet").select("isin", "date", "freq60", pl.col("sig_base").alias("sigma"))
    p = C.load_panel().select("isin", "date", "credit_tier", "tax_free")
    return r.join(f, on=["isin", "date"]).join(p, on=["isin", "date"], how="left")


def stats(r: pl.DataFrame) -> dict:
    y = r["y"].to_numpy()
    lo90, hi90, lo95, hi95 = (r[c].to_numpy() for c in ("lo90", "hi90", "lo95", "hi95"))
    return {"n": r.height, "w90": float(np.mean(M.winkler(y, lo90, hi90, 0.10))),
            "c90": float(np.mean((y >= lo90) & (y <= hi90))), "c95": float(np.mean((y >= lo95) & (y <= hi95))),
            "up90": float(np.mean(y > hi90)), "dn90": float(np.mean(y < lo90)),
            "up95": float(np.mean(y > hi95)), "dn95": float(np.mean(y < lo95))}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--lag", type=int, default=0); ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    res = []
    for base, asym, freq in itertools.product(("C4", "C4f"), (False, True), ("none", "group", "scale")):
        r = conformal(inputs(base, a.lag), "bucket_risk4", asym, freq)
        s = stats(r.filter(pl.col("date").is_between(*SEL)))
        res.append(((base, asym, freq), s, r))
        print("2023", base, "asym" if asym else "sym", freq, {k: round(v, 4) for k, v in s.items()}, flush=True)
    c5 = res[0][1]  # (C4, sym, none) = C5
    floor = (c5["c90"], c5["c95"])
    ok = [x for x in res if x[1]["c90"] >= floor[0] and x[1]["c95"] >= floor[1]]
    if not ok:
        raise SystemExit(f"no variant reaches C5's 2023 coverage {floor}")
    best = min(ok, key=lambda x: x[1]["w90"])
    print("chosen on 2023:", best[0], {k: round(v, 4) for k, v in best[1].items()})
    inc = res[0][2]
    for key, s, r in res:
        test = stats(r.filter(pl.col("fold").str.starts_with("F")))
        print("test", key, {k: round(v, 4) for k, v in test.items()})
    r = best[2]
    r.write_parquet(C.OUT / f"pred_C6_lag{a.lag}.parquet")
    C.evaluate(r, f"C6_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
               notes=f"C6 candidate chosen on 2023 among 12 (point C4/C4f x sym/asym x freq none/group/scale): {best[0]}; "
                     f"2023 w90={best[1]['w90']:.2f} c90={best[1]['c90']:.4f} c95={best[1]['c95']:.4f}; winkler p vs C5_lag{a.lag}")


if __name__ == "__main__":
    main()
