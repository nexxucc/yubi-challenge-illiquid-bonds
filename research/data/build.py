"""One-command data pipeline: raw files -> out/{panel,static,curve}.parquet. `uv run python build.py`."""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import polars as pl

from common import OUT, read_bond_reports, read_ccil, read_trades
from issuers import issuer_type
from schedule import FREQ, price_from_yield

BURN_IN_END = dt.date(2023, 12, 31)
TIER_MIN_ROWS = 10
PRICE_TOL = 1.0  # rupees per 100: |reprice(WAY) - WAP| above this means the static terms are unreliable
MAX_ZERO_PCT = 100.0  # zero rates above this (percent p.a.) are junk, not market data
WAP_RANGE = (20.0, 200.0)
WAY_MAX = 30.0
MIN_TAU_Y = 0.25
PANEL_COLS = [
    "date", "day_idx", "isin", "issuer_code", "issuer_type", "credit_tier", "tax_free", "sectype",
    "wap", "way_pct", "ltp", "lty_pct", "ttv_lakh", "ltv_lakh",
    "coupon_pct", "coupon_freq", "issue_date", "maturity_date", "tau_y", "mod_duration", "accrued",
    "curve_date", "zero_pct", "spread_bp", "px_err", "price_ok", "outlier", "valid", "gap_days",
]
# "TF" must not run on into letters: TFCI, TFBL and TFSIL are issuer tickers. Series codes such as
# TFS1 or TFTI only occur on sectype PF/IF, which is flagged by sectype anyway.
TAX_FREE_RE = r"TAX.?FREE|(?:\b|\d)TF(?:[^A-Z]|$)"


def build_curve() -> pl.DataFrame:
    """Long (date, tenor_y, zero_pct) with placeholder zeros removed."""
    return (read_ccil().filter((pl.col("zero_pct") > 0) & (pl.col("zero_pct") <= MAX_ZERO_PCT)).select("date", "tenor_y", "zero_pct")
            .unique(["date", "tenor_y"], keep="first", maintain_order=True).sort("date", "tenor_y"))


def build_static() -> pl.DataFrame:
    """One row per ISIN in any month-end report: latest non-empty value of each term."""
    r = read_bond_reports().with_row_index("row").sort("report_date", "row")
    cols = ["Issue Name", "Maturity Date", "Issue Date", "Coupon Frequency", "Face Value", "Issuer", "Sectype", "Issue Desc", "Day Count Convention"]
    s = (r.with_columns(pl.col(cols).replace("", None))
         .group_by("ISIN", maintain_order=True)
         .agg(*[pl.col(c).drop_nulls().last() for c in cols],
              floating=(pl.col("Issue Name").str.to_uppercase() == "RESET").any()))
    return s.select(
        isin=pl.col("ISIN"),
        issuer_code=pl.col("ISIN").str.slice(0, 7),
        issuer_name=pl.col("Issuer").fill_null(""),
        sectype=pl.col("Sectype"),
        issue_desc=pl.col("Issue Desc").fill_null(""),
        tax_free=pl.col("Sectype").is_in(["PF", "IF"]).fill_null(False)
        | pl.col("Issue Desc").str.to_uppercase().str.contains(TAX_FREE_RE).fill_null(False),
        coupon_pct=pl.col("Issue Name").str.strip_suffix("%").cast(pl.Float64, strict=False),
        floating=pl.col("floating").fill_null(False),
        daycount=pl.col("Day Count Convention").fill_null(""),
        coupon_freq=pl.col("Coupon Frequency").replace_strict(FREQ, default=None, return_dtype=pl.Int32),
        face_value=pl.col("Face Value").cast(pl.Float64, strict=False),
        issue_date=pl.col("Issue Date").str.to_date("%d-%b-%Y", strict=False),
        maturity_date=pl.col("Maturity Date").str.to_date("%d-%b-%Y", strict=False),
    ).with_columns(
        issuer_type=pl.col("issuer_name").map_elements(issuer_type, return_dtype=pl.String)
    ).sort("isin")


def scope(trades: pl.DataFrame, static: pl.DataFrame) -> tuple[pl.DataFrame, list[tuple[str, int, int]]]:
    """Apply the scope filter in order; return survivors and (reason, rows, isins) removed at each step."""
    t = trades.join(static, on="isin", how="left").with_columns(has_static=pl.col("issuer_code").is_not_null())
    steps = [
        ("not an INE debenture (ISIN chars 8-9 not 07/08)",
         pl.col("isin").str.starts_with("INE") & pl.col("isin").str.slice(7, 2).is_in(["07", "08"]) & (pl.col("isin").str.len_chars() == 12)),
        ("ISIN absent from NSE bond reports", pl.col("has_static")),
        ("floating (RESET) coupon", ~pl.col("floating")),
        ("coupon missing/non-numeric", pl.col("coupon_pct").is_not_null()),
        ("zero coupon (redemption amount unknown)", pl.col("coupon_pct") > 0),
        ("coupon > 25%", pl.col("coupon_pct") <= 25),
        ("no maturity date (incl. perpetuals)", pl.col("maturity_date").is_not_null()),
        ("frequency not Y/HY/Q/M (cumulative, blank, junk)", pl.col("coupon_freq").is_not_null()),
        ("face value != 100 (amortised)", pl.col("face_value") == 100),
        ("traded on/after maturity", pl.col("maturity_date") > pl.col("date")),
        ("WAY missing or outside (0,30]", pl.col("way").is_not_null() & (pl.col("way") > 0) & (pl.col("way") <= WAY_MAX)),
        ("WAP outside [20,200]", pl.col("wap").is_between(*WAP_RANGE)),
    ]
    removed = []
    for reason, keep in steps:
        kept = t.filter(keep.fill_null(False))
        removed.append((reason, t.height - kept.height, t["isin"].n_unique() - kept["isin"].n_unique()))
        t = kept
    return t, removed


