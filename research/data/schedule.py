"""Cash-flow schedule and price/yield convention (docs/contracts/data_schema.md section 3).

Convention verified on the data: NSE price is CLEAN per 100 face, yield is ANNUAL EFFECTIVE,
time is ACT/365, settlement = trade date, coupon = rate/frequency per period.
"""
from __future__ import annotations

import calendar
import datetime as dt

FREQ = {"Yearly": 1, "Half Yearly": 2, "Quarterly": 4, "Monthly": 12}


def add_months(d: dt.date, months: int) -> dt.date:
    """Shift by whole months, clamping the day to the month length."""
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def coupon_dates(settle: dt.date, maturity: dt.date, freq: int) -> tuple[dt.date, list[dt.date]]:
    """(previous coupon date <= settle, coupon dates > settle ascending), stepped back from maturity."""
    future: list[dt.date] = []
    k = 0
    while (d := add_months(maturity, -12 // freq * k)) > settle:
        future.append(d)
        k += 1
    return d, future[::-1]


def price_from_yield(settle: dt.date, maturity: dt.date, coupon_pct: float, freq: int, ytm_pct: float,
                     issue_date: dt.date | None = None) -> tuple[float, float, float]:
    """Return (clean price, accrued interest, modified duration in years).

    In an odd first period (previous schedule date < issue_date <= settle) interest accrues from
    issue_date and the first coupon is coupon_pct * (first coupon date - issue_date) / 365.
    """
    prev, dates = coupon_dates(settle, maturity, freq)
    y = ytm_pct / 100.0
    dirty = weighted = 0.0
    odd = issue_date is not None and prev < issue_date <= settle
    for i, d in enumerate(dates):
        t = (d - settle).days / 365.0
        coupon = coupon_pct * (d - issue_date).days / 365.0 if odd and i == 0 else coupon_pct / freq
        cf = coupon + (100.0 if d == maturity else 0.0)
        pv = cf * (1.0 + y) ** -t
        dirty += pv
        weighted += t * pv
    accrued = coupon_pct * (settle - (issue_date if odd else prev)).days / 365.0
    return dirty - accrued, accrued, weighted / dirty / (1.0 + y)
