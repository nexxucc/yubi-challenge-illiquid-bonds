#!/usr/bin/env python3
"""Stress tests for the engine binary on the full public data set. Python standard library only.

    python3 research/stress/run.py [--bin dist/engine] [--data data/raw] [--work DIR] [--only 1234]

Sections:
  1. Generalisation: walk-forward evaluation on reduced data sets (one year without the burn-in,
     the last 60 trading days, 50% and 75% of trades removed, half the issuers removed). Coverage must stay
     within 0.87-0.94 (90%) and 0.93-0.975 (95%), and the run output must satisfy the output schema.
  2. Hostile request files: odd ISIN and date spellings, invalid rows, BOM and CRLF, empty files.
  3. Input variants: CRLF, BOM, stray files, shuffled rows, flat folder layout, a header-only day,
     a missing curve day, a duplicated file, random bytes under a valid name, absurd values and a
     missing curves folder.
  4. Determinism and no look-ahead: byte-identical output for every ENGINE_THREADS value, and
     for four valuation dates the output on the full data equals the output on data cut at that date
     (trade files before the date, curves and bond reports up to and including it).

Exit status 1 if any check fails, 2 on a usage error. Each invocation writes only into a new, empty
run directory (about 150 MB, twice the size of the data folder): a temporary one, removed at the
end, or with --work DIR a new sub-directory DIR/run-<date>-<time>-<pid>, which is kept. --data must
be the full public data set (the published-metric and probe-ISIN checks assume it) and must not
overlap the work directory.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HEADER = ("valuation_date,isin,status,clean_price,ytm_pct,spread_bp,sigma_bp,spread_lo90_bp,spread_hi90_bp,"
          "spread_lo95_bp,spread_hi95_bp,price_lo90,price_hi90,price_lo95,price_hi95,days_since_trade,"
          "liquidity_bucket,credit_tier").split(",")
NUMERIC = HEADER[3:15]
STATUSES = {"OK", "COLD_START", "NEAR_MATURITY", "MATURED", "OUT_OF_SCOPE", "UNBOUNDED"}
# Published walk-forward metrics on the full data (SUBMISSION.md, docs/CALIBRATION.md).
PUBLISHED = dict(n=76697, rmse=33.980, mae=15.109, cov90=0.9020, cov95=0.9512, wink90=132.791)
# An in-scope bond that is valued OK on the last date of the public data.
ISIN, LAST = "INE002A07809", "2026-12-04"
# A default run (no request file) on the public data or a large part of it returns far more rows than this.
MIN_ROWS, MIN_OK = 100, 10
DATA_FOLDERS = ("nse_cbm_trades", "nse_bond_report", "ccil_zero_rates")

ENGINE: Path
RAW: Path
WORK: Path
RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


def h(*parts: str) -> int:
    """Deterministic pseudo-random number from strings (same subsets on every machine)."""
    return int(hashlib.sha256("|".join(parts).encode()).hexdigest()[:8], 16)


def file_date(p: Path) -> int | None:
    d = re.sub(r"\D", "", p.name)[:8]
    return int(d) if len(d) == 8 else None


def fresh(path: Path) -> Path:
    """Remove an output or fixture directory of this run right before it is used again."""
    if path.exists():
        shutil.rmtree(path)
    return path


def data_files(folder: Path):
    """All files below a data folder; linked folders are followed."""
    for root, _, names in os.walk(folder, followlinks=True):
        for name in names:
            path = Path(root) / name
            if path.is_file():
                yield path


def trade_dates(data: Path) -> list[int]:
    return sorted({d for f in data_files(data / "nse_cbm_trades")
                   if f.name.startswith("cbm_trd") and f.suffix == ".csv" and (d := file_date(f)) is not None})


def last_60_cutoff() -> int:
    """Date of the earliest of the last 60 trading days in the input."""
    return trade_dates(RAW)[-60:][0]


def same_output(a: Path, b: Path) -> bool:
    """Both runs wrote predictions.csv and the files are byte-identical."""
    fa, fb = a / "predictions.csv", b / "predictions.csv"
    return fa.is_file() and fb.is_file() and fa.read_bytes() == fb.read_bytes()


def copy_subset(dst: Path, lo=0, hi=99999999, trade_row_keep=None, issuer_keep=None,
                trades_before: int | None = None) -> Path:
    """Copy the raw data, keeping files dated in [lo, hi] and optionally filtering rows.

    With trades_before, trade files dated on or after it are left out as well.
    """
    fresh(dst)
    for src in (f for top in DATA_FOLDERS for f in data_files(RAW / top)):
        rel = src.relative_to(RAW)
        d = file_date(src)
        if d is None or not (lo <= d <= hi):
            continue
        if trades_before is not None and rel.parts[0] == "nse_cbm_trades" and d >= trades_before:
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if rel.parts[0] == "nse_cbm_trades" and (trade_row_keep or issuer_keep):
            lines = src.read_text(encoding="latin-1").splitlines(keepends=True)
            kept = [lines[0]]
            for ln in lines[1:]:
                f = ln.split(",")
                isin = f[1].strip() if len(f) > 1 else ""
                if issuer_keep and not issuer_keep(isin):
                    continue
                if trade_row_keep and not trade_row_keep(isin, f[0]):
                    continue
                kept.append(ln)
            out.write_text("".join(kept), encoding="latin-1")
        elif rel.parts[0] == "nse_bond_report" and issuer_keep:
            lines = src.read_text(encoding="latin-1").splitlines(keepends=True)
            out.write_text("".join(ln for ln in lines if not re.search(r",INE\w{9},", ln)
                                   or issuer_keep(re.search(r",(INE\w{9}),", ln).group(1))),
                           encoding="latin-1")
        else:
            shutil.copyfile(src, out)
    return dst


def run(args: list[str], env: dict | None = None, timeout: int = 120):
    t = time.time()
    e = dict(os.environ)
    e.update(env or {})
    p = subprocess.run([str(ENGINE)] + args, capture_output=True, text=True, env=e, timeout=timeout)
    return p.returncode, p.stdout, p.stderr, time.time() - t


def eval_metrics(data: Path):
    rc, out, err, dt = run(["eval", "--in", str(data)])
    if rc != 0:
        return None, err[-300:]
    lines = [ln for ln in out.strip().splitlines() if ln and not ln.startswith("n,")]
    vals = lines[-1].split(",")
    return dict(zip(["n", "rmse", "mae", "cov90", "cov95", "wink90"], map(float, vals))), f"{dt:.1f}s"


def validate(pred: Path, n_requests: int | None = None):
    """Check the output schema invariants; return (ok, detail).

    Without n_requests the file is the output of a default run, which must also have enough rows.
    """
    if not pred.is_file():
        return False, "no predictions.csv written"
    with open(pred, newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows or rows[0] != HEADER:
        return False, "bad header"
    body = rows[1:]
    if n_requests is not None and len(body) != n_requests:
        return False, f"rows {len(body)} != requests {n_requests}"
    bad = []
    for i, r in enumerate(body):
        if len(r) != len(HEADER):
            bad.append(f"row{i}: {len(r)} fields")
            continue
        d = dict(zip(HEADER, r))
        st = d["status"]
        if st not in STATUSES:
            bad.append(f"row{i}: status {st}")
            continue
        if st in ("OUT_OF_SCOPE", "MATURED"):
            if any(d[k] for k in NUMERIC):
                bad.append(f"row{i}: numerics on {st}")
            continue
        try:
            v = {k: float(d[k]) for k in NUMERIC}
        except ValueError:
            bad.append(f"row{i}: non-numeric on {st}")
            continue
        if not all(math.isfinite(x) for x in v.values()):
            bad.append(f"row{i}: non-finite")
            continue
        if not (v["spread_lo95_bp"] <= v["spread_lo90_bp"] <= v["spread_bp"] <= v["spread_hi90_bp"]
                <= v["spread_hi95_bp"]):
            bad.append(f"row{i}: spread order")
        if not (v["price_lo95"] <= v["price_lo90"] <= v["clean_price"] <= v["price_hi90"] <= v["price_hi95"]):
            bad.append(f"row{i}: price order")
        if v["sigma_bp"] <= 0 or v["clean_price"] <= 0:
            bad.append(f"row{i}: sigma/price <= 0")
        if st == "COLD_START" and d["days_since_trade"]:
            bad.append(f"row{i}: COLD_START has days_since_trade")
        if d["days_since_trade"] and not d["days_since_trade"].isdigit():
            bad.append(f"row{i}: days_since_trade {d['days_since_trade']!r} is not a non-negative integer")
    counts: dict[str, int] = {}
    for r in body:
        if len(r) > 2:
            counts[r[2]] = counts.get(r[2], 0) + 1
    detail = f"{len(body)} rows " + " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    if n_requests is None and (len(body) < MIN_ROWS or counts.get("OK", 0) < MIN_OK):
        bad.append(f"default run needs >= {MIN_ROWS} rows and >= {MIN_OK} OK rows")
    return (not bad), (detail if not bad else f"{len(bad)} violations, e.g. {bad[:3]} | {detail}")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


FULL_COPIED = False


def full_data() -> Path:
    """Copy of the full data, made fresh once per invocation and shared by the sections."""
    global FULL_COPIED
    full = WORK / "d_full"
    if not FULL_COPIED:
        copy_subset(full)
        FULL_COPIED = True
    return full


def section_generalisation() -> None:
    print("\n## 1. Generalisation on reduced data (eval = walk-forward scoring inside the given data)")
    base, dt = eval_metrics(full_data())
    record("full history reproduces the published metrics", base == PUBLISHED, f"{base} ({dt})")
    scen = {
        "only 2025 (no burn-in)": dict(lo=20250101, hi=20251231),
        "last 60 trading days only": dict(lo=last_60_cutoff()),
        "50% of trades removed": dict(trade_row_keep=lambda i, d: h(i, d) % 2 == 0),
        "75% of trades removed": dict(trade_row_keep=lambda i, d: h(i, d) % 4 == 0),
        "half the issuers removed": dict(issuer_keep=lambda i: h(i[3:7]) % 2 == 0),
    }
    for name, kw in scen.items():
        d = WORK / ("d_" + re.sub(r"\W+", "_", name))
        try:
            copy_subset(d, **kw)
            m, dt = eval_metrics(d)
            if m is None:
                record(f"eval: {name}", False, dt)
                continue
            ok = m["n"] > 1000 and 0.87 <= m["cov90"] <= 0.94 and 0.93 <= m["cov95"] <= 0.975
            record(f"eval: {name}", ok, f"n={m['n']:.0f} mae={m['mae']:.1f} cov90={m['cov90']:.3f} "
                   f"cov95={m['cov95']:.3f} winkler90={m['wink90']:.1f} ({dt})")
            out = fresh(d / "out")
            rc, _, err, _ = run(["run", "--in", str(d), "--out", str(out)])
            okv, det = validate(out / "predictions.csv") if rc == 0 else (False, err[-200:])
            record(f"run:  {name}", rc == 0 and okv, det)
        finally:
            shutil.rmtree(d, ignore_errors=True)


def section_requests() -> None:
    print("\n## 2. Hostile request files (full data)")
    full = full_data()
    rq = WORK / "req"
    rq.mkdir(exist_ok=True)
    # (request line, expected status); None = any valid status.
    cases = [
        (f"{LAST},{ISIN}", "OK"),
        (f"{LAST},{ISIN.lower()}", "OK"),
        (f"{LAST},  {ISIN}  ", "OK"),
        (f"04-Dec-2026,{ISIN}", "OK"),
        (f"{LAST},{ISIN}", "OK"),  # duplicate request: its own row
        (f"2026-12-05,{ISIN}", "OK"),  # after the last data date: last curve and trades
        (f"2027-06-30,{ISIN}", "OK"),
        (f"2021-01-01,{ISIN}", "OUT_OF_SCOPE"),  # before the issue date
        (f"2026-13-45,{ISIN}", "OUT_OF_SCOPE"),  # invalid date
        (f"{LAST},XYZ", "OUT_OF_SCOPE"),
        (f"{LAST},", "OUT_OF_SCOPE"),
        (f'{LAST},"INE001,A07AA1"', "OUT_OF_SCOPE"),
        (f"{LAST},{ISIN}" + "X" * 5000, "OUT_OF_SCOPE"),
        (f"{LAST},IN0020230085", "OUT_OF_SCOPE"),  # government security: not a corporate debenture
        ("2024-02-29,INE115A07OF5", None),
        ("2022-01-03,INE115A07OF5", None),
    ]
    f1 = rq / "hostile.csv"
    f1.write_text("valuation_date,isin\n" + "\n".join(c for c, _ in cases) + "\n")
    fresh(rq / "o1")
    rc, out, err, dt = run(["run", "--in", str(full), "--out", str(rq / "o1"), "--requests", str(f1)])
    ok, det = validate(rq / "o1" / "predictions.csv", len(cases)) if rc == 0 else (False, err[-300:])
    record("hostile requests: no crash, one row per request, invariants hold", rc == 0 and ok, f"rc={rc} {det}")
    if rc == 0 and (rq / "o1" / "predictions.csv").is_file():
        body = (rq / "o1" / "predictions.csv").read_text().splitlines()[1:]
        wrong = []
        for (req, want), row in zip(cases, body):
            got = row.split(",")[2]
            print(f"        {req[:45]:45s} -> {got}")
            if want is not None and got != want:
                wrong.append(f"{req[:30]}: {got} != {want}")
        if len(body) != len(cases):
            wrong.append(f"{len(body)} rows for {len(cases)} requests")
        record("hostile requests: expected status per row", not wrong, "; ".join(wrong) or f"{len(cases)} rows")
    else:
        record("hostile requests: expected status per row", False, "no output to check")
    plain = [c for c, _ in cases[:3]]
    f2 = rq / "crlf_bom.csv"
    f2.write_bytes(b"\xef\xbb\xbf" + "\r\n".join(["valuation_date,isin"] + plain).encode() + b"\r\n")
    fresh(rq / "o2")
    rc2, _, err2, _ = run(["run", "--in", str(full), "--out", str(rq / "o2"), "--requests", str(f2)])
    ok2, det2 = validate(rq / "o2" / "predictions.csv", 3) if rc2 == 0 else (False, err2[-200:])
    same = rc2 == 0 and all((rq / o / "predictions.csv").is_file() for o in ("o1", "o2")) and \
        (rq / "o2" / "predictions.csv").read_text().splitlines()[1:] == \
        (rq / "o1" / "predictions.csv").read_text().splitlines()[1:4]
    record("requests with BOM + CRLF parse like plain ones", ok2 and same, det2)
    f3 = rq / "header_only.csv"
    f3.write_text("valuation_date,isin\n")
    fresh(rq / "o3")
    rc3, _, err3, _ = run(["run", "--in", str(full), "--out", str(rq / "o3"), "--requests", str(f3)])
    record("header-only request file -> header-only output",
           rc3 == 0 and validate(rq / "o3" / "predictions.csv", 0)[0], f"rc={rc3}")
    f4 = rq / "empty.csv"
    f4.write_text("")
    fresh(rq / "o4")
    rc4, _, err4, _ = run(["run", "--in", str(full), "--out", str(rq / "o4"), "--requests", str(f4)])
    record("empty request file -> clean error (exit 2, no output)",
           rc4 == 2 and "panick" not in err4 and not (rq / "o4" / "predictions.csv").exists(),
           f"rc={rc4} {err4.strip().splitlines()[-1] if err4.strip() else ''}")


def section_input_variants() -> None:
    print("\n## 3. Input variants (each compared with a baseline run on the last 60 trading days)")
    base = WORK / "v_base"
    try:
        copy_subset(base, lo=last_60_cutoff())
        out = fresh(base / "out")
        rc, _, err, _ = run(["run", "--in", str(base), "--out", str(out)])
        ok, det = validate(out / "predictions.csv") if rc == 0 else (False, err[-200:])
        if not ok:
            record("input: baseline run", False, f"rc={rc} {det}")
            return
        input_variants(base, (out / "predictions.csv").read_bytes())
    finally:
        shutil.rmtree(base, ignore_errors=True)


def input_variants(base: Path, ref: bytes) -> None:
    def variant(name, mutate, expect_same=True):
        d = WORK / ("v_" + re.sub(r"\W+", "_", name))
        fresh(d)
        try:
            shutil.copytree(base, d, ignore=shutil.ignore_patterns("out"), copy_function=shutil.copyfile)
            mutate(d)
            out = fresh(d / "out")
            rc, _, err, _ = run(["run", "--in", str(d), "--out", str(out)])
            if rc != 0:
                record(f"input: {name}", False, f"rc={rc} {err.strip()[-200:]}")
            else:
                ok, det = validate(out / "predictions.csv")
                same = ok and (out / "predictions.csv").read_bytes() == ref
                record(f"input: {name}", ok and (same or not expect_same),
                       (("identical to baseline" if same else "differs from baseline (expected)") + "; " if ok
                        else "") + det)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def trades(d):
        return sorted((d / "nse_cbm_trades").rglob("*.csv"))

    def crlf(d):
        for f in trades(d):
            f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    def bom(d):
        for f in trades(d):
            f.write_bytes(b"\xef\xbb\xbf" + f.read_bytes())

    def junk_files(d):
        (d / "nse_cbm_trades" / ".DS_Store").write_bytes(b"\x00\x01junk")
        (d / "nse_cbm_trades" / "notes.txt").write_text("hello")
        (d / "ccil_zero_rates" / "README").write_text("x")

    def shuffled_rows(d):
        for f in trades(d):
            ls = f.read_text(encoding="latin-1").splitlines(keepends=True)
            f.write_text(ls[0] + "".join(sorted(ls[1:], key=lambda s: hashlib.md5(s.encode()).hexdigest())),
                         encoding="latin-1")

    def flat_layout(d):
        for f in trades(d):
            f.rename(d / "nse_cbm_trades" / f.name)

    def empty_day(d):
        f = trades(d)[-5]
        f.write_text(f.read_text(encoding="latin-1").splitlines()[0] + "\n", encoding="latin-1")

    def missing_curve(d):
        sorted((d / "ccil_zero_rates").rglob("*.json"))[-3].unlink()

    def dup_file(d):
        f = trades(d)[-2]
        shutil.copyfile(f, f.with_name(f.stem + " (1).csv"))

    def garbage_file(d):
        (trades(d)[-1].parent / "cbm_trd20991231.csv").write_bytes(hashlib.sha256(b"x").digest() * 128)

    def bad_values(d):
        # The day before the valuation date: rows dated on it are never used, so could not show anything.
        f = trades(d)[-2]
        ls = f.read_text(encoding="latin-1").splitlines()
        day = ls[1].split(",")[0]
        ls += [f"{day},{ISIN} ,-5,1,1,NaN,0,inf", f"{day},{ISIN} ,1e300,1,1,9999,1e300,9999",
               f"{day},{ISIN} ,,,,,,", "not,a,trade"]
        f.write_text("\n".join(ls) + "\n", encoding="latin-1")

    variant("CRLF line endings", crlf)
    variant("UTF-8 BOM on trade files", bom)
    variant("stray non-data files in folders", junk_files)
    variant("rows in random order", shuffled_rows)
    variant("trade files without year sub-folders", flat_layout)
    variant("a day with a header-only trade file", empty_day, expect_same=False)
    variant("a missing curve day", missing_curve, expect_same=False)
    variant("duplicate copy of a trade file", dup_file, expect_same=False)
    variant("binary bytes in a file with a valid name", garbage_file)
    variant("absurd values (negative, NaN, 1e300, blanks)", bad_values)
    d = fresh(WORK / "v_no_curves")
    try:
        shutil.copytree(base, d, ignore=shutil.ignore_patterns("out", "ccil_zero_rates"),
                        copy_function=shutil.copyfile)
        out = fresh(d / "out")
        rc, _, err, _ = run(["run", "--in", str(d), "--out", str(out)])
        record("input: curves folder missing -> clean error (exit 2, no output)",
               rc == 2 and "panick" not in err and not (out / "predictions.csv").exists(),
               f"rc={rc} {err.strip().splitlines()[-1] if err.strip() else ''}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def section_determinism_lookahead() -> None:
    print("\n## 4. Determinism and no look-ahead (full data)")
    full = full_data()
    digests, failed = {}, []
    for t in ["1", "2", "3", "8", "0", "abc", "99999"]:
        out = fresh(WORK / f"t{t}")
        rc, _, err, _ = run(["run", "--in", str(full), "--out", str(out)], env={"ENGINE_THREADS": t})
        if rc == 0 and (out / "predictions.csv").is_file():
            digests[t] = sha(out / "predictions.csv")
        else:
            failed.append(f"ENGINE_THREADS={t}: rc={rc} {err.strip()[-120:]}")
    if "1" in digests:  # identical files prove nothing unless they are a real default-run output
        ok, det = validate(WORK / "t1" / "predictions.csv")
        if not ok:
            failed.append(f"ENGINE_THREADS=1 output: {det}")
    record("byte-identical across ENGINE_THREADS 1/2/3/8 and invalid 0/abc/99999",
           not failed and len(set(digests.values())) == 1, "; ".join(failed) or str(digests))
    if failed:
        record("no look-ahead", False, "not checked: the engine runs above failed")
        return
    # Probes: two fixed bonds plus every ISIN of the default run.
    isins = sorted({ISIN, "INE115A07OF5"} |
                   {r.split(",")[1] for r in (WORK / "t1" / "predictions.csv").read_text().splitlines()[1:]})
    if len(isins) < 100:
        record("no look-ahead", False, f"only {len(isins)} probe ISINs: the default run returned too few rows")
        return
    for t in ["2024-06-28", "2025-03-28", "2026-06-30", "2026-11-27"]:
        rq = WORK / f"la_{t}.csv"
        rq.write_text("valuation_date,isin\n" + "".join(f"{t},{i}\n" for i in isins))
        trunc = WORK / f"la_data_{t}"
        try:
            day = int(t.replace("-", ""))
            copy_subset(trunc, hi=day, trades_before=day)
            out_full, out_trunc = fresh(WORK / f"la_full_{t}"), fresh(WORK / f"la_trunc_{t}")
            rc1, *_ = run(["run", "--in", str(full), "--out", str(out_full), "--requests", str(rq)])
            rc2, *_ = run(["run", "--in", str(trunc), "--out", str(out_trunc), "--requests", str(rq)])
            ok, det = validate(out_full / "predictions.csv", len(isins)) if rc1 == 0 else (False, "")
            same = rc1 == rc2 == 0 and same_output(out_full, out_trunc)
            record(f"valuation on {t}: full data == data cut at {t}", same and ok, det)
        finally:
            shutil.rmtree(trunc, ignore_errors=True)


def inside(a: Path, b: Path) -> bool:
    return a == b or b in a.parents


def stop_on_signal(signum, _frame) -> None:
    """Leave through the normal exception path, so that fixtures and the temporary directory are removed."""
    signal.signal(signum, signal.SIG_IGN)  # a repeated signal must not interrupt the cleanup
    raise SystemExit(128 + signum)


def main() -> int:
    global ENGINE, RAW, WORK
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bin", type=Path, default=REPO / "dist" / "engine",
                    help="engine binary (default dist/engine, Linux x86-64; on other systems pass "
                         "target/release/engine after `cargo build --release`)")
    ap.add_argument("--data", type=Path, default=REPO / "data" / "raw")
    ap.add_argument("--work", type=Path, help="keep the run files in a new sub-directory of this directory")
    ap.add_argument("--only", default="1234", help="sections to run, e.g. 24")
    a = ap.parse_args()
    if not a.only or set(a.only) - set("1234"):
        ap.error(f"--only takes section numbers 1-4, e.g. 24 (got {a.only!r})")
    ENGINE, RAW = a.bin.resolve(), a.data.resolve()
    if not ENGINE.is_file():
        print(f"engine binary {ENGINE} not found", file=sys.stderr)
        return 2
    if not (RAW / "nse_cbm_trades").is_dir() or not trade_dates(RAW):
        print(f"data directory {RAW} not found or has no trade files under nse_cbm_trades/", file=sys.stderr)
        return 2
    for name in ("SIGTERM", "SIGHUP"):  # SIGHUP does not exist on every system
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, stop_on_signal)
    # All path checks come before the first write.
    base = (a.work or Path(tempfile.gettempdir())).resolve()
    if inside(base, RAW) or (a.work is not None and inside(RAW, base)):
        print(f"data directory {RAW} and work directory {base} must not contain one another", file=sys.stderr)
        return 2
    if a.work is None:
        WORK = Path(tempfile.mkdtemp(prefix="engine-stress-", dir=base)).resolve()
    else:
        WORK = base / f"run-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        try:
            WORK.mkdir(parents=True)  # fails rather than reuse an existing directory
        except OSError as ex:
            print(f"cannot create run directory {WORK}: {ex}", file=sys.stderr)
            return 2
        print(f"run directory (kept): {WORK}")
    t0 = time.time()
    try:
        for k, fn in [("1", section_generalisation), ("2", section_requests),
                      ("3", section_input_variants), ("4", section_determinism_lookahead)]:
            if k in a.only:
                try:
                    fn()
                except Exception as ex:  # a harness failure is reported, never hidden
                    record(f"section {k} harness error", False, repr(ex))
    finally:
        if a.work is None:
            shutil.rmtree(WORK, ignore_errors=True)
    n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"\nSUMMARY: {len(RESULTS) - n_fail}/{len(RESULTS)} passed in {time.time() - t0:.0f} s")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
