"""Invariants of the built tables. Run after build.py: `uv run python test_data.py`."""
import datetime as dt

import polars as pl

from build import build_static
from common import OUT, read_bond_reports
from masking import load_panel, pseudo_illiquid_targets, walk_forward_folds
from schedule import price_from_yield


def main() -> None:
    p = load_panel()
    assert p.unique(["date", "isin"]).height == p.height
    assert (p["maturity_date"] > p["date"]).all() and (p["curve_date"] <= p["date"]).all()
    assert p["way_pct"].is_between(0, 30).all() and p["wap"].is_between(20, 200).all()
    assert p["spread_bp"].is_finite().all() and (p.filter(pl.col("gap_days").is_not_null())["gap_days"] >= 1).all()
    assert (p.filter(pl.col("date") <= dt.date(2023, 12, 31))["credit_tier"] == 0).all()
    curve = pl.read_parquet(OUT / "curve.parquet")
    assert (curve["zero_pct"] > 0).all()
    # A par bond on a coupon date prices at 100 when yield equals an annual coupon.
    clean, accrued, mdur = price_from_yield(dt.date(2024, 1, 15), dt.date(2027, 1, 15), 8.0, 1, 8.0)
    assert abs(clean - 100) < 0.05 and accrued == 0 and 2.4 < mdur < 2.7
    # Odd first coupon: 30 days after issue the accrual is 30 days, not the days since the schedule date.
    odd = price_from_yield(dt.date(2024, 4, 15), dt.date(2027, 1, 15), 8.0, 1, 8.0, dt.date(2024, 3, 16))
    assert abs(odd[1] - 8.0 * 30 / 365) < 1e-12 and abs(odd[0] - 100) < 0.1
    folds = walk_forward_folds(p)
    for f in folds:
        assert f.train[1] + 5 < f.calib[0] and f.calib[1] + 5 < f.test[0]
        t = pseudo_illiquid_targets(p, f.test, fit_before=f.train[1])
        assert t.height > 500 and (t["visible_to"] < t["day_idx"]).all() and (t["mask_gap"] >= 6).all()
        first = p.group_by("isin").agg(first=pl.col("day_idx").min())
        assert (t.join(first, on="isin")["visible_to"] >= t.join(first, on="isin")["first"]).all()
        assert t.join(p, on=["date", "isin"])["valid"].all()
        assert (t["true_gap"] >= t["mask_gap"]).all()
        q = t["true_gap"]
        print(f, "targets", t.height, "true_gap median", q.median(), "q90", q.quantile(0.9))
    check_tax_free()
    assert pseudo_illiquid_targets(p, folds[0].test, fit_before=0).height == 0
    print("OK")


def check_tax_free() -> None:
    """Ticker-like issue descriptions in the 2026-12-04 report must not flag a bond tax-free."""
    r = read_bond_reports().filter(pl.col("report_date") == dt.date(2026, 12, 4))
    ticker = r.filter(pl.col("Issue Desc").str.to_uppercase().str.contains(r"^(TFCI|TFBL|TFSIL)\b")
                      & ~pl.col("Sectype").is_in(["PF", "IF"]))
    static = build_static()
    assert ticker.height > 0
    assert not static.filter(pl.col("isin").is_in(ticker["ISIN"].implode()))["tax_free"].any()
    assert static.filter(pl.col("sectype").is_in(["PF", "IF"]))["tax_free"].all()


if __name__ == "__main__":
    main()
