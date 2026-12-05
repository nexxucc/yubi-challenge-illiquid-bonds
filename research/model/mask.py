"""Gap-matched pseudo-illiquid masking robustness check for C2/C3/C5 vs B1 (C5 also vs C3 on the same targets).

Targets: in each test fold, 30 % of usable trades with an earlier own usable trade are candidates;
each gets mask_gap g drawn from own-trade gaps >= 6 observed before the fold (minus 5-day purge),
restricted to draws that leave >= 1 visible own trade. At most ONE target per ISIN overall
(first in time), so masked windows never overlap. All masked windows are applied at once: the
ISIN's usable rows with day in (t - g, t) neither update any filter nor get scored. Hiding them
from the issuer filter as well makes the check slightly conservative.

Everything is recomputed on the masked data set (hidden rows are neither filter updates nor conformal
scores): both Kalman filters, the blend, for C5 the residual corrector's features (from visible rows only; the
frozen tree model itself is not refitted), the regime multiplier and the Mondrian ACI quantiles, and
for B1 the carry prediction (last visible own spread + z) with its per-bucket online quantile (W=250, scores
only of rows with an own last spread). Blend weights are the main-run 2023 weights (no test data).

Usage: uv run python mask.py [--model C3] [--lag 0] [--log]
"""

from __future__ import annotations

import argparse
import json
import time

import lightgbm as lgb
import numpy as np
import polars as pl

import common as C
import metrics as M
from combo import conformal_layer
from gbdt import FEATS, features_from
from l2 import L2Params, run_filter
from l2_eval import fallback_matrix, prepare

SEED = 20261205


def targets(p: pl.DataFrame) -> pl.DataFrame:
    rng = np.random.default_rng(SEED)
    u = p.filter(pl.col("use")).sort("isin", "day").with_columns(
        pl.col("day").shift(1).over("isin").alias("prev"), pl.col("day").min().over("isin").alias("first"))
    out = []
    for name, a, b in C.FOLDS:
        f0 = int(p.filter(pl.col("date") >= a)["day"].min())
        hist = u.filter((pl.col("day") <= f0 - 6) & pl.col("prev").is_not_null())
        gaps = np.sort((hist["day"] - hist["prev"]).to_numpy())
        gaps = gaps[gaps >= 6]
        if gaps.size == 0:
            continue
        cand = u.filter(pl.col("date").is_between(a, b) & pl.col("prev").is_not_null())
        cand = cand.filter(pl.Series(rng.random(cand.height) < 0.3))
        room = (cand["day"] - cand["first"]).to_numpy()
        n_ok = np.searchsorted(gaps, room, side="left")  # g < room keeps >= 1 visible own trade
        pick = gaps[np.minimum((rng.random(cand.height) * n_ok).astype(np.int64), len(gaps) - 1)]
        out.append(cand.with_columns(pl.Series("g", pick)).filter(pl.Series(n_ok > 0))
                   .select("isin", "date", "day", "g", pl.lit(name).alias("tfold")))
    t = pl.concat(out).sort("day", "isin").unique("isin", keep="first", maintain_order=True)
    return t.with_columns((pl.col("day") - pl.col("g")).alias("visible_to"))


def _agg():
    return [pl.len().alias("n"), pl.col("c").mean().alias("cov90"), pl.col("cb").mean().alias("cov90_B1"),
            pl.col("c95").mean().alias("cov95"), pl.col("cb95").mean().alias("cov95_B1"), pl.col("ae").mean().alias("mae"),
            pl.col("aeb").mean().alias("mae_B1"), pl.col("wk").mean().alias("wk"), pl.col("wkb").mean().alias("wk_B1")]


