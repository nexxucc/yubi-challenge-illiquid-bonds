"""Scale and throughput benchmark of the engine on the real data set.

Usage: python3 scripts/bench_scale.py RAW_DIR ENGINE WORK_DIR [curve] [throughput] [replicated] [threads]
(no stage named: all four). Subsets and outputs go under WORK_DIR; RAW_DIR is only read.

If the engine prints lines `timing: <stage>=<seconds>` on stderr when ENGINE_TIMINGS=1 is set, the
per-stage medians are reported too. Peak memory is the child's maximum resident set size (wait4).
"""
import csv
import hashlib
import io
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

REPEAT = 3
SAMPLE_DAYS = 100
REPLICAS = 10


def measure(engine, data, work, requests=None, cpus=None, repeat=REPEAT):
    """Median wall seconds, peak RSS (MiB), per-stage medians and rows written."""
    cmd = [str(engine), "run", "--in", str(data), "--out", str(work / "out")]
    if requests:
        cmd += ["--requests", str(requests)]
    if cpus:
        ids = sorted(os.sched_getaffinity(0))[:cpus]
        cmd = ["taskset", "-c", ",".join(map(str, ids))] + cmd
    walls, peaks, stages = [], [], {}
    for _ in range(repeat):
        with open(work / "stderr.txt", "wb") as err:
            t0 = time.perf_counter()
            p = subprocess.Popen(cmd, stderr=err, env={**os.environ, "ENGINE_TIMINGS": "1"})
            _, status, usage = os.wait4(p.pid, 0)
            walls.append(time.perf_counter() - t0)
        p.returncode = os.waitstatus_to_exitcode(status)
        text = (work / "stderr.txt").read_text()
        if p.returncode:
            sys.exit(f"engine failed ({p.returncode}) on {data}:\n{text[-2000:]}")
        peaks.append(usage.ru_maxrss / 1024)
        for name, sec in re.findall(r"^timing: (\w+)=([0-9.]+)", text, re.M):
            stages.setdefault(name, []).append(float(sec))
    rows = int(re.search(r"engine: (\d+) rows", text).group(1))
    return {"wall": statistics.median(walls), "rss": max(peaks), "rows": rows,
            "stages": {k: statistics.median(v) for k, v in stages.items()}}


def table_lines(path):
    """(preamble + header, header fields, data lines) of an input CSV, bytes preserved."""
    lines = path.read_bytes().splitlines(keepends=True)
    for i, line in enumerate(lines):
        row = [f.strip() for f in next(csv.reader([line.decode("utf-8-sig", "replace")]), [])]
        if row[:1] in (["Trade Date"], ["Sectype"]):
            return lines[: i + 1], row, lines[i + 1:]
    sys.exit(f"{path}: no header row")


def isin_of(line, column):
    row = next(csv.reader([line.decode("utf-8", "replace")]), [])
    return row[column].strip() if column < len(row) else ""


def trade_date(path):
    d = re.search(r"cbm_trd(\d{8})", path.name).group(1)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def copy_tree(raw, dst, rows_of=None, trade_files=None):
    """Copy RAW to dst. rows_of(path, header, lines) rewrites CSV rows; trade_files limits trade days."""
    shutil.rmtree(dst, ignore_errors=True)
    n = 0
    for src in sorted(raw.rglob("*")):
        if not src.is_file() or src.suffix not in (".csv", ".json") or src.name == "MANIFEST.json":
            continue
        is_trade = src.parent.parent.name == "nse_cbm_trades"
        if is_trade and trade_files is not None and src not in trade_files:
            continue
        out = dst / src.relative_to(raw)
        out.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix == ".json":
            shutil.copyfile(src, out)
            continue
        head, columns, body = table_lines(src)
        if rows_of:
            body = rows_of(columns, body)
        if is_trade:
            n += len(body)
        out.write_bytes(b"".join(head + body))
    return n


def by_issuer(percent):
    def rows_of(columns, body):
        c = columns.index("ISIN")
        return [l for l in body
                if int.from_bytes(hashlib.sha256(isin_of(l, c)[:7].encode()).digest()[:4], "big") % 100 < percent]
    return rows_of


