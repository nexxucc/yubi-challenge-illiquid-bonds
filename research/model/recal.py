"""Conformal-layer variants on top of C4's corrected point forecast, chosen on the 2023 selection period only.

Step 1: Mondrian groups bucket_risk (R34 pooled) vs bucket_risk4 (R3, R4 separate), default settings.
Step 2: on the step-1 grouping, grid over ACI gamma, window, regime short window and multiplier clamp.
Rule: among variants whose 2023 coverage reaches the floor at 90 and 95 %, take the lowest 2023 winkler90; error if
none does. Floor: step 1 the incumbent grouping's own 2023 coverage (default settings are below nominal 95 % in
2023), step 2 nominal (0.90, 0.95).
Both choices are written (pred_<name>grid = step 2, pred_<name> = step 1 with default settings) and scored on
F1..F6 against C4; the step-2 variant failed the adoption gate (coverage below nominal on the test folds).
`python recal.py --name C5 [--lag 0] [--log]`."""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import time

import numpy as np
import polars as pl

import common as C
import metrics as M
from combo import conformal_layer

SEL = (dt.date(2023, 1, 1), dt.date(2023, 12, 31))
DEFAULT = dict(mondrian="bucket_risk", window=500, gamma=0.01, regime=10, clip=(0.7, 2.0))


def inputs(base: str, lag: int) -> pl.DataFrame:
    r = pl.read_parquet(C.OUT / f"pred_{base}_lag{lag}.parquet").select("isin", "date", "day", "fold", "bucket", "y", "zref", "mu")
    f = pl.read_parquet(C.OUT / f"feat_{base}_lag{lag}.parquet").select("isin", "date", pl.col("sig_base").alias("sigma"))
    p = C.load_panel().select("isin", "date", "credit_tier", "tax_free")
    return r.join(f, on=["isin", "date"]).join(p, on=["isin", "date"], how="left")


def run(t: pl.DataFrame, v: dict) -> pl.DataFrame:
    u, mu, sig, q90, q95 = conformal_layer(t, v["mondrian"], v["window"], v["gamma"], 0.01, v["regime"], v["clip"])
    return u.select("isin", "date", "day", "fold", "bucket", "group", "y", "zref", "credit_tier").with_columns(
        pl.Series("mu", mu), pl.Series("sigma", sig), pl.Series("q90", q90), pl.Series("q95", q95),
        pl.Series("lo90", mu - q90 * sig), pl.Series("hi90", mu + q90 * sig),
        pl.Series("lo95", mu - q95 * sig), pl.Series("hi95", mu + q95 * sig))


def sel_score(r: pl.DataFrame) -> dict:
    s = r.filter(pl.col("date").is_between(*SEL))
    y = s["y"].to_numpy()
    c90 = (y >= s["lo90"].to_numpy()) & (y <= s["hi90"].to_numpy())
    c95 = (y >= s["lo95"].to_numpy()) & (y <= s["hi95"].to_numpy())
    t4 = (s["credit_tier"] == 4).to_numpy()
    return {"w90": float(np.mean(M.winkler(y, s["lo90"].to_numpy(), s["hi90"].to_numpy(), 0.10))),
            "c90": float(c90.mean()), "c95": float(c95.mean()), "c90_t4": float(c90[t4].mean()), "c90_t3": float(c90[~t4 & (s["credit_tier"] == 3).to_numpy()].mean())}


def pick(rows: list[tuple[dict, dict]], floor: tuple[float, float]) -> tuple[dict, dict]:
    """Lowest 2023 winkler90 among variants with 2023 coverage >= floor (90 %, 95 %); error if none qualifies."""
    ok = [x for x in rows if x[1]["c90"] >= floor[0] and x[1]["c95"] >= floor[1]]
    if not ok:
        raise ValueError(f"no variant reaches 2023 coverage {floor}: " + "; ".join(
            f"{v} c90={s['c90']:.4f} c95={s['c95']:.4f}" for v, s in rows))
    return min(ok, key=lambda x: x[1]["w90"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="C4"); ap.add_argument("--name", default="C5")
    ap.add_argument("--lag", type=int, default=0); ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    t = inputs(a.base, a.lag)
    rows = []
    for m in ("bucket_risk", "bucket_risk4"):
        v = {**DEFAULT, "mondrian": m}; s = sel_score(run(t, v)); rows.append((v, s))
        print("step1", m, {k: round(x, 4) for k, x in s.items()})
    # step 1 compares groupings at the incumbent's settings, which are below nominal 95 % in 2023 (.9476):
    # a grouping qualifies if it does not lower the incumbent grouping's 2023 coverage at either level
    v1, _ = pick(rows, (rows[0][1]["c90"], rows[0][1]["c95"]))
    grid = []
    for g, w, rg, clip in itertools.product((0.005, 0.01, 0.02), (250, 500), (0, 5, 10, 20), ((0.7, 2.0), (0.5, 3.0))):
        if rg == 0 and clip != (0.7, 2.0):
            continue
        v = {**v1, "gamma": g, "window": w, "regime": rg, "clip": clip}
        s = sel_score(run(t, v)); grid.append((v, s))
        print("step2", g, w, rg, clip, {k: round(x, 4) for k, x in s.items()})
    best, bs = pick(grid, (0.90, 0.95))
    print("step2 chosen on 2023:", best, {k: round(x, 4) for k, x in bs.items()})
    inc = pl.read_parquet(C.OUT / f"pred_{a.base}_lag{a.lag}.parquet")
    # the step-2 choice under-covered on F1..F6 (0.897 / 0.948), so it failed the adoption gate: kept as a
    # logged tried-and-dropped row (<name>grid); <name> itself is the step-1 choice with default settings
    s1 = dict(zip(("bucket_risk", "bucket_risk4"), rows))[v1["mondrian"]][1]
    for name, v, s in ((f"{a.name}grid", best, bs), (a.name, v1, s1)):
        r = run(t, v)
        r.write_parquet(C.OUT / f"pred_{name}_lag{a.lag}.parquet")
        C.evaluate(r, f"{name}_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
                   notes=f"{a.base} point forecast; conformal {v}; chosen on 2023 (w90={s['w90']:.2f} c90={s['c90']:.4f} "
                         f"c95={s['c95']:.4f} c90_t4={s['c90_t4']:.4f}); winkler p vs {a.base}_lag{a.lag}")

if __name__ == "__main__":
    main()
