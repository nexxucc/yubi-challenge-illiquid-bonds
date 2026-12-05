"""Day-0 recon: prints every headline number quoted in docs/contracts/data_schema.md."""
import polars as pl

from common import read_bond_reports, read_ccil, read_trades, read_trades_raw

pl.Config(tbl_rows=80, tbl_cols=20, fmt_str_lengths=40)


def main() -> None:
    raw = read_trades_raw()
    t = read_trades()
    print("rows", t.height, "days", t["date"].n_unique(), "isins", t["isin"].n_unique(), t["date"].min(), t["date"].max())
    print("file/content date mismatch", t.filter(pl.col("date") != pl.col("file_date")).height)
    print("dup (date,isin) rows", t.height - t.unique(["date", "isin"]).height, "exact dup", t.height - t.unique().height)
    print("isin not 12 chars", t.filter(pl.col("isin").str.len_chars() != 12).height)
    for c in ["last_price", "last_value_lakh", "value_lakh", "last_yield", "wap", "way"]:
        bad = raw.filter(pl.col(c).cast(pl.Float64, strict=False).is_null())[c].value_counts(sort=True)
        s = t[c]
        print(c, "nonnumeric", bad.rows()[:5], "zero", (s == 0).sum(), "neg", (s < 0).sum(),
              "q", [s.quantile(q) for q in (0, 0.001, 0.01, 0.5, 0.99, 0.999, 1)])
    print("wap>200", t.filter(pl.col("wap") > 200).height, "wap in (0,50)", t.filter((pl.col("wap") > 0) & (pl.col("wap") < 50)).height)
    print("way <0", t.filter(pl.col("way") < 0).height, "way >30", t.filter(pl.col("way") > 30).height)
    t = t.with_columns(kind=pl.when(pl.col("isin").str.starts_with("INE")).then(pl.col("isin").str.slice(7, 2)).otherwise(pl.col("isin").str.slice(0, 3)))
    print(t.group_by("kind").agg(pl.len(), pl.col("isin").n_unique(), pl.col("value_lakh").sum()).sort("len", descending=True).head(15))
    deb = t.filter(pl.col("isin").str.starts_with("INE") & pl.col("isin").str.slice(7, 2).is_in(["07", "08"]))
    print("deb rows", deb.height, "isins", deb["isin"].n_unique())
    days = t.select("date").unique().sort("date").with_row_index("day")
    g = deb.join(days, on="date").sort("isin", "day").with_columns(gap=pl.col("day").diff().over("isin"))
    print("deb gap (trading days) q", {q: g["gap"].drop_nulls().quantile(q) for q in (0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99, 1)})
    print("share gap==1", (g["gap"].drop_nulls() == 1).mean(), "gap>5", (g["gap"].drop_nulls() > 5).mean(), "gap>20", (g["gap"].drop_nulls() > 20).mean())
    n = deb.group_by("isin").len()["len"]
    print("trade days per deb isin q", {q: n.quantile(q) for q in (0.1, 0.25, 0.5, 0.75, 0.9, 0.99, 1)}, "once", (n == 1).sum())
    print("deb rows per day", deb.group_by("date").len()["len"].describe())

    c = read_ccil()
    print("ccil files", c["file_date"].n_unique(), "dates", c["date"].n_unique(), "mismatch", c.filter(pl.col("date") != pl.col("file_date"))["file_date"].n_unique())
    z = c.filter(pl.col("zero_pct").is_null() | (pl.col("zero_pct") <= 0))
    print("ccil zero/null cells", z.height, z.group_by("tenor_y").agg(pl.len(), first=pl.col("date").min(), last=pl.col("date").max()).sort("tenor_y"))
    print("ccil value range", c.filter(pl.col("zero_pct") > 0)["zero_pct"].describe())
    td, cd = set(days["date"]), set(c["date"])
    print("trade days w/o curve", sorted(td - cd), "curve days w/o trades", sorted(cd - td))

    r = read_bond_reports()
    print("static rows", r.height, "reports", r["report_date"].n_unique(), "isins", r["ISIN"].n_unique())
    s = set(r["ISIN"])
    for name, x in (("all", t), ("deb", deb)):
        m = x["isin"].is_in(list(s))
        print(name, "static coverage isins", x.filter(m)["isin"].n_unique(), "/", x["isin"].n_unique(), "rows", m.sum(), "/", x.height,
              "value share", x.filter(m)["value_lakh"].sum() / x["value_lakh"].sum())


if __name__ == "__main__":
    main()
