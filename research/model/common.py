"""Shared research helpers: data access, curve lag, buckets, folds, online conformal, scoring."""

from __future__ import annotations

import datetime as dt
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import polars as pl

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "eval"))
import metrics as M  # noqa: E402

PANEL_DIR = Path(os.environ.get("PANEL_DIR", Path(__file__).resolve().parents[1] / "data" / "out"))
OUT = HERE / "out"

BURN_IN_END = dt.date(2023, 12, 31)
FOLDS = [  # (name, test_start, test_end) ; fit window = everything before test_start - 5 trading days
    ("F1", dt.date(2024, 1, 1), dt.date(2024, 6, 30)),
    ("F2", dt.date(2024, 7, 1), dt.date(2024, 12, 31)),
    ("F3", dt.date(2025, 1, 1), dt.date(2025, 6, 30)),
    ("F4", dt.date(2025, 7, 1), dt.date(2025, 12, 31)),
    ("F5", dt.date(2026, 1, 1), dt.date(2026, 6, 30)),
    ("F6", dt.date(2026, 7, 1), dt.date(2026, 12, 31)),
]
GAP_EDGES = [(1, 1, "g1"), (2, 5, "g2-5"), (6, 20, "g6-20"), (21, 60, "g21-60"), (61, 10**9, "g61+")]
TENOR_EDGES = [0.0, 1.0, 3.0, 5.0, 10.0, 1e9]
Z90, Z95 = 1.6448536269514722, 1.959963984540054


def load_panel() -> pl.DataFrame:
    """Usable rows. credit_tier = shipped burn-in tier map only after BURN_IN_END; rows dated <= BURN_IN_END
    get tier 0 (model_spec v1.3 §4.3, user decision: no burn-in-derived constant before it exists)."""
    p = pl.read_parquet(PANEL_DIR / "panel.parquet")
    if os.environ.get("TIER", "online") == "online":  # model_spec v1.5 §4.0: tiers ranked at run time from data < t
        p = p.with_columns(online_tier(p).cast(p.schema["credit_tier"]).alias("credit_tier"))
    else:  # TIER=map: research comparison only (burn-in map after BURN_IN_END, tier 0 before; spec v1.3/v1.4)
        p = p.with_columns(pl.when(pl.col("date") <= BURN_IN_END).then(0).otherwise(pl.col("credit_tier"))
                           .cast(p.schema["credit_tier"]).alias("credit_tier"))
    return p.filter(pl.col("valid") & pl.col("price_ok")).sort(["isin", "date"])


