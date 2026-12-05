"""Compare regenerated model files with the committed ones.

Usage: compare_artifacts.py <tolerance> <committed> <regenerated> [<committed> <regenerated> ...]
CSV and JSON files must have the same shape; numbers may differ by `tolerance` (relative above 1, absolute below).
"""
import csv
import json
import math
import sys


def walk(a, b, tol, where, worst):
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        for k in a:
            walk(a[k], b[k], tol, f"{where}.{k}", worst)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            walk(x, y, tol, f"{where}[{i}]", worst)
    elif a != b:
        try:
            x, y = float(a), float(b)
        except (TypeError, ValueError):
            raise SystemExit(f"DIFFERENT {where}: {str(a)[:80]!r} != {str(b)[:80]!r}")
        d = abs(x - y) / max(1.0, abs(x))
        if not (d <= tol or (math.isnan(x) and math.isnan(y))):
            raise SystemExit(f"DIFFERENT {where}: {x} != {y} (difference {d:.3g} > {tol:g})")
        worst[0] = max(worst[0], d)


def load(path):
    with open(path, newline="") as fh:
        return list(csv.reader(fh)) if path.endswith(".csv") else json.load(fh)


if len(sys.argv) < 4 or len(sys.argv) % 2:
    sys.exit("usage: compare_artifacts.py <tolerance> <committed> <regenerated> [<committed> <regenerated> ...]")
tol = float(sys.argv[1])
for old, new in zip(sys.argv[2::2], sys.argv[3::2]):
    worst = [0.0]
    walk(load(old), load(new), tol, old, worst)
    same = open(old, "rb").read() == open(new, "rb").read()
    print(f"match {old}: " + ("byte-identical" if same else f"largest difference {worst[0]:.3g}"))
