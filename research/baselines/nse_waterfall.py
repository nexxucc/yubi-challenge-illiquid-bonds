"""B4: the NSE corporate bond valuation waterfall (methodology document, July 2026) as a baseline.

The value for day t is the waterfall's end-of-day valuation of day t-1, carried to the curve of day t,
so nothing dated t except that curve is used. Each day, for each bond, the first step that applies wins:

  1  own trades of the day, marketable lots only (traded value >= INR 5 crore), outliers excluded
  3  same issuer, similar maturity: mean spread of that day's marketable trades
  6  similar issuer, similar maturity: mean spread of that day's marketable trades
  8  otherwise: the previous valuation moved by the matrix movement of its segment x tenor bucket

Substitutions for data that is not available:
  - steps 2, 4 (two-way quotes) and 5 (primary issuance) are skipped; step 7 (rating actions) too;
  - "similar issuer" (sector and rating) = same market-implied tier, or both tax-free;
  - "similar maturity" = maturity dates at most 365 days apart;
  - matrix movement comes from all trades of the segment x tenor bucket, not from benchmark issuers;
  - levels are spreads to the CCIL curve; a bond with no evidence yet takes the bucket level (B2).
B4a is a variant chosen after seeing B4's scores: step 6 applies only to a bond that has no earlier
value, so tier-average peers never replace a bond's own history.

The method publishes no intervals: they are the same gap-bucket conformal intervals as B0-B3.

Usage (from this directory, with the research/model environment): python nse_waterfall.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent / "model"))
import baselines as B  # noqa: E402
import common as C  # noqa: E402

LOT_LAKH = 500.0       # marketable lot: INR 5 crore
SIMILAR_DAYS = 365
WINDOW = 250
LAG = 0


def evidence(p: pl.DataFrame, similar_cold_only: bool = False) -> pl.DataFrame:
    """For each panel row, the latest step 1/3/6 evidence of its ISIN from days before the row's day."""
    p = p.with_row_index("row")
    isin = p["isin"].rank("dense").to_numpy().astype(np.int64) - 1
    issuer = p["issuer_code"].rank("dense").to_numpy().astype(np.int64)
    maturity = p["maturity_date"].cast(pl.Int32).to_numpy()
    day, tier = p["day"].to_numpy(), p["credit_tier"].to_numpy().astype(np.int64)
    tax_free, spread = p["tax_free"].to_numpy(), p["spread_bp"].to_numpy()
    usable = (p["ttv_lakh"].to_numpy() >= LOT_LAKH) & ~p["outlier"].to_numpy()

    n = int(isin.max()) + 1
    u_issuer, u_maturity = np.zeros(n, np.int64), np.zeros(n, np.int64)
    u_tax_free, u_tier = np.zeros(n, bool), np.zeros(n, np.int64)
    u_issuer[isin], u_maturity[isin], u_tax_free[isin] = issuer, maturity, tax_free
    value, when, step = np.full(n, np.nan), np.full(n, -1), np.zeros(n, np.int64)
    out_value, out_when = np.full(p.height, np.nan), np.full(p.height, -1)
    out_step = np.zeros(p.height, np.int64)

    order = np.argsort(day, kind="stable")
    starts = np.r_[0, np.flatnonzero(np.diff(day[order])) + 1, p.height]
    for a, b in zip(starts[:-1], starts[1:]):
        rows = order[a:b]
        i = isin[rows]
        out_value[rows], out_when[rows], out_step[rows] = value[i], when[i], step[i]  # state before today
        u_tier[i] = tier[rows]  # tiers are ranked from data before the day
        j = rows[usable[rows]]
        if not j.size:
            continue
        near = np.abs(u_maturity[:, None] - maturity[j]) <= SIMILAR_DAYS
        same_issuer = near & (u_issuer[:, None] == issuer[j]) & (u_tax_free[:, None] == tax_free[j])
        similar = near & np.where(u_tax_free[:, None], tax_free[j], ~tax_free[j] & (u_tier[:, None] == tier[j]))
        for code, match in ((6, similar), (3, same_issuer)):  # later assignment has priority
            count = match.sum(axis=1)
            hit = count > 0
            if code == 6 and similar_cold_only:
                hit &= when < 0
            value[hit] = (match[hit] @ spread[j]) / count[hit]
            when[hit], step[hit] = day[rows[0]], code
        own = isin[j]
        value[own], when[own], step[own] = spread[j], day[rows[0]], 1
    return p.with_columns(pl.Series("e_spread", out_value).fill_nan(None), pl.Series("e_day", out_when),
                          pl.Series("e_step", out_step)).drop("row")


