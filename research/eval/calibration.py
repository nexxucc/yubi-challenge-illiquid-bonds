"""Calibration report: figures under docs/figures/ and the numbers in docs/CALIBRATION.md.

Reads the walk-forward prediction file research/model/out/pred_<model>_lag<lag>.parquet (written by combo.py /
gbdt.py) and research/eval/masking_<model>.md (written by mask.py). Scores only test-fold rows (F1..F6).

Two calibration views:
* shipped intervals: lo90/hi90, lo95/hi95 exactly as produced (Mondrian ACI with alpha shift, regime multiplier);
* conformal p-value of each row: rank of its score |y - mu| / sigma among the scores of its Mondrian group in the
  trailing window of days [d - W, d - 1] (pooled window when the group has < 50 scores), i.e. the plain online
  split-conformal layer without ACI. Row is covered at level L iff p < L, so one pass gives coverage at every level.
  The signed residual (y - mu) / sigma ranked the same way gives an empirical PIT.

Run from research/model: `uv run --offline python ../eval/calibration.py [--model C3] [--lag 0]` (make calibration).
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import polars as pl  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "research" / "model"))
import common as C  # noqa: E402
from coverage import verdict, wilson  # noqa: E402
from l2_eval import prepare  # noqa: E402

FIG = ROOT / "docs" / "figures"
DOC = ROOT / "docs" / "CALIBRATION.md"
WINDOW, MIN_N = 500, 50
LEVELS = np.round(np.arange(0.50, 0.995, 0.01), 2)
plt.rcParams.update({"figure.dpi": 110, "savefig.dpi": 110, "font.size": 9, "axes.grid": True, "grid.alpha": 0.3,
                     "svg.hashsalt": "calib", "axes.spines.top": False, "axes.spines.right": False})


def ranks(day: np.ndarray, group: np.ndarray, value: np.ndarray):
    """For each row: (#window values < v, #window values == v, n) over its group's window [d-W, d-1], pooled window
    when the group window has < MIN_N values; n = 0 when neither has enough."""
    lt, eq, nn = np.zeros(day.size), np.zeros(day.size), np.zeros(day.size)

    def fill(rows, gd, gv, only=None):
        dd = day[rows]
        for u in np.unique(dd):
            lo, hi = np.searchsorted(gd, u - WINDOW), np.searchsorted(gd, u)
            w = np.sort(gv[lo:hi])
            sel = rows[dd == u]
            if only is not None:
                sel = sel[only[sel]]
            if w.size < MIN_N or sel.size == 0:
                continue
            a, b = np.searchsorted(w, value[sel], "left"), np.searchsorted(w, value[sel], "right")
            lt[sel], eq[sel], nn[sel] = a, b - a, w.size

    o = np.argsort(day, kind="stable")
    for g in np.unique(group):
        gi = np.flatnonzero(group == g)
        gi = gi[np.argsort(day[gi], kind="stable")]
        fill(gi, day[gi], value[gi])
    fill(o, day[o], value[o], only=nn == 0)  # pooled fallback, as in common.online_conformal
    return lt, eq, nn


def figure_pit(t: pl.DataFrame):
    pit, gpit = t["pit"].to_numpy(), t["gauss_pit"].to_numpy()
    fig, ax = plt.subplots(1, 2, figsize=(9, 3.4), sharey=True)
    for a, x, title in ((ax[0], pit, "empirical PIT (signed score rank in group window)"),
                        (ax[1], gpit, "Gaussian PIT  $\\Phi((y-\\mu)/\\sigma)$")):
        a.hist(x, bins=20, range=(0, 1), density=True, color="#4C72B0", edgecolor="white")
        a.axhline(1.0, color="k", lw=1, ls="--")
        lo, hi = 1 - 3 * math.sqrt(19 / len(x)), 1 + 3 * math.sqrt(19 / len(x))
        a.axhspan(lo, hi, color="grey", alpha=0.2, lw=0)
        a.set_title(title); a.set_xlabel("PIT")
    ax[0].set_ylabel("density (uniform = 1)")
    fig.tight_layout(); fig.savefig(FIG / "pit_histogram.png", metadata={"Software": None}); plt.close(fig)


def figure_reliability(rel: pl.DataFrame, ship: dict):
    fig, ax = plt.subplots(1, 2, figsize=(9, 3.6))
    L = rel["level"].to_numpy()
    for a, key in ((ax[0], "cov"), (ax[1], "dev")):
        if key == "cov":
            a.plot([0.5, 1], [0.5, 1], "k--", lw=1, label="ideal")
            a.fill_between(L, L - 0.01, L + 0.01, color="grey", alpha=0.25, lw=0, label="±1 pp")
            a.plot(L, rel["conformal"], color="#4C72B0", label="conformal layer (no ACI)")
            a.plot(L, rel["gauss"], color="#DD8452", label="Gaussian  μ ± z·σ")
            for lvl, (c, lo, hi) in ship.items():
                a.errorbar([lvl], [c], yerr=[[c - lo], [hi - c]], fmt="o", color="#C44E52", ms=4, capsize=3)
            a.plot([], [], "o", color="#C44E52", label="shipped interval (ACI), 95% CI")
            a.set_ylabel("empirical coverage"); a.legend(loc="upper left", fontsize=8)
        else:
            a.axhspan(-1, 1, color="grey", alpha=0.25, lw=0)
            a.axhline(0, color="k", lw=1, ls="--")
            a.plot(L, (rel["conformal"].to_numpy() - L) * 100, color="#4C72B0")
            a.plot(L, (rel["gauss"].to_numpy() - L) * 100, color="#DD8452")
            for lvl, (c, lo, hi) in ship.items():
                a.errorbar([lvl], [(c - lvl) * 100], yerr=[[(c - lo) * 100], [(hi - c) * 100]], fmt="o",
                           color="#C44E52", ms=4, capsize=3)
            a.set_ylabel("empirical − nominal (pp)")
        a.set_xlabel("nominal level")
    fig.tight_layout(); fig.savefig(FIG / "reliability.png", metadata={"Software": None}); plt.close(fig)


def figure_cells(g: pl.DataFrame, buckets: list[str], tiers: list[str]):
    fig, ax = plt.subplots(1, 2, figsize=(11, 4.0), layout="constrained")
    for a, lvl, nom in ((ax[0], "90", 0.90), (ax[1], "95", 0.95)):
        m = np.full((len(buckets), len(tiers)), np.nan)
        for r in g.iter_rows(named=True):
            m[buckets.index(r["bucket"]), tiers.index(r["tier"])] = (r[f"k{lvl}"] / r["n"] - nom) * 100
        im = a.imshow(m, cmap="RdBu", vmin=-6, vmax=6, aspect="auto")
        for r in g.iter_rows(named=True):
            i, j = buckets.index(r["bucket"]), tiers.index(r["tier"])
            v = verdict(int(r[f"k{lvl}"]), int(r["n"]), nom)
            a.text(j, i, f"{r[f'k{lvl}'] / r['n']:.3f}\nn={r['n']}" + ("\nUNDER" if v == "UNDER" else ""),
                   ha="center", va="center", fontsize=6.5, fontweight="bold" if v == "UNDER" else "normal")
        a.set_xticks(range(len(tiers)), tiers); a.set_yticks(range(len(buckets)), buckets); a.grid(False)
        a.set_xlabel("credit tier (0 = unranked, TF = tax-free)"); a.set_title(f"coverage {lvl} (nominal {nom:.2f})")
    fig.colorbar(im, ax=ax, label="empirical − nominal (pp)", shrink=0.85, pad=0.02)
    fig.savefig(FIG / "coverage_bucket_tier.png", metadata={"Software": None}); plt.close(fig)


def figure_time(mon: pl.DataFrame, folds: pl.DataFrame):
    fig, ax = plt.subplots(figsize=(9, 3.4))
    x = mon["month"].to_numpy()
    ax.plot(x, mon["c90"], marker=".", color="#4C72B0", label="cov90 (month)")
    ax.plot(x, mon["c95"], marker=".", color="#55A868", label="cov95 (month)")
    ax.axhline(0.90, color="#4C72B0", ls="--", lw=1); ax.axhline(0.95, color="#55A868", ls="--", lw=1)
    for i, (name, a, b) in enumerate(C.FOLDS):
        ax.axvspan(a, b, color="grey", alpha=0.08 if i % 2 else 0.0, lw=0)
        r = folds.filter(pl.col("fold") == name)
        if r.height:
            ax.hlines([r["c90"][0], r["c95"][0]], a, b, colors=["#4C72B0", "#55A868"], lw=3, alpha=0.5)
            ax.text(a, 0.995, name, fontsize=8, va="top")
    ax.set_ylim(0.78, 1.0); ax.set_ylabel("empirical coverage")
    ax.set_title("coverage over time (thin: monthly; thick bars: fold mean; dashed: nominal)")
    ax.legend(loc="lower left", fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "coverage_over_time.png", metadata={"Software": None}); plt.close(fig)


def figure_masked(nm: pl.DataFrame, model: str):
    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    xs = np.arange(nm.height)
    for off, col, lab, colr in ((-0.2, "natural", "natural (real gap)", "#4C72B0"),
                                (0.2, "masked", f"masked liquid trades ({model})", "#DD8452")):
        ax.bar(xs + off, nm[col], width=0.4, label=lab, color=colr)
        for xi, v, n in zip(xs + off, nm[col], nm[f"n_{col}"]):
            ax.text(xi, v + 0.003, f"{v:.3f}\nn={n}", ha="center", fontsize=7)
    ax.axhline(0.90, color="k", ls="--", lw=1)
    ax.set_xticks(xs, nm["bucket"]); ax.set_ylim(0.8, 1.0); ax.set_ylabel("cov90")
    ax.set_title("cov90: natural vs masked targets by liquidity bucket"); ax.legend(loc="lower right", fontsize=8)
    fig.tight_layout(); fig.savefig(FIG / "natural_vs_masked.png", metadata={"Software": None}); plt.close(fig)


GAP_BINS = [(1, 1, "1"), (2, 2, "2"), (3, 5, "3-5"), (6, 10, "6-10"), (11, 20, "11-20"), (21, 40, "21-40"),
            (41, 60, "41-60"), (61, 120, "61-120"), (121, 250, "121-250"), (251, 10**9, "251+")]


def figure_width(wd: pl.DataFrame):
    fig, ax = plt.subplots(figsize=(9, 3.6))
    xs = np.arange(wd.height)
    for col, lab, colr in (("w90", "90%", "#4C72B0"), ("w95", "95%", "#55A868")):
        ax.plot(xs, wd[f"{col}_med"], marker="o", color=colr, label=f"median width {lab}")
        ax.fill_between(xs, wd[f"{col}_p25"], wd[f"{col}_p75"], color=colr, alpha=0.15, lw=0)
    ax.set_xticks(xs, wd["gap_bin"]); ax.set_yscale("log")
    ax.set_xlabel("days since own last trade (trading sessions; cold = never traded)")
    ax.set_ylabel("interval width (bp, log)")
    a2 = ax.twinx(); a2.plot(xs, wd["c90"], "s:", color="#C44E52", ms=4, label="cov90")
    a2.set_ylim(0.8, 1.0); a2.set_ylabel("cov90", color="#C44E52"); a2.grid(False)
    a2.spines["right"].set_visible(True)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = a2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8)
    ax.set_title("interval width (median, IQR band) and cov90 by days since trade")
    fig.tight_layout(); fig.savefig(FIG / "width_by_days_since_trade.png", metadata={"Software": None}); plt.close(fig)


def parse_masking(path: Path) -> pl.DataFrame:
    rows = []
    for line in path.read_text().splitlines():
        m = re.match(r"\|\s*(g[\w+-]+|ALL)\s*\|\s*(\d+)\s*\|\s*([\d.]+)\s*\|", line)
        if m:
            rows.append({"bucket": m.group(1), "n_masked": int(m.group(2)), "masked": float(m.group(3))})
    return pl.DataFrame(rows)


def nm_natural(a, mmodel: str, nm: pl.DataFrame) -> pl.DataFrame:
    """Natural cov90 must come from the same model as the masked run: recompute it from that model's predictions
    when the report model has no masking run of its own."""
    if mmodel == a.model:
        return nm
    r = pl.read_parquet(C.OUT / f"pred_{mmodel}_lag{a.lag}.parquet").filter(pl.col("fold").str.starts_with("F"))
    r = r.with_columns(c=pl.col("y").is_between(pl.col("lo90"), pl.col("hi90")))
    r = r.filter(pl.col("bucket").is_in(["g6-20", "g21-60", "g61+"]))
    nat = pl.concat([r.group_by("bucket").agg(n_natural=pl.len(), natural=pl.col("c").mean()),
                     r.select(pl.lit("ALL").alias("bucket"), pl.len().alias("n_natural"), pl.col("c").mean().alias("natural"))])
    return nm.drop("n_natural", "natural").join(nat, on="bucket", maintain_order="left")


def pct(x: float) -> str:
    return f"{x:.3f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="C5"); ap.add_argument("--lag", type=int, default=0)
    a = ap.parse_args()
    FIG.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261205)
    r = pl.read_parquet(C.OUT / f"pred_{a.model}_lag{a.lag}.parquet").sort("day", "isin")
    day, grp = r["day"].to_numpy(), r["group"].to_numpy()
    res = (r["y"] - r["mu"]).to_numpy() / r["sigma"].to_numpy()
    lt, _, nn = ranks(day, grp, np.abs(res))
    slt, seq, snn = ranks(day, grp, res)
    with np.errstate(invalid="ignore", divide="ignore"):
        p_abs = np.where(nn > 0, lt / (nn + 1), np.nan)  # covered at level L iff p_abs < L
        pit = np.where(snn > 0, (slt + rng.random(day.size) * (seq + 1)) / (snn + 1), np.nan)
    from scipy.stats import norm
    r = r.with_columns(pl.Series("p_abs", p_abs), pl.Series("pit", pit), pl.Series("gauss_pit", norm.cdf(res)),
                       pl.Series("absres", np.abs(res)))
    gap = prepare(a.lag).select("isin", "date", "gap")
    tier = C.load_panel().select("isin", "date", pl.col("credit_tier").cast(pl.Int32))
    t = (r.filter(pl.col("fold").str.starts_with("F")).join(gap, on=["isin", "date"], how="left")
         .join(tier, on=["isin", "date"], how="left").with_columns(
        tier=pl.when(pl.col("group").str.ends_with("|TF")).then(pl.lit("TF"))
        .otherwise(pl.col("credit_tier").fill_null(0).cast(pl.String)),
        in90=pl.col("y").is_between(pl.col("lo90"), pl.col("hi90")).cast(pl.Int64),
        in95=pl.col("y").is_between(pl.col("lo95"), pl.col("hi95")).cast(pl.Int64),
        w90=pl.col("hi90") - pl.col("lo90"), w95=pl.col("hi95") - pl.col("lo95")))
    n = t.height
    n_pit = int(t["pit"].is_not_nan().sum())

    # 1 PIT
    tp = t.filter(pl.col("pit").is_not_nan())
    figure_pit(tp)
    hist = np.histogram(tp["pit"].to_numpy(), bins=20, range=(0, 1))[0] / tp.height * 20
    ghist = np.histogram(tp["gauss_pit"].to_numpy(), bins=20, range=(0, 1))[0] / tp.height * 20
    pa = t["p_abs"].to_numpy(); pa = pa[np.isfinite(pa)]
    sigmas = t["absres"].to_numpy()

    # 2 reliability
    rel = pl.DataFrame({"level": LEVELS, "conformal": [float(np.mean(pa < L)) for L in LEVELS],
                        "gauss": [float(np.mean(sigmas <= norm.ppf(0.5 + L / 2))) for L in LEVELS]})
    ship = {}
    for lvl, col in ((0.90, "in90"), (0.95, "in95")):
        k = int(t[col].sum()); lo, hi = wilson(k, n); ship[lvl] = (k / n, lo, hi)
    figure_reliability(rel, ship)

    # 3 bucket x tier
    g = (t.group_by("bucket", "tier").agg(n=pl.len(), k90=pl.col("in90").sum(), k95=pl.col("in95").sum())
         .sort("bucket", "tier"))
    border = [b for b in ("g1", "g2-5", "g6-20", "g21-60", "g61+", "cold", "cold_issuer") if b in g["bucket"].to_list()]
    tiers = sorted(g["tier"].unique().to_list(), key=lambda s: (s == "TF", s))
    figure_cells(g, border, tiers)
    verd = {lvl: [(r_["bucket"], r_["tier"], r_["n"], r_[f"k{lvl}"] / r_["n"], verdict(int(r_[f"k{lvl}"]), int(r_["n"]), nom))
                  for r_ in g.iter_rows(named=True)] for lvl, nom in (("90", 0.90), ("95", 0.95))}
    gb = (t.group_by("bucket").agg(n=pl.len(), c90=pl.col("in90").mean(), c95=pl.col("in95").mean(),
                                   w90=pl.col("w90").median(), w95=pl.col("w95").median(), mae=(pl.col("y") - pl.col("mu")).abs().mean()))
    gb = gb.with_columns(pl.col("bucket").replace_strict({b: i for i, b in enumerate(border)}, default=99).alias("o")).sort("o")

    # 4 time
    mon = (t.with_columns(pl.col("date").dt.truncate("1mo").alias("month")).group_by("month")
           .agg(n=pl.len(), c90=pl.col("in90").mean(), c95=pl.col("in95").mean()).sort("month"))
    folds = (t.group_by("fold").agg(n=pl.len(), c90=pl.col("in90").mean(), c95=pl.col("in95").mean(),
                                    w90=pl.col("w90").median()).sort("fold"))
    figure_time(mon, folds)

    # 5 natural vs masked
    mmodel = a.model if (HERE / f"masking_{a.model}.md").exists() else "C3"  # mask.py runs the filters-only model
    mpath = HERE / f"masking_{mmodel}.md"
    nm = None
    if mpath.exists():
        mk = parse_masking(mpath)
        nat = pl.concat([t.group_by("bucket").agg(n_natural=pl.len(), natural=pl.col("in90").mean()),
                         t.filter(pl.col("bucket").is_in(["g6-20", "g21-60", "g61+"])).select(
                             pl.lit("ALL").alias("bucket"), pl.len().cast(pl.UInt32).alias("n_natural"), pl.col("in90").mean().alias("natural"))])
        nm = (mk.join(nat, on="bucket").with_columns(pl.col("bucket").replace_strict(
            {"g6-20": 0, "g21-60": 1, "g61+": 2, "ALL": 3}, default=9).alias("o")).sort("o"))
        nat_c = nm_natural(a, mmodel, nm)
        nm = nat_c
        figure_masked(nm, mmodel)

    # 6 width by days since trade
    e = pl.when(pl.col("gap").is_null()).then(pl.lit("cold"))
    order = {"cold": len(GAP_BINS)}
    for i, (lo, hi, lab) in enumerate(GAP_BINS):
        e = e.when(pl.col("gap").is_between(lo, hi)).then(pl.lit(lab)); order[lab] = i
    wd = (t.with_columns(e.alias("gap_bin")).group_by("gap_bin").agg(
        n=pl.len(), c90=pl.col("in90").mean(), c95=pl.col("in95").mean(),
        w90_med=pl.col("w90").median(), w90_p25=pl.col("w90").quantile(0.25), w90_p75=pl.col("w90").quantile(0.75),
        w95_med=pl.col("w95").median(), w95_p25=pl.col("w95").quantile(0.25), w95_p75=pl.col("w95").quantile(0.75),
        mae=(pl.col("y") - pl.col("mu")).abs().mean())
        .with_columns(pl.col("gap_bin").replace_strict(order).alias("o")).sort("o"))
    figure_width(wd)

    write_doc(a, mmodel, t, n, n_pit, hist, ghist, rel, ship, verd, gb, folds, mon, nm, wd, tiers, border, g)


def write_doc(a, mmodel, t, n, n_pit, hist, ghist, rel, ship, verd, gb, folds, mon, nm, wd, tiers, border, g):
    def rl(L):
        return rel.filter(pl.col("level") == L).row(0, named=True)
    under = {lvl: [v for v in verd[lvl] if v[4] == "UNDER"] for lvl in ("90", "95")}
    cnt = {lvl: {k: sum(1 for v in verd[lvl] if v[4] == k) for k in ("ok", "ok*", "over", "UNDER")} for lvl in ("90", "95")}
    worst_m = mon.sort("c90").row(0, named=True)
    md = [
        "# Calibration report",
        "",
        f"Model **{a.model}** (lag{a.lag}), walk-forward test folds F1–F6 (2024-01 → 2026-12), **n = {n:,}** priced",
        "trades, each predicted from data dated before its trade day only. Generated by `research/eval/calibration.py`",
        "(`make -C research/model calibration`), which rewrites the tables and figures; the commentary in the last section",
        "is maintained by hand in `research/eval/calibration_prose.md`.",
        "",
        "Target: the realised NSE weighted-average yield of the bond on day t, in bp. An interval *covers* when the",
        "target lies inside it. Nominal levels 90 % and 95 %; we call a coverage on target when within ±1 pp.",
        "",
        "## Headline",
        "",
        "| level | empirical coverage | 95 % CI (Wilson) | median width (bp) |",
        "|---|---|---|---|",
        f"| 90 % | {pct(ship[0.90][0])} | {pct(ship[0.90][1])}–{pct(ship[0.90][2])} | {t['w90'].median():.1f} |",
        f"| 95 % | {pct(ship[0.95][0])} | {pct(ship[0.95][1])}–{pct(ship[0.95][2])} | {t['w95'].median():.1f} |",
        "",
        "## 1. PIT histogram",
        "",
        "![PIT histogram](figures/pit_histogram.png)",
        "",
        f"Left: each trade's signed standardised residual (y − μ)/σ ranked among the residuals of its conformal group",
        f"over the trailing {WINDOW} sessions (randomised ties; n = {n_pit:,}). A calibrated forecaster gives a flat",
        "histogram (dashed line; grey band = ±3 binomial s.e.). Right: the same residuals pushed through a Gaussian",
        "with the model's σ.",
        "",
        f"* Empirical PIT: bin densities range {hist.min():.2f}–{hist.max():.2f} (outer bins {hist[0]:.2f} / {hist[-1]:.2f}).",
        f"* Gaussian PIT: outer bins {ghist[0]:.2f} / {ghist[-1]:.2f}, centre bins {ghist[9]:.2f} / {ghist[10]:.2f}: the filter's σ",
        "  alone is not a calibrated scale (residuals are heavier-tailed than normal). This is why intervals come from",
        "  conformal quantiles of |y − μ|/σ, not from μ ± z·σ.",
        "",
        "## 2. Reliability curve (levels 50–99 %)",
        "",
        "![reliability](figures/reliability.png)",
        "",
        "Blue: plain online split-conformal layer (same groups and window, no ACI, no alpha shift), whose p-value gives",
        "coverage at every level in one pass. Orange: Gaussian μ ± z·σ. Red: the shipped 90/95 intervals (ACI with a",
        "1 pp alpha shift), with 95 % CIs.",
        "",
        "| nominal | 50 | 60 | 70 | 80 | 90 | 95 | 99 |",
        "|---|---|---|---|---|---|---|---|",
        "| conformal (no ACI) | " + " | ".join(pct(rl(L)["conformal"]) for L in (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99)) + " |",
        "| Gaussian μ ± zσ | " + " | ".join(pct(rl(L)["gauss"]) for L in (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99)) + " |",
        "",
        f"Largest |conformal − nominal| over 50–99 %: {abs((rel['conformal'] - rel['level'])).max() * 100:.1f} pp;",
        f"Gaussian: {abs((rel['gauss'] - rel['level'])).max() * 100:.1f} pp.",
        "",
        "## 3. Coverage by liquidity bucket × credit tier",
        "",
        "![bucket x tier](figures/coverage_bucket_tier.png)",
        "",
        "Bucket = sessions since the bond's own last trade (g1 = traded the previous session; cold = never traded;",
        "cold_issuer = issuer never traded either). Tier = run-time market-implied tier at t (not a rating; 0 = unranked,",
        "TF = tax-free segment). Verdicts: `ok` within ±1 pp; `ok*` outside 1 pp but nominal inside the cell's 95 % Wilson",
        "interval (too few rows to resolve 1 pp); `UNDER` / `over` otherwise.",
        "",
        "| bucket | n | cov90 | cov95 | median width90 (bp) | MAE (bp) |",
        "|---|---|---|---|---|---|",
    ]
    for r in gb.iter_rows(named=True):
        md.append(f"| {r['bucket']} | {r['n']:,} | {pct(r['c90'])} | {pct(r['c95'])} | {r['w90']:.1f} | {r['mae']:.1f} |")
    for lvl in ("90", "95"):
        md += ["", f"Cells at {lvl} %: " + ", ".join(f"{k} {v}" for k, v in cnt[lvl].items()) + f" (of {len(verd[lvl])})."]
        if under[lvl]:
            md.append("Under-covered: " + "; ".join(f"{b} tier {tr} {c:.3f} (n={nn:,})" for b, tr, nn, c, _ in under[lvl]) + ".")
    md += ["", "Full cell table (coverage, n):", "", "| bucket | " + " | ".join(f"tier {x}" for x in tiers) + " |",
           "|---" * (len(tiers) + 1) + "|"]
    for b in border:
        row = []
        for tr in tiers:
            x = g.filter((pl.col("bucket") == b) & (pl.col("tier") == tr))
            row.append("" if x.height == 0 else f"{x['k90'][0] / x['n'][0]:.3f} / {x['k95'][0] / x['n'][0]:.3f} ({x['n'][0]:,})")
        md.append(f"| {b} | " + " | ".join(row) + " |")
    md += ["", "(cells: cov90 / cov95 (n))", "",
           "## 4. Coverage over time", "", "![time](figures/coverage_over_time.png)", "",
           "| fold | period | n | cov90 | cov95 | median width90 (bp) |", "|---|---|---|---|---|---|"]
    for name, s, e in C.FOLDS:
        x = folds.filter(pl.col("fold") == name)
        if x.height:
            md.append(f"| {name} | {s} → {e} | {x['n'][0]:,} | {pct(x['c90'][0])} | {pct(x['c95'][0])} | {x['w90'][0]:.1f} |")
    md += ["", f"Monthly cov90 ranges {mon['c90'].min():.3f}–{mon['c90'].max():.3f} (lowest {worst_m['month']:%Y-%m},",
           f"n = {worst_m['n']:,}); {int((mon['c90'] < 0.88).sum())} of {mon.height} months below 0.88."]
    md += ["", "## 5. Natural vs masked targets", ""]
    if nm is not None:
        if mmodel != a.model:
            md += [f"**This section is for {mmodel}, not {a.model}:** the masking run covers the filter models only. {a.model} adds a point",
                   f"correction to {mmodel} and splits one of its conformal risk groups; its masked coverage has not been measured.", ""]
        md += ["![masked](figures/natural_vs_masked.png)", "",
               "Natural = real trades in that bucket. Masked = liquid trades made artificially illiquid: one trade per ISIN,",
               "the ISIN's own trades over a gap drawn from real pre-fold gaps are hidden from both filters and from the",
               f"conformal scores (`research/eval/masking_{mmodel}.md`). Only 90 % is reported by the masking run;",
               "masked rows are bucketed by their gap after masking. ALL = buckets g6-20, g21-60, g61+.", "",
               "| bucket | n natural | cov90 natural | n masked | cov90 masked |", "|---|---|---|---|---|"]
        for r in nm.iter_rows(named=True):
            md.append(f"| {r['bucket']} | {r['n_natural']:,} | {pct(r['natural'])} | {r['n_masked']:,} | {pct(r['masked'])} |")
    else:
        md.append(f"(`research/eval/masking_{a.model}.md` not found: run `make masking`.)")
    md += ["", "## 6. Interval width by days since trade", "", "![width](figures/width_by_days_since_trade.png)", "",
           "| days since trade | n | median width90 | median width95 | cov90 | cov95 | MAE (bp) |", "|---|---|---|---|---|---|---|"]
    for r in wd.iter_rows(named=True):
        md.append(f"| {r['gap_bin']} | {r['n']:,} | {r['w90_med']:.1f} | {r['w95_med']:.1f} | {pct(r['c90'])} | {pct(r['c95'])} | {r['mae']:.1f} |")
    md += ["", "## Where coverage misses nominal, and why", "", "PROSE", ""]
    DOC.parent.mkdir(exist_ok=True)
    prose = (HERE / "calibration_prose.md").read_text() if (HERE / "calibration_prose.md").exists() else ""
    DOC.write_text("\n".join(md).replace("PROSE", prose.strip()) + "\n")
    print(f"wrote {DOC} and {len(list(FIG.glob('*.png')))} figures; cov90 {ship[0.90][0]:.4f} cov95 {ship[0.95][0]:.4f}")
    print("UNDER90", under["90"]); print("UNDER95", under["95"])


if __name__ == "__main__":
    main()
