"""Build the engine from a git revision, run it on every corrupted case, check the output contract.

    python3 run.py [--rev HEAD | --bin PATH] [--sample data/sample] [--only SUBSTRING]

Checks: no panic or signal, exit code 0 or 2 (2 prints "error:" and writes no output), invariants
I1-I10 of the output schema, one output row per request. Exit status 1 if any case fails.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import corpus

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "research" / "data"))
from schedule import FREQ, price_from_yield  # noqa: E402

HEADER = ("valuation_date,isin,status,clean_price,ytm_pct,spread_bp,sigma_bp,spread_lo90_bp,spread_hi90_bp,"
          "spread_lo95_bp,spread_hi95_bp,price_lo90,price_hi90,price_lo95,price_hi95,days_since_trade,"
          "liquidity_bucket,credit_tier").split(",")
NUMERIC = HEADER[3:15]
STATUSES = {"OK", "COLD_START", "NEAR_MATURITY", "MATURED", "OUT_OF_SCOPE", "UNBOUNDED"}
DATES = ["2023-06-30", "2024-06-28", "2026-12-04"]
CUT = "2024-06-28"
TIMEOUT_S = 60


def build_engine(rev: str, work: Path) -> Path:
    tree, target = work / "src", work / "target"
    subprocess.run(["git", "-C", str(REPO), "worktree", "add", "--detach", "-f", str(tree), rev],
                   check=True, capture_output=True)
    try:
        env = dict(os.environ, CARGO_TARGET_DIR=str(target), CARGO_BUILD_JOBS="3")
        subprocess.run(["cargo", "build", "--release", "--offline"], cwd=tree, env=env, check=True)
        out = work / "engine"
        shutil.copy2(target / "release" / "engine", out)
        return out
    finally:
        subprocess.run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(tree)], check=True)


def static_terms(sample: Path) -> dict:
    """ISIN -> (coupon, frequency, maturity, issue date): latest non-empty value across reports."""
    raw: dict[str, dict[str, str]] = {}
    for p in sorted((sample / corpus.BONDS).rglob("*.csv"), key=lambda p: p.name, reverse=True):
        lines = p.read_text("latin-1").splitlines()
        start = next(i for i, l in enumerate(lines) if l.startswith("Sectype"))
        for row in csv.DictReader(lines[start:]):
            acc = raw.setdefault(row["ISIN"].strip(), {})
            for k in ("Issue Name", "Coupon Frequency", "Maturity Date", "Issue Date"):
                v = (row.get(k) or "").strip()
                if v and k not in acc:
                    acc[k] = v

    def date(s: str):
        try:
            return dt.datetime.strptime(s, "%d-%b-%Y").date()
        except ValueError:
            return None

    out = {}
    for isin, r in raw.items():
        try:
            coupon = float(r["Issue Name"].rstrip("%"))
        except (KeyError, ValueError):
            continue
        freq, maturity = FREQ.get(r.get("Coupon Frequency", "")), date(r.get("Maturity Date", ""))
        if freq and maturity and 0 < coupon <= 25:
            out[isin] = (coupon, freq, maturity, date(r.get("Issue Date", "")))
    return out


def curves(sample: Path) -> dict:
    out: dict[str, dict[float, float]] = {}
    for p in sorted((sample / corpus.CCIL).rglob("*.json")):
        for rec in json.loads(p.read_bytes()):
            day = out.setdefault(rec["date"][:10], {})
            for k, v in rec.items():
                if k.startswith("zerorate") and isinstance(v, (int, float)) and v > 0:
                    t = k[len("zerorate"):].strip("_").replace("_", ".")
                    day.setdefault(float(t), float(v))
    return {d: sorted(c.items()) for d, c in out.items() if c}


def zero_rate(crv: dict, day: str, tau: float) -> float:
    pts = crv[max(d for d in crv if d <= day)]
    if tau <= pts[0][0]:
        return pts[0][1]
    for (t0, z0), (t1, z1) in zip(pts, pts[1:]):
        if tau < t1:
            return z0 + (z1 - z0) * (tau - t0) / (t1 - t0)
    return pts[-1][1]


def request_file(terms: dict) -> bytes:
    isins = sorted(terms)
    picked = isins[:: max(1, len(isins) // 150)]
    rows = [f"{d},{i}" for d in DATES for i in picked] + [f"{DATES[-1]},INE999Z07ZZ9", f"{DATES[-1]},junk"]
    return ("valuation_date,isin\n" + "\n".join(rows) + "\n").encode()


def request_rows(body: bytes) -> list[bytes]:
    return [l for l in body.split(b"\n")[1:] if l.strip()]


def check_output(text: bytes, requests: bytes | None, ref: tuple | None) -> list[str]:
    """Violations of I1-I6 and I3; `ref` = (terms, curves) enables the repricing checks."""
    bad: dict[str, str] = {}

    def fail(code: str, detail: str) -> None:
        bad.setdefault(code, detail)

    try:
        rows = list(csv.reader(text.decode("utf-8").splitlines()))
    except (UnicodeDecodeError, csv.Error) as e:
        return [f"output does not parse: {e}"]
    if not rows or rows[0] != HEADER:
        return ["I1 header differs"]
    body = rows[1:]
    if requests is not None:
        reqs = request_rows(requests)
        if len(body) != len(reqs):
            fail("I2", f"{len(body)} rows for {len(reqs)} requests")
        for r, q in zip(body, reqs):
            m = re.fullmatch(rb"(\d{4}-\d\d-\d\d),([A-Za-z0-9]{1,32})\r?", q)
            if m and r[:2] != [m[1].decode(), m[2].decode().upper()]:
                fail("I2", f"row {r[:2]} does not echo {q!r}")
    elif not body:
        fail("I2", "no rows for the default request set")
    for n, r in enumerate(body, 2):
        if len(r) != len(HEADER):
            fail("I1", f"line {n} has {len(r)} cells")
            continue
        v = dict(zip(HEADER, r))
        status = v["status"]
        if status not in STATUSES:
            fail("I3", f"line {n} status {status!r}")
            continue
        if status in ("OUT_OF_SCOPE", "MATURED"):
            if any(v[k] for k in NUMERIC + ["days_since_trade"]):
                fail("I3", f"line {n} {status} has numbers")
            continue
        try:
            x = {k: float(v[k]) for k in NUMERIC}
            days = int(v["days_since_trade"]) if v["days_since_trade"] else None
        except ValueError:
            fail("I3", f"line {n} {status} empty or non-numeric cell")
            continue
        if not all(map(math.isfinite, x.values())):
            fail("I3", f"line {n} non-finite value")
            continue
        if not v["liquidity_bucket"] or not v["credit_tier"]:
            fail("I3", f"line {n} empty label")
        for point, a, b, c, d in (("spread_bp", "spread_lo95_bp", "spread_lo90_bp", "spread_hi90_bp", "spread_hi95_bp"),
                                  ("clean_price", "price_lo95", "price_lo90", "price_hi90", "price_hi95")):
            if not x[a] <= x[b] <= x[point] <= x[c] <= x[d]:
                fail("I4", f"line {n} {point} interval out of order")
        if not (x["sigma_bp"] > 0 and x["clean_price"] > 0 and (days is None or days >= 0)):
            fail("I5", f"line {n} sigma={x['sigma_bp']} price={x['clean_price']} days={days}")
        if ref and v["isin"] in ref[0]:
            coupon, freq, maturity, issue = ref[0][v["isin"]]
            try:
                settle = dt.date.fromisoformat(v["valuation_date"])
            except ValueError:
                fail("I3", f"line {n} invalid valuation_date {v['valuation_date']!r}")
                continue
            price = price_from_yield(settle, maturity, coupon, freq, x["ytm_pct"], issue)[0]
            if abs(price - x["clean_price"]) > 1e-6:
                fail("I6", f"line {n} price {x['clean_price']} vs repriced {price}")
            zero = zero_rate(ref[1], v["valuation_date"], (maturity - settle).days / 365.0)
            if abs(zero + x["spread_bp"] / 100.0 - x["ytm_pct"]) > 1e-8:
                fail("I7", f"line {n} ytm {x['ytm_pct']} vs zero {zero} + spread {x['spread_bp']}bp")
    return [f"{k} {d}" for k, d in bad.items()]


def run_engine(engine: Path, data: Path, out: Path, requests: Path | None):
    shutil.rmtree(out, ignore_errors=True)
    cmd = [str(engine), "run", "--in", str(data), "--out", str(out)]
    if requests:
        cmd += ["--requests", str(requests)]
    t0 = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT_S)
        code, err = p.returncode, p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        code, err = None, f"timeout after {TIMEOUT_S} s"
    file = out / "predictions.csv"
    return code, err, file.read_bytes() if file.exists() else None, time.monotonic() - t0, cmd


def check_case(case: corpus.Case, engine: Path, sample: Path, work: Path, base: bytes | None,
               std_requests: bytes, ref: tuple):
    data, out = work / "data" / case.name, work / "out" / case.name
    corpus.build(case, sample, data)
    body = None if case.default_requests else (case.requests if case.requests is not None else std_requests)
    req_path = None
    if body is not None:
        req_path = work / f"{case.name}.requests.csv"
        req_path.write_bytes(body)
    code, err, text, secs, cmd = run_engine(engine, data, out, req_path)
    fails = []
    if "panicked" in err or code is None or code < 0 or code not in (0, 2):
        fails.append(f"panic, signal, timeout or undocumented exit ({code})")
    if (case.expect == "ok" and code != 0) or (case.expect == "error" and code != 2):
        fails.append(f"expected {case.expect}, got exit {code}")
    if code == 2 and ("error:" not in err or text is not None):
        fails.append("exit 2 without 'error:' or with an output file")
    if code == 0:
        if text is None:
            fails.append("exit 0 without predictions.csv")
        else:
            fails += check_output(text, body, ref if case.terms else None)
            if case.same and base is not None and text != base:
                diff = sum(a != b for a, b in zip(text.split(b"\n"), base.split(b"\n")))
                fails.append(f"I10 output differs from the clean run ({diff} lines)")
            again, _, repeat = run_engine(engine, data, out, req_path)[:3]
            if again != 0 or repeat is None:
                fails.append(f"I8 repeat run failed (exit {again})")
            elif repeat != text:
                fails.append("I8 two runs differ")
    if case.counter and case.counter not in err:
        fails.append(f"I10 stderr lacks counter {case.counter!r}")
    shutil.rmtree(data, ignore_errors=True)
    return code, fails, err, secs, cmd, text


def check_no_lookahead(engine: Path, sample: Path, work: Path, std_requests: bytes) -> list[str]:
    """I9: dropping trades dated >= t and curves dated > t leaves the rows of date t unchanged."""
    rows = [l for l in request_rows(std_requests) if l.startswith(CUT.encode())]
    req = work / "i9.requests.csv"
    req.write_bytes(b"valuation_date,isin\n" + b"\n".join(rows) + b"\n")
    data = work / "data" / "i9"
    corpus.build(corpus.Case("i9", lambda r: None), sample, data)
    full_code, _, full = run_engine(engine, data, work / "out" / "i9_full", req)[:3]
    day = CUT.replace("-", "")
    for p in corpus.files(data, corpus.TRADES):
        if re.search(r"\d{8}", p.name)[0] >= day:
            p.unlink()
    for p in corpus.files(data, corpus.CCIL):
        if re.search(r"\d{4}-\d\d-\d\d", p.name)[0] > CUT:
            p.unlink()
    cut_code, _, cut = run_engine(engine, data, work / "out" / "i9_cut", req)[:3]
    shutil.rmtree(data, ignore_errors=True)
    if full_code != 0 or cut_code != 0 or full is None or cut is None:
        return [f"I9 run failed (exit {full_code}, {cut_code})"]
    return [] if full == cut else ["I9 rows change when later data is removed"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rev", default="HEAD")
    ap.add_argument("--bin", type=Path)
    ap.add_argument("--sample", type=Path, default=REPO / "data" / "sample")
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    if not args.sample.is_dir():
        ap.error(f"sample directory {args.sample} not found")
    HERE.joinpath("out").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HERE / "out") as tmp:
        work = Path(tmp)
        engine = args.bin.resolve() if args.bin else build_engine(args.rev, work)
        sample = args.sample.resolve()
        ref = (static_terms(sample), curves(sample))
        std = request_file(ref[0])
        base, table, failed = None, [], 0
        for case in corpus.cases():
            if args.only not in case.name and case.name != "clean":
                continue
            code, fails, err, secs, cmd, text = check_case(case, engine, sample, work, base, std, ref)
            if case.name == "clean":
                base = text
            table.append((case.name, code, secs, "; ".join(fails) or "pass"))
            if fails:
                failed += 1
                tail = " | ".join(err.strip().splitlines()[-3:])[:300]
                print(f"FAIL {case.name}: {'; '.join(fails)}\n  cmd: {' '.join(cmd)}\n  stderr: {tail}")
        fails = check_no_lookahead(engine, sample, work, std)
        failed += bool(fails)
        table.append(("no_lookahead", 0, 0.0, "; ".join(fails) or "pass"))
    width = max(len(r[0]) for r in table)
    print(f"\n{'case':<{width}}  exit  secs  result")
    for name, code, secs, result in table:
        print(f"{name:<{width}}  {code!s:>4}  {secs:4.1f}  {result}")
    print(f"\n{len(table) - failed}/{len(table)} cases pass")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