def waterfall(t: pl.DataFrame, name: str, similar_cold_only: bool) -> pl.DataFrame:
    """Add column `name`: yield (bp) of the waterfall for each row."""
    e = evidence(t.sort("day", "isin"), similar_cold_only).select("isin", "day", "e_spread", "e_day", "e_step")
    t = t.join(e, on=["isin", "day"], how="left", validate="1:1")
    history = t.filter(~pl.col("outlier"))
    for k in ("key", "seg", "mkt"):
        t = B.asof(t, B.levels(history, k), k, "e_day", f"Me_{k}", strict=False)
    move = pl.coalesce(pl.col("M_key") - pl.col("Me_key"), pl.col("M_seg") - pl.col("Me_seg"),
                       pl.col("M_mkt") - pl.col("Me_mkt"), pl.lit(0.0))
    scratch = ["e_spread", "e_day", *(f"Me_{k}{x}" for k in ("key", "seg", "mkt") for x in ("", "_day"))]
    return (t.with_columns(pl.coalesce(pl.col("zref") + pl.col("e_spread") + move, pl.col("B2")).alias(name))
            .drop(scratch).rename({"e_step": f"{name}_step"}))


def build() -> pl.DataFrame:
    return waterfall(waterfall(B.build(LAG), "B4", False), "B4a", True)


def main() -> None:
    t0 = time.time()
    t = build()
    c3_file = C.OUT / "pred_C3_lag0.parquet"
    c3 = pl.read_parquet(c3_file) if c3_file.exists() else None
    C.OUT = HERE / "out"
    C.OUT.mkdir(exist_ok=True)
    for name in ("B4", "B4a"):
        print(f"\n{name}: waterfall step behind test rows (0 = none yet)")
        print(t.filter(pl.col("fold").str.starts_with("F"))[f"{name}_step"].value_counts().sort(f"{name}_step"))
        r = B.with_intervals(t, name, WINDOW)
        r.write_parquet(C.OUT / f"pred_{name}_lag0.parquet")
        C.evaluate(r, f"{name}_lag0", run_s=time.time() - t0)
        if c3 is not None:
            compare(name, r, c3)


def compare(name: str, r: pl.DataFrame, c3: pl.DataFrame) -> None:
    """Paired comparison with C3 on common test rows, overall and by gap bucket."""
    j = r.filter(pl.col("fold").str.starts_with("F")).join(
        c3.select("isin", "date", pl.col("mu").alias("c_mu"), pl.col("lo90").alias("c_lo"),
                  pl.col("hi90").alias("c_hi")), on=["isin", "date"])
    loss = C.M.per_row_loss(j["y"], j["lo90"], j["hi90"])
    loss_c3 = C.M.per_row_loss(j["y"], j["c_lo"], j["c_hi"])
    _, p = C.M.block_bootstrap_pvalue(loss_c3, loss, j["day"].to_numpy())
    j = j.with_columns((pl.col("y") - pl.col("mu")).abs().alias("err"), (pl.col("y") - pl.col("c_mu")).abs().alias("err_c3"),
                       pl.Series("w", loss), pl.Series("w_c3", loss_c3))
    cols = [pl.len(), pl.col("err").mean().alias(f"mae_{name}"), pl.col("err_c3").mean().alias("mae_C3"),
            pl.col("w").mean().alias(f"winkler_{name}"), pl.col("w_c3").mean().alias("winkler_C3")]
    print(f"\nC3 vs {name} on n={j.height} common rows, one-sided p (C3 better) = {p:.4f}")
    with pl.Config(tbl_rows=20, float_precision=2):
        print(j.group_by("bucket").agg(cols).sort("bucket"))
        print(j.select(cols))


if __name__ == "__main__":
    main()