def add_curve(t: pl.DataFrame, curve: pl.DataFrame) -> pl.DataFrame:
    """zero_pct at residual maturity from the latest curve dated <= trade date (linear, flat outside)."""
    curves = {d: (g["tenor_y"].to_numpy(), g["zero_pct"].to_numpy())
              for (d,), g in curve.group_by("date", maintain_order=True)}
    cdates = np.array(sorted(curves), dtype="datetime64[D]")
    dates = t["date"].to_numpy().astype("datetime64[D]")
    idx = np.searchsorted(cdates, dates, side="right") - 1
    if (idx < 0).any():
        raise ValueError("trade date precedes the first curve")
    used = cdates[idx]
    tau = t["tau_y"].to_numpy()
    zero = np.empty(len(tau))
    for d in np.unique(used):
        m = used == d
        zero[m] = np.interp(tau[m], *curves[d.astype(object)])
    return t.with_columns(pl.Series("curve_date", used).cast(pl.Date), pl.Series("zero_pct", zero))


def credit_tiers(panel: pl.DataFrame) -> pl.DataFrame:
    """Market-implied tier 1 (tightest) .. 5 from burn-in median spread; 0 = unranked. Not a rating."""
    base = panel.filter((pl.col("date") <= BURN_IN_END) & pl.col("price_ok") & ~pl.col("outlier") & ~pl.col("tax_free"))
    m = (base.group_by("issuer_code").agg(n=pl.len(), med=pl.col("spread_bp").median())
         .filter(pl.col("n") >= TIER_MIN_ROWS).sort("med", "issuer_code").with_row_index("rank"))
    return m.select("issuer_code", credit_tier=(pl.col("rank") * 5 // m.height + 1).cast(pl.Int32),
                    burnin_spread_bp="med", burnin_rows="n")


def build_panel(trades: pl.DataFrame, static: pl.DataFrame, curve: pl.DataFrame) -> tuple[pl.DataFrame, list]:
    days = trades.select("date").unique().sort("date").with_row_index("day_idx")
    t, removed = scope(trades, static)
    t = t.join(days, on="date").sort("date", "isin")
    priced = [price_from_yield(*row) for row in
              t.select("date", "maturity_date", "coupon_pct", "coupon_freq", "way", "issue_date").iter_rows()]
    model_px, accrued, mdur = map(np.array, zip(*priced))
    t = t.with_columns(
        pl.Series("accrued", accrued), pl.Series("mod_duration", mdur), pl.Series("px_err", model_px - t["wap"].to_numpy()),
        tau_y=(pl.col("maturity_date") - pl.col("date")).dt.total_days() / 365.0,
    )
    # Yield spread: annual-effective YTM minus the published zero rate at residual maturity, with no
    # compounding conversion or cash-flow discounting (not a z-spread). See docs/METHOD.md.
    t = add_curve(t, curve).with_columns(
        spread_bp=(pl.col("way") - pl.col("zero_pct")) * 100.0,
        price_ok=pl.col("px_err").abs() <= PRICE_TOL,
    )
    # Same-day issuer outlier: label-quality flag only (never a feature for the same day).
    grp = ["date", "issuer_code", "tax_free"]
    t = t.with_columns(med=pl.col("spread_bp").median().over(grp), n_iss=pl.len().over(grp))
    t = t.with_columns(mad=(pl.col("spread_bp") - pl.col("med")).abs().median().over(grp))
    t = t.with_columns(outlier=(pl.col("n_iss") >= 3)
                       & ((pl.col("spread_bp") - pl.col("med")).abs() > 5 * pl.max_horizontal(1.4826 * pl.col("mad"), pl.lit(20.0))))
    t = t.join(credit_tiers(t).select("issuer_code", "credit_tier"), on="issuer_code", how="left")
    # The tier is fitted on the burn-in window, so it does not exist for dates inside it (docs/contracts/model_spec.md 4.0).
    t = t.with_columns(credit_tier=pl.when(pl.col("date") <= BURN_IN_END).then(0)
                       .otherwise(pl.col("credit_tier").fill_null(0)).cast(pl.Int32)).sort("isin", "date")
    t = t.with_columns(gap_days=pl.col("day_idx").cast(pl.Int32).diff().over("isin"))
    t = t.with_columns(valid=(pl.col("value_lakh") > 0) & (pl.col("tau_y") > MIN_TAU_Y))
    t = t.rename({"way": "way_pct", "last_price": "ltp", "last_yield": "lty_pct", "last_value_lakh": "ltv_lakh", "value_lakh": "ttv_lakh"})
    return t.select(PANEL_COLS).sort("date", "isin"), removed


def main() -> None:
    OUT.mkdir(exist_ok=True)
    trades, static, curve = read_trades(), build_static(), build_curve()
    panel, removed = build_panel(trades, static, curve)
    panel.write_parquet(OUT / "panel.parquet")
    static = static.join(credit_tiers(panel.rename({"ttv_lakh": "value_lakh"})).select("issuer_code", "credit_tier"),
                         on="issuer_code", how="left").with_columns(pl.col("credit_tier").fill_null(0)).sort("isin")
    static.write_parquet(OUT / "static.parquet")
    curve.write_parquet(OUT / "curve.parquet")
    summary = {
        "raw_rows": trades.height, "panel_rows": panel.height, "panel_isins": panel["isin"].n_unique(),
        "issuers": panel["issuer_code"].n_unique(), "price_ok_rows": int(panel["price_ok"].sum()),
        "outlier_rows": int(panel["outlier"].sum()), "valid_rows": int(panel["valid"].sum()), "removed": removed,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
