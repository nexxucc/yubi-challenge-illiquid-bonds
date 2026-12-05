"""Corrupted copies of a raw-layout data directory, one per named case.

Unchanged files are hard-linked; a changed file is unlinked first, so the source is never written.

    python3 corpus.py <data dir> <out dir> [case ...]
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

TRADES, BONDS, CCIL = "nse_cbm_trades", "nse_bond_report", "ccil_zero_rates"
BOM = b"\xef\xbb\xbf"


@dataclass
class Case:
    name: str
    apply: Callable[[Path], None]
    expect: str = "any"        # "ok" (exit 0), "error" (exit 2) or "any" (either)
    same: bool = False         # output must be byte-identical to the clean run
    counter: str = ""          # stderr must mention this skip counter
    terms: bool = True         # bond terms and curves untouched: repricing checks apply
    requests: bytes | None = None
    default_requests: bool = False


def link_tree(src: Path, dst: Path) -> None:
    def link(a: str, b: str) -> None:
        try:
            os.link(a, b)
        except OSError:
            shutil.copy2(a, b)
    shutil.copytree(src, dst, copy_function=link)


def files(root: Path, sub: str) -> list[Path]:
    return sorted(p for p in (root / sub).rglob("*") if p.is_file())


def write(p: Path, data: bytes) -> None:
    p.unlink(missing_ok=True)
    p.write_bytes(data)


def edit(sub: str, fn: Callable[[bytes], bytes], pick: Callable[[list[Path]], list[Path]] = lambda f: f):
    def apply(root: Path) -> None:
        for p in pick(files(root, sub)):
            write(p, fn(p.read_bytes()))
    return apply


def delete(sub: str, pick: Callable[[list[Path]], list[Path]]):
    def apply(root: Path) -> None:
        for p in pick(files(root, sub)):
            p.unlink()
    return apply


last = lambda f: f[-5:]
some = lambda f: f[::37]


def append(*rows: bytes):
    return lambda b: b.rstrip(b"\r\n") + b"\n" + b"\n".join(rows) + b"\n"


def map_rows(fn: Callable[[list[bytes]], list[bytes]]):
    """Apply fn to the comma-split cells of every data row of a trade file."""
    def run(b: bytes) -> bytes:
        head, *rows = b.splitlines()
        return b"\n".join([head] + [b",".join(fn(r.split(b","))) for r in rows]) + b"\n"
    return run


def set_cols(value: bytes, cols: tuple[int, ...]):
    return map_rows(lambda c: [value if i in cols else x for i, x in enumerate(c)])


def trade_row(date: bytes = b"04-Dec-2026", isin: bytes = b"INE000X07000", value: bytes = b"1") -> bytes:
    return b",".join([date, isin] + [value] * 6)


def bond_header(fn: Callable[[bytes], bytes]):
    def run(b: bytes) -> bytes:
        lines = b.split(b"\n")
        i = next(k for k, l in enumerate(lines) if l.startswith(b"Sectype"))
        lines[i] = fn(lines[i])
        return b"\n".join(lines)
    return run


def crlf(b: bytes) -> bytes:
    return b.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def wipe(sub: str):
    return delete(sub, lambda f: f)


NUMERIC = (2, 3, 4, 5, 6, 7)
PRICES = (2, 6)
REQ = b"valuation_date,isin\n"


def trade_cases() -> list[Case]:
    t = lambda name, fn, pick=last, **kw: Case(f"trades_{name}", edit(TRADES, fn, pick), **kw)
    out = [
        t("bom", lambda b: BOM + b, expect="ok"),
        t("crlf", crlf, some, expect="ok", same=True),
        t("header_only", lambda b: b.splitlines()[0] + b"\n", expect="ok"),
        t("empty_files", lambda b: b"", expect="ok"),
        t("all_empty", lambda b: b"", lambda f: f, expect="error"),
        t("no_header", lambda b: b.split(b"\n", 1)[1], expect="ok"),
        t("renamed_column", lambda b: b.replace(b"ISIN", b"Code", 1), expect="ok"),
        t("missing_column", map_rows(lambda c: c[:-1]), expect="ok", counter="wrong field count"),
        t("extra_column", map_rows(lambda c: c + [b"x"]), expect="ok", counter="wrong field count"),
        t("truncated", lambda b: b[: len(b) * 2 // 3], expect="ok"),
        t("duplicate_rows", lambda b: b + b.split(b"\n", 1)[1], expect="ok"),
        t("quoted_commas", append(b'04-Dec-2026,"INE,000",1,1,1,1,1,1', b'04-Dec-2026,INE000X07000,"5,000.00",1,1,1,1,1'),
          expect="ok", same=True, counter="wrong field count"),
        t("bad_dates", append(trade_row(b"2026/12/04"), trade_row(b"31-Feb-2026"), trade_row(b"04-12-2026"), trade_row(b"")),
          expect="ok", same=True, counter="bad date"),
        t("far_dates", append(trade_row(b"01-Jan-0001"), trade_row(b"31-Dec-9999"), trade_row(b"01-Jan-99999999999")),
          expect="ok"),
        t("ff_bytes", append(b"\xff\xfe\xff", trade_row(isin=b"INE\xff\xff"), trade_row(b"\xff\xff")), expect="ok"),
        t("nul_and_long_line", append(b"\x00" * 4096, b"A" * (1 << 20)), expect="ok", same=True),
        t("binary_file", lambda b: bytes(range(256)) * 400, expect="ok"),
    ]
    for name, v in [("nan", b"NaN"), ("inf", b"inf"), ("neg_inf", b"-inf"), ("1e400", b"1e400"),
                    ("negative", b"-100"), ("zero", b"0"), ("huge", b"1e300"), ("tiny", b"1e-320"),
                    ("blank", b""), ("text", b"abc"), ("long_digits", b"9" * 400)]:
        out.append(t(f"all_numbers_{name}", set_cols(v, NUMERIC), some, expect="ok"))
    for name, v in [("nan", b"NaN"), ("inf", b"inf"), ("1e400", b"1e400"), ("negative", b"-100")]:
        out.append(t(f"prices_{name}", set_cols(v, PRICES), lambda f: f, expect="ok"))
    out += [
        Case("trades_missing_days", delete(TRADES, lambda f: f[len(f) // 2: len(f) // 2 + 60]), expect="ok"),
        Case("trades_missing_recent", delete(TRADES, lambda f: f[-250:]), expect="ok"),
        Case("trades_single_day", delete(TRADES, lambda f: f[:-1]), expect="ok"),
        Case("trades_dir_missing", lambda r: shutil.rmtree(r / TRADES), expect="error"),
    ]
    return out


def bond_cases() -> list[Case]:
    b = lambda name, fn, pick=lambda f: f, **kw: Case(f"bonds_{name}", edit(BONDS, fn, pick), terms=False, **kw)
    out = [
        b("bom", lambda x: BOM + x, expect="ok"),
        b("crlf", crlf, expect="ok", same=True),
        b("latest_empty", lambda x: b"", last, expect="ok"),
        b("all_empty", lambda x: b"", expect="error"),
        b("header_only", lambda x: x[: x.index(b"\n", x.index(b"\nSectype") + 1) + 1], expect="error"),
        b("truncated", lambda x: x[: len(x) // 2], expect="ok"),
        b("missing_isin_column", bond_header(lambda h: h.replace(b"ISIN", b"Code")), expect="error"),
        b("renamed_maturity", bond_header(lambda h: h.replace(b"Maturity Date", b"Maturity")), expect="error"),
        b("duplicate_header_names", bond_header(lambda h: h.replace(b"Security", b"ISIN")), expect="any"),
        b("duplicate_rows", lambda x: x + x[x.index(b"\nSectype") + 1:], expect="ok"),
        b("unbalanced_quote", append(b'AT,"x,y'), last, expect="ok"),
        b("ff_bytes", lambda x: x.replace(b"BANK", b"B\xff\xffK"), expect="ok"),
        Case("bonds_dir_missing", lambda r: shutil.rmtree(r / BONDS), expect="error", terms=False),
    ]
    for name, old, new in [("iso_dates", b"-Dec-", b"/12/"), ("year_9999", b"-2030", b"-9999"),
                           ("year_0001", b"-2022", b"-0001"), ("huge_coupon", b".00%", b"e400%"),
                           ("nan_coupon", b".50%", b"NaN%"), ("monthly_all", b",Yearly,", b",Monthly,")]:
        out.append(b(name, lambda x, o=old, n=new: x.replace(o, n)))
    return out


def ccil_cases() -> list[Case]:
    c = lambda name, fn, pick=last, **kw: Case(f"ccil_{name}", edit(CCIL, fn, pick), terms=False, **kw)
    out = [
        c("bom", lambda x: BOM + x, expect="ok"),
        c("crlf", lambda x: crlf(x.replace(b", ", b",\n")), lambda f: f, expect="ok"),
        c("truncated", lambda x: x[: len(x) // 2], expect="ok", counter="bad json"),
        c("empty_files", lambda x: b"", expect="ok"),
        c("empty_arrays", lambda x: b"[]", expect="ok"),
        c("all_empty", lambda x: b"[]", lambda f: f, expect="error"),
        c("not_an_array", lambda x: b'{"a":1}', expect="ok"),
        c("deep_nesting", lambda x: b"[" * 200000, expect="ok"),
        c("ff_bytes", lambda x: b"\xff\xff" + x, expect="ok"),
        c("no_date_key", lambda x: x.replace(b'"date"', b'"day"'), expect="ok"),
        c("wrong_date_format", lambda x: x.replace(b'"date": "', b'"date": "x'), expect="ok"),
        c("renamed_tenors", lambda x: x.replace(b'"zerorate', b'"zr'), expect="ok"),
        c("single_tenor", lambda x: b'[{"date": "2026-12-04", "zerorate01": 6.5}]', lambda f: f[-1:], expect="ok"),
        Case("ccil_missing_days", delete(CCIL, some), expect="ok", terms=False),
        Case("ccil_missing_recent", delete(CCIL, lambda f: f[-200:]), expect="ok", terms=False),
        Case("ccil_only_last", delete(CCIL, lambda f: f[:-1]), expect="ok", terms=False),
        Case("ccil_dir_missing", lambda r: shutil.rmtree(r / CCIL), expect="error", terms=False),
    ]
    for name, v in [("nan", b"NaN"), ("inf", b"Infinity"), ("1e400", b"1e400"), ("negative", b"-5"),
                    ("huge", b"1e300"), ("string", b'"7.1"'), ("null", b"null")]:
        out.append(c(f"rates_{name}", lambda x, v=v: x.replace(b'"zerorate05": ', b'"zerorate05": ' + v + b', "_": '),
                     lambda f: f))
    return out


def request_cases() -> list[Case]:
    keep = lambda root: None
    r = lambda name, body, expect="ok", **kw: Case(f"requests_{name}", keep, expect=expect, requests=body, **kw)
    isin = b"INE001A07AB1"
    return [
        r("empty_file", b"", "error"),
        r("header_only", REQ),
        r("wrong_header", b"date,code\n2026-12-04,x\n", "error"),
        r("bom_crlf", BOM + b"valuation_date,isin\r\n2026-12-04," + isin + b"\r\n"),
        r("bad_isins", REQ + b"".join(b"2026-12-04," + v + b"\n" for v in [
            b"", b"X", b"INE" + b"9" * 500, b"ine001a07ab1", b" INE001A07AB1 ", b'"INE001,A07AB1"',
            b'"INE""001"', b"=1+1", b"INE\xff\xff\xff", b"US0000000000", b"INE001A01036", b"\x00\x00"])),
        r("bad_dates", REQ + b"".join(v + b"," + isin + b"\n" for v in [
            b"", b"04/12/2026", b"2026-13-01", b"2026-02-30", b"0000-00-00", b"-1", b"99999999-01-01",
            b"9999-12-31", b"0001-01-01", b"1900-01-01", b"NaN", b"\xff\xff"])),
        r("short_and_long_rows", REQ + b"2026-12-04\n,\n,,,,,,\n2026-12-04," + isin + b",extra,more\n"),
        r("unbalanced_quote", REQ + b'2026-12-04,"' + isin + b"\n2026-12-04," + isin + b"\n"),
        r("duplicates", REQ + (b"2026-12-04," + isin + b"\n") * 5000),
        r("binary", bytes(range(256)) * 100, "error"),
        Case("requests_default", keep, expect="ok", default_requests=True),
    ]


def cases() -> list[Case]:
    return [Case("clean", lambda root: None, expect="ok", same=True)] + trade_cases() + bond_cases() \
        + ccil_cases() + request_cases()


def build(case: Case, src: Path, dst: Path) -> None:
    if dst.is_symlink():
        raise ValueError(f"target {dst} is a symlink")
    src, dst = src.resolve(), dst.resolve()
    if src == dst or src in dst.parents or dst in src.parents:
        raise ValueError(f"source {src} and target {dst} overlap")
    shutil.rmtree(dst, ignore_errors=True)
    link_tree(src, dst)
    case.apply(dst)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    source, target, names = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    for item in cases():
        if not names or item.name in names:
            build(item, source, target / item.name)
            if item.requests is not None:
                (target / f"{item.name}.requests.csv").write_bytes(item.requests)