def run_c2(p: pl.DataFrame, own_par, pool_par) -> pl.DataFrame:
    pool = fallback_matrix(run_filter(p, pool_par)).select("isin", "date", pl.col("s_hat").alias("s_pool"),
                                                         pl.col("var_obs").alias("v_pool"), "bucket")
    own = fallback_matrix(run_filter(p.with_columns(pl.col("isin").alias("ik")), own_par)).select(
        "isin", "date", pl.col("s_hat").alias("s_own"), pl.col("var_obs").alias("v_own"))
    return pool.join(own, on=["isin", "date"], how="left")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--log", action="store_true")
    ap.add_argument("--model", default="C3", choices=["C2", "C3", "C5"]); ap.add_argument("--lag", type=int, default=0)
    a = ap.parse_args()
    M_ = a.model
    t0 = time.time()
    own_par = L2Params(**json.load(open(C.OUT / "L2own_params.json")))
    pool_par = L2Params(**json.load(open(C.OUT / "L2slope_params.json")))
    weights = json.load(open(C.OUT / f"{'C3' if M_ == 'C5' else M_}_weights.json"))
    p = prepare(a.lag)
    tg = targets(p)
    print("targets", tg.height, tg.group_by("tfold").len().sort("tfold").to_dict(as_series=False))
    # hidden rows: same isin, visible_to < day < target day
    hid = p.join(tg.select("isin", pl.col("day").alias("tday"), "visible_to"), on="isin").filter(
        (pl.col("day") > pl.col("visible_to")) & (pl.col("day") < pl.col("tday"))).select("isin", "day", pl.lit(True).alias("hidden"))
    pm = p.join(hid, on=["isin", "day"], how="left").with_columns(pl.col("hidden").fill_null(False))
    pm = pm.with_columns((pl.col("use") & ~pl.col("hidden")).alias("use"))
    # recompute own gap / bucket under masking
    own = pm.filter(pl.col("use")).select("isin", pl.col("day").alias("ld"))
    pm = pm.drop("last_day", "gap", "bucket").sort("day").join_asof(own.sort("ld"), left_on="day", right_on="ld", by="isin",
                                                                     strategy="backward", allow_exact_matches=False)
    pm = pm.with_columns((pl.col("day") - pl.col("ld")).alias("gap")).with_columns(C.gap_bucket(pl.col("gap")).alias("bucket"))
    print(f"hidden rows {hid.height}; running filters...")
    res = run_c2(pm, own_par, pool_par)
    # full masked data set: every non-hidden row is a score row (as in the main run)
    f = pm.filter(~pl.col("hidden")).select("isin", "date", "day", "y", "zref", "credit_tier", "tax_free").join(res, on=["isin", "date"])
    w = f["bucket"].replace_strict(weights, default=0.0, return_dtype=pl.Float64)
    f = f.with_columns(pl.when(pl.col("s_own").is_null()).then(0.0).otherwise(w).alias("w")).with_columns(
        (pl.col("zref") + pl.col("w") * pl.col("s_own").fill_null(0) + (1 - pl.col("w")) * pl.col("s_pool")).alias("mu"),
        (pl.col("w") * pl.col("v_own").sqrt().fill_null(0) + (1 - pl.col("w")) * pl.col("v_pool").sqrt()).alias("sigma"))
    ref = None
    if M_ == "C5":
        # C3 on the same masked data, for the paired comparison
        c3, mu3, sig3, q3, q3b = conformal_layer(f, "bucket_risk", 500, 0.01, 0.01, 10)
        ref = c3.select("isin", "date").with_columns(pl.Series("lo3", mu3 - q3 * sig3), pl.Series("hi3", mu3 + q3 * sig3))
        r = f.select("isin", "date", "day", "bucket", "y", "zref", "mu", "w",
                     mu_own=pl.col("zref") + pl.col("s_own"), sig_own=pl.col("v_own").sqrt(),
                     mu_pool=pl.col("zref") + pl.col("s_pool"), sig_pool=pl.col("v_pool").sqrt())
        ft = features_from(r, pm.filter(~pl.col("hidden")).select("isin", "date", "gap"))
        corr = lgb.Booster(model_file=str(C.OUT / "C4_model.txt")).predict(ft.select(FEATS).to_numpy())
        ft = ft.select("isin", "date", pl.when(pl.col("date") > C.BURN_IN_END).then(pl.Series(corr)).otherwise(0.0).alias("corr"))
        f = f.join(ft, on=["isin", "date"]).with_columns(pl.col("mu") + pl.col("corr"))
    mode = "bucket_risk4" if M_ == "C5" else "bucket_risk"
    f, mu, sig, q90, q95 = conformal_layer(f, mode, 500, 0.01, 0.01, 0 if M_ == "C2" else 10)
    f = f.with_columns(pl.Series("mu", mu), pl.Series("sigma", sig), pl.Series("q90", q90), pl.Series("q95", q95))
    if ref is not None:
        f = f.join(ref, on=["isin", "date"])
    # B1 on the masked data: last visible own usable spread (strictly before t) + z; per-bucket online quantile
    lastv = pm.filter(pl.col("use")).select("isin", pl.col("day").alias("vd"), pl.col("spread_bp").alias("s_last"))
    f = f.sort("day").join_asof(lastv.sort("vd"), left_on="day", right_on="vd", by="isin", strategy="backward",
                                allow_exact_matches=False).with_columns((pl.col("zref") + pl.col("s_last")).alias("mub"))
    eb = (f["y"] - f["mub"]).abs().fill_null(float("nan")).to_numpy()
    qb = C.online_conformal(f["day"].to_numpy(), f["bucket"].to_numpy(), eb, 250)
    f = f.with_columns(pl.Series("bq90", qb[0.10]), pl.Series("bq95", np.maximum(qb[0.05], qb[0.10])))
    x = tg.join(f, on=["isin", "date"]).with_columns(
        (pl.col("mu") - pl.col("q90") * pl.col("sigma")).alias("lo90"), (pl.col("mu") + pl.col("q90") * pl.col("sigma")).alias("hi90"),
        (pl.col("mu") - pl.col("q95") * pl.col("sigma")).alias("lo95"), (pl.col("mu") + pl.col("q95") * pl.col("sigma")).alias("hi95"))
    x = x.filter(pl.col("q90").is_finite() & pl.col("bq90").is_finite() & pl.col("mub").is_not_null())
    sc = M.score(x["y"], x["mu"], x["lo90"], x["hi90"], x["lo95"], x["hi95"], sigma=x["sigma"])
    sb = M.score(x["y"], x["mub"], x["mub"] - x["bq90"], x["mub"] + x["bq90"], x["mub"] - x["bq95"], x["mub"] + x["bq95"])
    _, pv = M.block_bootstrap_pvalue(M.per_row_loss(x["y"], x["lo90"], x["hi90"]),
                                     M.per_row_loss(x["y"], x["mub"] - x["bq90"], x["mub"] + x["bq90"]), x["day"].to_numpy())
    p3 = w3 = None
    if ref is not None:
        l3 = M.per_row_loss(x["y"], x["lo3"], x["hi3"])
        w3 = float(np.mean(l3))
        _, p3 = M.block_bootstrap_pvalue(M.per_row_loss(x["y"], x["lo90"], x["hi90"]), l3, x["day"].to_numpy())
        print(f"C3 masked (same targets) winkler90 {w3:.3f}; p({M_} < C3) = {p3:.4f}")
    print("masked n", x.height, "median mask gap", x["g"].median())
    print(f"{M_} masked", {k: round(v, 3) if isinstance(v, float) else v for k, v in sc.as_dict().items()})
    print("B1 masked", {k: round(v, 3) if isinstance(v, float) else v for k, v in sb.as_dict().items()}, "p(model better)", pv)
    lb = M.per_row_loss(x["y"], x["mub"] - x["bq90"], x["mub"] + x["bq90"])
    lm = M.per_row_loss(x["y"], x["lo90"], x["hi90"])
    x = x.with_columns(pl.Series("wk", lm), pl.Series("wkb", lb),
                       ((pl.col("y") >= pl.col("lo90")) & (pl.col("y") <= pl.col("hi90"))).alias("c"),
                       ((pl.col("y") >= pl.col("mub") - pl.col("bq90")) & (pl.col("y") <= pl.col("mub") + pl.col("bq90"))).alias("cb"),
                       ((pl.col("y") >= pl.col("lo95")) & (pl.col("y") <= pl.col("hi95"))).alias("c95"),
                       ((pl.col("y") >= pl.col("mub") - pl.col("bq95")) & (pl.col("y") <= pl.col("mub") + pl.col("bq95"))).alias("cb95"),
                       (pl.col("y") - pl.col("mu")).abs().alias("ae"), (pl.col("y") - pl.col("mub")).abs().alias("aeb"))
    tab = pl.concat([x.group_by("bucket").agg(*_agg()),
                     x.with_columns(pl.lit("ALL").alias("bucket")).group_by("bucket").agg(*_agg())]).sort("bucket")
    with pl.Config(tbl_rows=20, tbl_cols=20, tbl_width_chars=200):
        print(tab)
    md = [f"# Gap-matched masking robustness check: {M_} vs B1 (lag{a.lag})", "",
          f"Generated by `research/model/mask.py --model {M_}` (seed {SEED}). Targets: test-fold trades (2024H1-2026H2), one per ISIN,",
          "masked gap g drawn from pre-fold own-trade gaps >= 6 days; all of the ISIN's trades in (t-g, t) hidden from both filters,",
          "from the conformal scores and from B1. Bucket = liquidity bucket of the target *after* masking. Filters, regime multiplier,",
          "conformal quantiles (and B1's carry + quantiles) are all recomputed on the masked data. Winkler90 lower = better.", "",
          f"n = {x.height}, median mask gap {x['g'].median()} trading days; p({M_} Winkler90 < B1) = {pv:.4f} (paired block bootstrap over days).", "",
          "| bucket | n | cov90 " + M_ + " | cov90 B1 | cov95 " + M_ + " | cov95 B1 | MAE " + M_ + " | MAE B1 | Winkler90 " + M_ + " | Winkler90 B1 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in tab.iter_rows(named=True):
        md.append(f"| {r['bucket']} | {r['n']} | {r['cov90']:.3f} | {r['cov90_B1']:.3f} | {r['cov95']:.3f} | {r['cov95_B1']:.3f} | "
                  f"{r['mae']:.1f} | {r['mae_B1']:.1f} | {r['wk']:.1f} | {r['wk_B1']:.1f} |")
    if p3 is not None:
        md += ["", f"Same targets, C3 recomputed on the same masked data: Winkler90 {w3:.1f} vs {M_} {sc.winkler90:.1f}; "
               f"p({M_} Winkler90 < C3) = {p3:.4f} (paired block bootstrap)."]
    (C.Path(__file__).resolve().parent.parent / "eval" / f"masking_{M_}.md").write_text("\n".join(md) + "\n")
    if a.log:
        import datetime as dt
        o = sc.as_dict()
        row = ",".join(str(v) for v in [dt.datetime.now().astimezone().isoformat(timespec="seconds"), *C.run_id(), C.git_commit(), f"{M_}_masked_lag{a.lag}",
                       f"{o['rmse_bp']:.3f}", f"{o['mae_bp']:.3f}", f"{o['cov90']:.4f}", f"{o['cov95']:.4f}", f"{o['width90_bp']:.3f}", f"{o['winkler90']:.3f}",
                       f"{o['crps']:.3f}", "", f"{time.time()-t0:.1f}",
                       f"ROBUSTNESS gap-matched masking (1 target/ISIN; n={o['n']}; median g={x['g'].median()}); B1 masked winkler90 {sb.winkler90:.1f} cov90 {sb.cov90:.3f}; p(model<B1)={pv:.4f}" + (f"; C3 same targets winkler90 {w3:.1f} p(model<C3)={p3:.4f}" if p3 is not None else "")])
        C.log_result(row)


if __name__ == "__main__":
    main()
