"""Residual corrector on top of a stacked model (default C3): a LightGBM regression of the point residual
y - mu on features known before t, then the same conformal layer as combo.py on the corrected residuals.

Features for row (t, isin) use only rows dated < t: the bond's own last two residuals and curve move since its
last trade, the issuer's and the market's residuals on earlier sessions, issuer activity, plus static terms and
the base model's own state at t (blend weight, filter sigmas, own-pool disagreement).

Hyperparameters are chosen on the selection period only (fit 2022, validate 2023). Test folds F1..F6 are then
predicted walk-forward, either refitting on all rows dated before each fold (--mode expanding) or with one
model fitted on rows <= BURN_IN_END (--mode frozen). Rows in 2023 get the out-of-sample 2022-fit correction and
rows in 2022 none (--burn-corr none: no correction on or before BURN_IN_END), so the conformal windows only ever see out-of-sample corrected scores.
`python gbdt.py --base C3 --name C4 --mode expanding [--log]`."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time

import lightgbm as lgb
import numpy as np
import polars as pl

import common as C
import metrics as M
from combo import conformal_layer
from l2_eval import prepare

SEL_FIT_END, SEL_END = dt.date(2022, 12, 31), C.BURN_IN_END
FEATS = ["gap", "tau_y", "coupon_pct", "tier", "tf", "w", "sig_base", "lsig_ratio", "own_pool", "spr_hat",
         "r1", "r2", "dz_own", "iss_r", "iss_age", "iss_n5", "mkt_r1", "mkt_r5", "bucket_i"]
GRID = [dict(objective=o, num_leaves=nl, min_data_in_leaf=md, learning_rate=0.03, feature_fraction=0.8,
             bagging_fraction=0.8, bagging_freq=1, lambda_l2=1.0)
        for o in ("huber", "l1", "l2") for nl in (15, 63) for md in (100, 400)]
EXTRA = ["freq60"]  # optional features (--extra); FEATS is the frozen C4 list
USE = list(FEATS)
BASE = dict(verbose=-1, seed=0, deterministic=True, force_row_wise=True, num_threads=4)


def day_lookup(day: np.ndarray, val: np.ndarray, at: np.ndarray, back: int) -> tuple[np.ndarray, np.ndarray]:
    """For each target day in `at`: mean of val over source days in [at-back, at-1] and their row count."""
    order = np.argsort(day, kind="stable"); d, v = day[order], val[order]
    cs = np.concatenate([[0.0], np.cumsum(v)])
    lo, hi = np.searchsorted(d, at - back), np.searchsorted(d, at)
    n = hi - lo
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, (cs[hi] - cs[lo]) / np.maximum(n, 1), np.nan), n


def features(base: str, lag: int) -> pl.DataFrame:
    gap = prepare(lag).select("isin", "date", "gap")  # model_spec §5 gap (sessions since last usable own row)
    return features_from(pl.read_parquet(C.OUT / f"pred_{base}_lag{lag}.parquet"), gap)


def features_from(r: pl.DataFrame, gap: pl.DataFrame) -> pl.DataFrame:
    """Features of every row of r (the score rows: isin, date, day, bucket, y, zref, mu, mu_own, sig_own, mu_pool,
    sig_pool, w) from rows of r dated before each row; gap = (isin, date, gap)."""
    p = C.load_panel().select("isin", "date", "issuer_code", "credit_tier", "tax_free", "tau_y", "coupon_pct")
    r = r.drop([c for c in ("credit_tier", "tax_free", "gap") if c in r.columns])
    t = r.join(p, on=["isin", "date"], how="left").join(gap, on=["isin", "date"], how="left").with_columns(
        sig_base=pl.col("w") * pl.col("sig_own").fill_null(0) + (1 - pl.col("w")) * pl.col("sig_pool"),
        res=pl.col("y") - pl.col("mu")).sort("isin", "date")
    t = t.with_columns(
        r1=pl.col("res").shift(1).over("isin"), r2=pl.col("res").shift(2).over("isin"),
        dz_own=pl.col("zref") - pl.col("zref").shift(1).over("isin"),
        gap=pl.col("gap").cast(pl.Float64),
        lsig_ratio=(pl.col("sig_own") / pl.col("sig_pool")).log(),
        own_pool=pl.col("mu_own") - pl.col("mu_pool"), spr_hat=pl.col("mu") - pl.col("zref"),
        tier=pl.col("credit_tier").cast(pl.Float64), tf=pl.col("tax_free").cast(pl.Float64),
        bucket_i=pl.col("bucket").replace_strict({"cold": 0, "cold_issuer": 0, "g1": 1, "g2-5": 2, "g6-20": 3,
                                                  "g21-60": 4, "g61+": 5}, default=0, return_dtype=pl.Float64))
    day, res = t["day"].to_numpy(), t["res"].to_numpy()
    mkt1, _ = day_lookup(day, res, day, 1); mkt5, _ = day_lookup(day, res, day, 5)
    iss_r = np.full(t.height, np.nan); iss_age = np.full(t.height, np.nan); iss_n5 = np.zeros(t.height)
    for idx in t.with_row_index("i").group_by("issuer_code").agg("i")["i"]:
        ii = idx.to_numpy(); d, v = day[ii], res[ii]
        o = np.argsort(d, kind="stable"); d, v, io = d[o], v[o], ii[o]
        ud, inv = np.unique(d, return_inverse=True)
        dm = np.bincount(inv, weights=v) / np.bincount(inv)
        k = np.searchsorted(ud, d) - 1  # latest issuer session strictly before the row's day
        ok = k >= 0
        iss_r[io[ok]] = dm[k[ok]]; iss_age[io[ok]] = (d - ud[np.maximum(k, 0)])[ok]
        iss_n5[io] = np.searchsorted(d, d) - np.searchsorted(d, d - 5)
    # freq60: the ISIN's score rows with day in [t - 60, t - 1]
    freq = np.zeros(t.height)
    for idx in t.with_row_index("i").group_by("isin").agg("i")["i"]:
        ii = idx.to_numpy(); d = day[ii]; o = np.argsort(d, kind="stable"); d, io = d[o], ii[o]
        freq[io] = np.searchsorted(d, d) - np.searchsorted(d, d - 60)
    return t.with_columns(pl.Series("freq60", freq), pl.Series("mkt_r1", mkt1), pl.Series("mkt_r5", mkt5), pl.Series("iss_r", iss_r),
                          pl.Series("iss_age", iss_age), pl.Series("iss_n5", iss_n5)).sort("day", "isin")


def fit(x: pl.DataFrame, params: dict, rounds: int) -> lgb.Booster:
    return lgb.train({**BASE, **params}, lgb.Dataset(x.select(USE).to_numpy(), x["res"].to_numpy(),
                                                     feature_name=USE, free_raw_data=False), num_boost_round=rounds)


def select(t: pl.DataFrame) -> tuple[dict, int, list]:
    tr = t.filter(pl.col("date") <= SEL_FIT_END); va = t.filter(pl.col("date").is_between(SEL_FIT_END + dt.timedelta(1), SEL_END))
    yv = va["res"].to_numpy(); base_mae = float(np.mean(np.abs(yv)))
    log, best = [], (np.inf, None, 0)
    for g in GRID:
        b = lgb.train({**BASE, **g, "metric": "l1"}, lgb.Dataset(tr.select(USE).to_numpy(), tr["res"].to_numpy()),
                      num_boost_round=1500, valid_sets=[lgb.Dataset(va.select(USE).to_numpy(), yv)],
                      callbacks=[lgb.early_stopping(100, verbose=False)])
        mae = float(np.mean(np.abs(yv - b.predict(va.select(USE).to_numpy(), num_iteration=b.best_iteration))))
        log.append({**g, "rounds": b.best_iteration, "mae_2023": round(mae, 4)})
        if mae < best[0]:
            best = (mae, g, max(b.best_iteration, 1))
    print(f"selection 2023: base MAE {base_mae:.4f}, best {best[0]:.4f} {best[1]} rounds={best[2]}")
    return best[1], best[2], log + [{"base_mae_2023": round(base_mae, 4)}]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="C3"); ap.add_argument("--name", default="C4")
    ap.add_argument("--mode", default="expanding", choices=["expanding", "frozen"])
    ap.add_argument("--burn-corr", default="oos", choices=["oos", "none"],
                    help="2023 rows: out-of-sample 2022-fit correction, or none (no correction on or before BURN_IN_END)")
    ap.add_argument("--lag", type=int, default=0); ap.add_argument("--log", action="store_true")
    ap.add_argument("--extra", nargs="*", default=[], choices=EXTRA, help="features added to the C4 list")
    a = ap.parse_args()
    USE[:] = FEATS + a.extra
    t0 = time.time()
    t = features(a.base, a.lag)
    params, rounds, sel_log = select(t)
    corr = np.zeros(t.height)
    m23 = (t["date"] > SEL_FIT_END) & (t["date"] <= SEL_END)
    if a.burn_corr == "oos":
        corr[m23.to_numpy()] = fit(t.filter(t["date"] <= SEL_FIT_END), params, rounds).predict(t.filter(m23).select(USE).to_numpy())
    frozen = fit(t.filter(pl.col("date") <= SEL_END), params, rounds) if a.mode == "frozen" else None
    for name, lo, hi in C.FOLDS:
        m = t["date"].is_between(lo, hi).to_numpy()
        mdl = frozen if frozen is not None else fit(t.filter(pl.col("date") < lo), params, rounds)
        corr[m] = mdl.predict(t.filter(pl.col("date").is_between(lo, hi)).select(USE).to_numpy())
    imp = dict(zip(USE, (mdl.feature_importance("gain") / mdl.feature_importance("gain").sum()).round(3).tolist()))
    print("gain share (last model):", dict(sorted(imp.items(), key=lambda kv: -kv[1])))
    u = t.with_columns(pl.Series("corr", corr)).with_columns(mu=pl.col("mu") + pl.col("corr"), sigma=pl.col("sig_base"))
    u, mu, sig, q90, q95 = conformal_layer(u, "bucket_risk", 500, 0.01, 0.01, 10)
    out = u.select("isin", "date", "day", "fold", "bucket", "group", "y", "zref", "corr").with_columns(
        pl.Series("mu", mu), pl.Series("sigma", sig), pl.Series("q90", q90), pl.Series("q95", q95),
        pl.Series("lo90", mu - q90 * sig), pl.Series("hi90", mu + q90 * sig),
        pl.Series("lo95", mu - q95 * sig), pl.Series("hi95", mu + q95 * sig))
    out.write_parquet(C.OUT / f"pred_{a.name}_lag{a.lag}.parquet")
    u.select("isin", "date", *dict.fromkeys(FEATS + EXTRA + USE), "corr").write_parquet(C.OUT / f"feat_{a.name}_lag{a.lag}.parquet")
    if frozen is not None:
        (C.OUT / f"{a.name}_model.json").write_text(json.dumps(frozen.dump_model(), indent=0))
        frozen.save_model(str(C.OUT / f"{a.name}_model.txt"))
    (C.OUT / f"{a.name}_gbdt.json").write_text(json.dumps({"features": USE, "params": params, "rounds": rounds, "mode": a.mode,
                                                           "selection": sel_log, "gain_share": imp}, indent=1))
    inc = pl.read_parquet(C.OUT / f"pred_{a.base}_lag{a.lag}.parquet")
    # paired block bootstrap vs the base on MAE and CRPS (winkler90 p comes from evaluate)
    j = out.filter(pl.col("fold").str.starts_with("F")).join(
        inc.select("isin", "date", pl.col("mu").alias("bmu"), pl.col("sigma").alias("bsig")), on=["isin", "date"])
    y = j["y"].to_numpy()
    pm = M.block_bootstrap_pvalue(np.abs(y - j["mu"].to_numpy()), np.abs(y - j["bmu"].to_numpy()), j["day"].to_numpy())
    pc = M.block_bootstrap_pvalue(M.crps_gaussian(y, j["mu"].to_numpy(), j["sigma"].to_numpy()),
                                  M.crps_gaussian(y, j["bmu"].to_numpy(), j["bsig"].to_numpy()), j["day"].to_numpy())
    extra = f"MAE diff {pm[0]:.3f} p={pm[1]:.4f}; CRPS diff {pc[0]:.3f} p={pc[1]:.4f}"
    print(extra)
    C.evaluate(out, f"{a.name}_lag{a.lag}", log=a.log, run_s=time.time() - t0, incumbent=inc,
               notes=f"LightGBM residual corrector on {a.base} ({a.mode}; burn_corr={a.burn_corr}; {params['objective']} leaves={params['num_leaves']} "
                     f"min_leaf={params['min_data_in_leaf']} rounds={rounds}; chosen on 2023) + same conformal layer; "
                     f"{extra}; winkler p vs {a.base}_lag{a.lag}")


if __name__ == "__main__":
    main()