def curve(raw, engine, work):
    days = sorted((raw / "nse_cbm_trades").rglob("*.csv"), key=trade_date)
    print("\n### Scale-down on real subsets")
    for cut in ("issuers", "days"):
        points = []
        for pct in (10, 25, 50, 100):
            data = work / f"{cut}-{pct}"
            if cut == "issuers":
                n = copy_tree(raw, data, rows_of=by_issuer(pct))
            else:  # the most recent pct % of trading days; reports and curves stay whole
                n = copy_tree(raw, data, trade_files=set(days[-max(1, len(days) * pct // 100):]))
            m = measure(engine, data, work)
            points.append((n, m["wall"], m["rss"]))
            stages = " ".join(f"{k}={v:.3f}" for k, v in m["stages"].items())
            print(f"| {cut} | {pct} % | {n:,} | {m['rows']:,} | {m['wall']:.2f} | {m['rss']:.0f} | {stages or '-'} |",
                  flush=True)
            shutil.rmtree(data)
        for label, i in (("time", 1), ("peak memory", 2)):
            x = [math.log(p[0]) for p in points]
            y = [math.log(p[i]) for p in points]
            k = statistics.linear_regression(x, y).slope
            print(f"{cut}: {label} grows as (trade rows)^{k:.2f}; extrapolated (not measured) to 10x: "
                  f"{points[-1][i] * 10 ** k:.0f} {'s' if i == 1 else 'MiB'}")


def calendar_and_isins(raw):
    days = sorted(trade_date(p) for p in (raw / "nse_cbm_trades").rglob("*.csv"))
    isins = set()
    for p in sorted((raw / "nse_bond_report").glob("*.csv")):
        _, columns, body = table_lines(p)
        c = columns.index("ISIN")
        isins.update(i for i in (isin_of(l, c).upper() for l in body)
                     if len(i) == 12 and i.startswith("INE") and i[7:9] in ("07", "08"))
    return days, sorted(isins)


def write_requests(path, days, isins):
    with open(path, "w") as fh:
        fh.write("valuation_date,isin\n")
        for d in days:
            fh.write("".join(f"{d},{i}\n" for i in isins))


def throughput(raw, engine, work):
    days, isins = calendar_and_isins(raw)
    req = work / "requests.csv"
    write_requests(req, days, isins)
    print(f"\n### Throughput: {len(isins):,} debenture ISINs x {len(days):,} trading days", flush=True)
    m = measure(engine, raw, work, requests=req, repeat=1)
    counts = {}
    with open(work / "out" / "predictions.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            counts[row["status"]] = counts.get(row["status"], 0) + 1
    priced = sum(v for k, v in counts.items() if k not in ("OUT_OF_SCOPE", "MATURED"))
    print(f"{m['rows']:,} requests ({priced:,} priced) in {m['wall']:.1f} s wall, one run including input parsing: "
          f"{m['rows'] / m['wall']:,.0f} requests/s, {priced / m['wall']:,.0f} priced valuations/s; "
          f"peak memory {m['rss']:.0f} MiB")
    print("statuses:", " ".join(f"{k}={v:,}" for k, v in sorted(counts.items())))
    print("stages:", m["stages"] or "-")
    (work / "out" / "predictions.csv").unlink()
    req.unlink()
    picks = [days[i * (len(days) - 1) // (SAMPLE_DAYS - 1)] for i in range(SAMPLE_DAYS)]
    lat = []
    for d in picks:
        write_requests(req, [d], isins)
        lat.append(measure(engine, raw, work, requests=req, repeat=1)["wall"])
    q = statistics.quantiles(lat, n=100, method="inclusive")
    print(f"per-day batch latency (per-request time is not separable): {SAMPLE_DAYS} days, one process per day "
          f"including full history load, {len(isins):,} requests each: "
          f"p50 {q[49]:.2f} s, p95 {q[94]:.2f} s, p99 {q[98]:.2f} s")


def replicated(raw, engine, work):
    """The real data REPLICAS times, copy k > 0 under new issuer codes (and issuer names)."""
    codes = set()
    for p in sorted(raw.rglob("*.csv")):
        _, columns, body = table_lines(p)
        c = columns.index("ISIN")
        codes.update(i[3:7] for i in (isin_of(l, c) for l in body) if len(i) == 12)
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    spare = (a + b + c + d for a in reversed(alphabet) for b in alphabet for c in alphabet for d in alphabet)
    spare = (s for s in spare if s not in codes)
    maps = [{code: next(spare) for code in sorted(codes)} for _ in range(REPLICAS - 1)]

    def rows_of(columns, body):
        c = columns.index("ISIN")
        name = columns.index("Issuer") if "Issuer" in columns else None
        out = list(body)
        rows = list(csv.reader([l.decode("utf-8", "replace") for l in body]))
        for k, table in enumerate(maps, 1):
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            for row in rows:
                if c >= len(row) or len(row[c].strip()) != 12:
                    continue
                row = list(row)
                i = row[c].strip()
                row[c] = i[:3] + table[i[3:7]] + i[7:]
                if name is not None and name < len(row):
                    row[name] += f" R{k}"
                w.writerow(row)
            out.append(buf.getvalue().encode())
        return out

    data = work / "replicated"
    copy_tree(raw, data, rows_of=rows_of)
    m = measure(engine, data, work)
    print(f"\n### Replicated x{REPLICAS} (synthetic: real rows copied under relabelled issuers)")
    print(f"{m['rows']:,} rows priced in {m['wall']:.2f} s, peak memory {m['rss']:.0f} MiB; "
          f"stages: {m['stages'] or '-'}")
    shutil.rmtree(data)


def threads(raw, engine, work):
    print("\n### Threads (CPU affinity), full data set, default requests")
    allowed = len(os.sched_getaffinity(0))
    for n in (1, 2, 4, 8):
        if n > allowed:
            print(f"| {n} | skipped: only {allowed} CPUs permitted |")
            continue
        m = measure(engine, raw, work, cpus=n)
        stages = " ".join(f"{k}={v:.3f}" for k, v in m["stages"].items())
        print(f"| {n} | {m['wall']:.2f} | {m['rss']:.0f} | {stages or '-'} |", flush=True)


def main():
    raw, engine, work = (Path(a).resolve() for a in sys.argv[1:4])
    # WORK_DIR is written to and emptied: it must not share any part of the tree with RAW_DIR.
    if raw == work or raw in work.parents or work in raw.parents:
        sys.exit(f"RAW_DIR ({raw}) and WORK_DIR ({work}) must not contain each other")
    work.mkdir(parents=True, exist_ok=True)
    stages = {"curve": curve, "throughput": throughput, "replicated": replicated, "threads": threads}
    for name in sys.argv[4:] or stages:
        stages[name](raw, engine, work)


if __name__ == "__main__":
    main()