def online_tier(p: pl.DataFrame, window: int = 250, min_n: int = 10) -> pl.Series:
    """Market-implied tier from input data only: for day t, issuers ranked by median spread of their usable
    non-tax-free rows with day_idx in [t - window, t - 1] (n >= min_n), tier = rank*5//N + 1; else 0.
    Same rule as data_schema §6 but on a trailing window, so no shipped map. Cached per window and panel file."""
    st = (PANEL_DIR / "panel.parquet").stat()
    cache = Path(__file__).resolve().parent / "cache" / f"online_tier_{window}_{min_n}_{st.st_size}_{int(st.st_mtime)}.parquet"
    if cache.exists():
        t = pl.read_parquet(cache)
    else:
        h = p.filter(pl.col("valid") & pl.col("price_ok") & ~pl.col("outlier") & ~pl.col("tax_free")).select(
            pl.col("day_idx").cast(pl.Int64).alias("d"), "issuer_code", "spread_bp")
        d, iss, sp = h["d"].to_numpy(), h["issuer_code"].to_numpy(), h["spread_bp"].to_numpy()
        out = []
        for t in np.unique(p["day_idx"].cast(pl.Int64).to_numpy()):
            m = (d >= t - window) & (d < t)
            if not m.any():
                continue
            g = (pl.DataFrame({"issuer_code": iss[m], "s": sp[m]}).group_by("issuer_code")
                 .agg(pl.len().alias("n"), pl.col("s").median().alias("med")).filter(pl.col("n") >= min_n)
                 .sort("med", "issuer_code"))
            N = g.height
            out.append(g.select("issuer_code", pl.lit(int(t)).alias("day_idx"),
                                (pl.int_range(0, N) * 5 // N + 1).cast(pl.Int64).alias("tier")))
        t = pl.concat(out)
        cache.parent.mkdir(exist_ok=True); t.write_parquet(cache)
    j = p.select(pl.col("day_idx").cast(pl.Int64), "issuer_code").join(t, on=["day_idx", "issuer_code"], how="left",
                                                                       maintain_order="left")
    return j["tier"].fill_null(0)


def load_curve() -> pl.DataFrame:
    return pl.read_parquet(PANEL_DIR / "curve.parquet").sort(["date", "tenor_y"])


def zero_at(curve: pl.DataFrame, dates: np.ndarray, tau: np.ndarray, lag: int) -> np.ndarray:
    """CCIL zero (pct) at tau from the latest curve dated <= t (lag=0) or < t (lag=1)."""
    cd = curve["date"].to_numpy().astype("datetime64[D]")
    ct, cz = curve["tenor_y"].to_numpy(), curve["zero_pct"].to_numpy()
    ud, starts = np.unique(cd, return_index=True)
    ends = np.r_[starts[1:], cd.size]
    d = np.asarray(dates).astype("datetime64[D]")
    idx = np.searchsorted(ud, d, side="right" if lag == 0 else "left") - 1
    out = np.full(len(tau), np.nan)
    for k in np.unique(idx[idx >= 0]):
        m = idx == k
        out[m] = np.interp(tau[m], ct[starts[k]:ends[k]], cz[starts[k]:ends[k]])
    return out


def gap_bucket(gap: pl.Expr) -> pl.Expr:
    e = pl.when(gap.is_null()).then(pl.lit("cold"))
    for lo, hi, name in GAP_EDGES:
        e = e.when(gap.is_between(lo, hi)).then(pl.lit(name))
    return e.otherwise(pl.lit("cold"))


def tenor_bucket(tau: pl.Expr) -> pl.Expr:
    return tau.cut(TENOR_EDGES[1:-1], labels=[f"t{i}" for i in range(len(TENOR_EDGES) - 1)], left_closed=True).cast(pl.String)


def fold_of(date: pl.Expr) -> pl.Expr:
    e = pl.when(date <= BURN_IN_END).then(pl.lit("burn"))
    for name, a, b in FOLDS:
        e = e.when(date.is_between(a, b)).then(pl.lit(name))
    return e.otherwise(pl.lit("none"))


def conformal_quantile(scores: np.ndarray, alpha: float) -> float:
    """Split-conformal quantile: the ceil((n+1)(1-alpha))-th smallest score; inf if n too small."""
    n = scores.size
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        return math.inf
    return float(np.partition(scores, k - 1)[k - 1])


def online_conformal(day: np.ndarray, group: np.ndarray, score: np.ndarray, window: int,
                     alphas=(0.10, 0.05), min_n: int = 50) -> dict[float, np.ndarray]:
    """For each row, quantile of `score` over rows of the same group with day in [d-window, d-1].
    Groups with fewer than min_n scores fall back to the pooled (all groups) window.
    `score` may be NaN for rows that cannot be scored; those are ignored as calibration data."""
    out = {a: np.full(day.size, np.inf) for a in alphas}
    ok = np.isfinite(score)
    pooled_order = np.argsort(day, kind="stable")
    pd_, ps_ = day[pooled_order], score[pooled_order]
    pm = np.isfinite(ps_)
    pd_, ps_ = pd_[pm], ps_[pm]

    def fill(rows_idx, gd, gs):
        dd = day[rows_idx]
        for u in np.unique(dd):
            lo, hi = np.searchsorted(gd, u - window), np.searchsorted(gd, u)
            sl = gs[lo:hi]
            sel = rows_idx[dd == u]
            for a in alphas:
                out[a][sel] = conformal_quantile(sl, a) if sl.size >= min_n else np.nan

    for g in np.unique(group):
        gi = np.flatnonzero(group == g)
        cal = gi[ok[gi]]
        o = np.argsort(day[cal], kind="stable")
        fill(gi, day[cal][o], score[cal][o])
    # pooled fallback for NaN (too few in group)
    need = np.flatnonzero(np.isnan(out[alphas[0]]))
    if need.size:
        tmp = {a: out[a].copy() for a in alphas}
        dd = day[need]
        for u in np.unique(dd):
            lo, hi = np.searchsorted(pd_, u - window), np.searchsorted(pd_, u)
            sl = ps_[lo:hi]
            sel = need[dd == u]
            for a in alphas:
                tmp[a][sel] = conformal_quantile(sl, a) if sl.size >= min_n else np.inf
        out = tmp
    return out


def git_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=HERE, text=True).strip()
    except Exception:
        return "nogit"


def run_id() -> tuple[str, str]:
    """(author, branch) columns of a result row; author from $RESULT_AUTHOR (default 'research')."""
    br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True,
                        cwd=Path(__file__).parent).stdout.strip()
    return os.environ.get("RESULT_AUTHOR", "research"), br or "unknown"


def log_result(row: str) -> None:
    """Append one CSV result row: `$RESULT_CMD <row>` if set, else research/eval/results.csv."""
    cmd = os.environ.get("RESULT_CMD")
    if cmd:
        subprocess.run([*cmd.split(), row], check=True)
    else:
        with open(Path(__file__).resolve().parent.parent / "eval" / "results.csv", "a") as fh:
            fh.write(row + "\n")


def evaluate(df: pl.DataFrame, name: str, log: bool = False, notes: str = "", run_s: float = 0.0,
             incumbent: pl.DataFrame | None = None) -> dict:
    """df needs: day, fold, bucket, y (realised yield bp), mu, lo90, hi90, lo95, hi95, optional sigma.
    Scores rows in test folds (F1..F6) only. Returns overall + per-fold + per-bucket tables."""
    t = df.filter(pl.col("fold").str.starts_with("F"))
    def sc(x: pl.DataFrame):
        sig = x["sigma"].to_numpy() if "sigma" in x.columns else None
        pit = M.norm_cdf((x["y"].to_numpy() - x["mu"].to_numpy()) / sig) if sig is not None else None
        return M.score(x["y"], x["mu"], x["lo90"], x["hi90"], x["lo95"], x["hi95"], sigma=sig, pit=pit).as_dict()
    overall = sc(t)
    rows = []
    for key in ("fold", "bucket"):
        for (k,), g in t.group_by(key, maintain_order=False):
            rows.append({"by": key, "key": k, **sc(g)})
    table = pl.DataFrame(rows).sort(["by", "key"])
    p_val = float("nan")
    if incumbent is not None:
        j = t.join(incumbent.select("isin", "date", pl.col("lo90").alias("ilo"), pl.col("hi90").alias("ihi")),
                   on=["isin", "date"], how="inner")
        la = M.per_row_loss(j["y"], j["lo90"], j["hi90"])
        lb = M.per_row_loss(j["y"], j["ilo"], j["ihi"])
        _, p_val = M.block_bootstrap_pvalue(la, lb, j["day"].to_numpy())
    print(f"\n== {name}  n={overall['n']}  p_vs_incumbent={p_val:.4f}")
    print({k: round(v, 3) if isinstance(v, float) else v for k, v in overall.items()})
    with pl.Config(tbl_rows=40, tbl_cols=14, float_precision=2, tbl_width_chars=200):
        print(table.select("by", "key", "n", "rmse_bp", "mae_bp", "cov90", "cov95", "width90_bp", "winkler90", "crps"))
    OUT.mkdir(exist_ok=True)
    table.write_csv(OUT / f"{name}_table.csv")
    if log:
        o = overall
        row = ",".join(str(x) for x in [
            dt.datetime.now().astimezone().isoformat(timespec="seconds"), *run_id(), git_commit(), name,
            f"{o['rmse_bp']:.3f}", f"{o['mae_bp']:.3f}", f"{o['cov90']:.4f}", f"{o['cov95']:.4f}",
            f"{o['width90_bp']:.3f}", f"{o['winkler90']:.3f}", f"{o['crps']:.3f}", "", f"{run_s:.1f}",
            (notes + f" n={o['n']} p_vs_inc={p_val:.4f}").replace(",", ";")])
        log_result(row)
    return {"overall": overall, "table": table, "p": p_val}
