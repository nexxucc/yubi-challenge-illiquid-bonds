"""Walk-forward folds and pseudo-illiquid masking. Imported by research code.

Day indices are the panel's `day_idx` (position in the NSE trading calendar).

    from masking import load_panel, walk_forward_folds, pseudo_illiquid_targets
    panel = load_panel()
    for fold in walk_forward_folds(panel):
        targets = pseudo_illiquid_targets(panel, fold.test, fit_before=fold.train[1])
        # for each target: predict (isin, day_idx) using that ISIN's own rows only up to visible_to
        # (day_idx <= visible_to); every other feature uses rows with day_idx < the target's day_idx.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import polars as pl

from common import OUT

FIRST_EVAL_DATE = dt.date(2024, 1, 1)  # 2022-23 is the tier burn-in: never evaluated


@dataclass(frozen=True)
class Fold:
    """Inclusive (first, last) day_idx ranges. train < calib < test, with `purge` days between each."""
    k: int
    train: tuple[int, int]
    calib: tuple[int, int]
    test: tuple[int, int]


def load_panel() -> pl.DataFrame:
    return pl.read_parquet(OUT / "panel.parquet")


def walk_forward_folds(panel: pl.DataFrame, n_folds: int = 5, test_days: int = 100,
                       calib_days: int = 60, purge: int = 5) -> list[Fold]:
    """Expanding-train folds; test windows are consecutive and the last one ends on the last day."""
    last = int(panel["day_idx"].max())
    first_eval = int(panel.filter(pl.col("date") >= FIRST_EVAL_DATE)["day_idx"].min())
    folds = []
    for k in range(n_folds):
        te1 = last - (n_folds - 1 - k) * test_days
        te0 = te1 - test_days + 1
        ca1 = te0 - purge - 1
        ca0 = ca1 - calib_days + 1
        tr1 = ca0 - purge - 1
        if te0 < first_eval or tr1 <= 0:
            raise ValueError("folds reach into the burn-in window; use fewer or shorter folds")
        folds.append(Fold(k, (0, tr1), (ca0, ca1), (te0, te1)))
    return folds


def gap_distribution(panel: pl.DataFrame, fit_before: int, min_gap: int = 6) -> np.ndarray:
    """Own-trade gaps (trading days) of at least `min_gap`, from rows with day_idx <= fit_before."""
    g = panel.filter((pl.col("day_idx") <= fit_before) & (pl.col("gap_days") >= min_gap))["gap_days"]
    return np.sort(g.to_numpy())


def pseudo_illiquid_targets(panel: pl.DataFrame, window: tuple[int, int], fit_before: int,
                            frac: float = 0.3, min_gap: int = 6, seed: int = 20261205) -> pl.DataFrame:
    """Sample rows that did trade in `window` and give each an artificial staleness.

    Returns date, day_idx, isin, mask_gap, visible_to (= day_idx - mask_gap), true_gap (days since
    the last own trade that stays visible, >= mask_gap; bucket results by this one). When predicting a
    target, the ISIN's own rows with day_idx > visible_to must be hidden. Eligible rows have
    valid and price_ok, are not outliers and have at least one earlier own trade; mask_gap is drawn from the
    gap distribution of the data up to `fit_before` and only from draws that still leave one own
    trade visible (targets with no such draw are dropped).
    """
    rows = panel.sort("isin", "day_idx").with_columns(first_idx=pl.col("day_idx").min().over("isin"))
    cand = rows.filter(pl.col("day_idx").is_between(*window) & pl.col("valid") & pl.col("price_ok") & ~pl.col("outlier")
                       & (pl.col("first_idx") < pl.col("day_idx"))).sort("day_idx", "isin")
    rng = np.random.default_rng(seed + window[0])
    cand = cand.filter(pl.Series(rng.random(cand.height) < frac))
    gaps = gap_distribution(panel, fit_before, min_gap)
    room = (cand["day_idx"].cast(pl.Int64) - cand["first_idx"].cast(pl.Int64)).to_numpy()
    n_ok = np.searchsorted(gaps, room, side="right")  # draws that keep >= 1 visible own trade
    keep = n_ok > 0
    if not keep.any():  # also covers an empty gap pool (short history)
        return pl.DataFrame(schema={"date": pl.Date, "day_idx": cand["day_idx"].dtype, "isin": pl.String,
                                    "mask_gap": pl.Int64, "visible_to": pl.Int64,
                                    "true_gap": pl.Int64})
    pick = (rng.random(cand.height) * n_ok).astype(np.int64)
    mask_gap = gaps[np.minimum(pick, len(gaps) - 1)]
    targets = (cand.with_columns(pl.Series("mask_gap", mask_gap, dtype=pl.Int64))
            .filter(pl.Series(keep))
            .select("date", "day_idx", "isin", "mask_gap",
                    visible_to=pl.col("day_idx").cast(pl.Int64) - pl.col("mask_gap")))
    # The last visible own trade is usually older than visible_to: record the staleness really imposed.
    own = rows.select("isin", last_visible=pl.col("day_idx").cast(pl.Int64)).sort("last_visible")
    return (targets.sort("visible_to")
            .join_asof(own, left_on="visible_to", right_on="last_visible", by="isin", check_sortedness=False)
            .with_columns(true_gap=pl.col("day_idx").cast(pl.Int64) - pl.col("last_visible"))
            .drop("last_visible").sort("day_idx", "isin"))
