"""Raw-file readers shared by the data pipeline. Raw files are untrusted: parsed, never executed."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = Path(__file__).resolve().parent / "out"

TRADE_COLS = ["date", "isin", "last_price", "last_value_lakh", "value_lakh", "last_yield", "wap", "way"]


def read_trades_raw(raw: Path = RAW) -> pl.DataFrame:
    """All NSE ISIN-day rows, every field as stripped text, plus the source file date."""
    frames = []
    for f in sorted((raw / "nse_cbm_trades").rglob("cbm_trd*.csv")):
        df = pl.read_csv(f.read_bytes(), has_header=True, infer_schema=False, new_columns=TRADE_COLS)
        frames.append(df.with_columns(file_date=pl.lit(f.stem[-8:])))
    out = pl.concat(frames)
    return out.with_columns(pl.col(TRADE_COLS).str.strip_chars())


def read_trades(raw: Path = RAW) -> pl.DataFrame:
    """Typed trade rows. Unparseable numbers ('-', blank) become null."""
    df = read_trades_raw(raw)
    return df.with_columns(
        date=pl.col("date").str.to_date("%d-%b-%Y"),
        file_date=pl.col("file_date").str.to_date("%Y%m%d"),
        *[pl.col(c).cast(pl.Float64, strict=False) for c in TRADE_COLS[2:]],
    )


def read_bond_reports(raw: Path = RAW) -> pl.DataFrame:
    """All month-end static rows (header on line 6), stripped text, plus report_date."""
    rows: list[dict[str, str]] = []
    for f in sorted((raw / "nse_bond_report").glob("Corporate_bond_report_*.csv")):
        lines = list(csv.reader(io.StringIO(f.read_text(encoding="latin-1"))))
        header = [h.strip() for h in lines[5]]
        for v in lines[6:]:
            if len(v) == len(header):
                rows.append({**{h: c.strip() for h, c in zip(header, v)}, "report_date": f.stem[-10:]})
    return pl.DataFrame(rows).with_columns(report_date=pl.col("report_date").str.to_date("%Y-%m-%d"))


def read_ccil(raw: Path = RAW) -> pl.DataFrame:
    """Long format (date, tenor_y, zero_pct). Placeholder zeros are kept; filtered by the caller."""
    rows = []
    for f in sorted((raw / "ccil_zero_rates").rglob("zero_rates_*.json")):
        for rec in json.loads(f.read_text()):
            d = rec["date"][:10]
            for k, v in rec.items():
                if k.startswith("zerorate"):
                    t = float(k[len("zerorate"):].strip("_").replace("_", "."))
                    rows.append((d, t, None if v is None else float(v), f.stem[-10:]))
    return pl.DataFrame(rows, schema=["date", "tenor_y", "zero_pct", "file_date"], orient="row").with_columns(
        pl.col("date", "file_date").str.to_date("%Y-%m-%d")
    )
