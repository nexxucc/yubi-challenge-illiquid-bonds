"""Cut data/sample/ from data/raw/. Usage: python3 -I make_sample.py RAW_DIR OUT_DIR

Keeps every file and day; keeps the rows of ISINs whose issuer code (first 7 characters of the
ISIN) falls in a fixed hash bucket. Rows are copied byte for byte. Curves are copied whole.
"""
import csv
import hashlib
import sys
from pathlib import Path

ONE_IN = 5


def fields(line):
    return next(csv.reader([line.decode("utf-8-sig", "replace")]), [])


def keep(line, column):
    """Bucket by the ISIN column only: issuer names also contain words starting with IN."""
    row = fields(line)
    isin = row[column].strip() if column < len(row) else ""
    return len(isin) == 12 and hashlib.sha256(isin[:7].encode()).digest()[0] % ONE_IN == 0


def main(raw, out):
    for src in sorted(raw.rglob("*")):
        if not src.is_file() or src.suffix not in (".csv", ".json") or src.name == "MANIFEST.json":
            continue
        data = src.read_bytes()
        if src.suffix == ".csv":
            lines = data.splitlines(keepends=True)
            head = next(
                (i for i, l in enumerate(lines) if [f.strip() for f in fields(l)][:1] in (["Trade Date"], ["Sectype"])),
                None,
            )
            if head is None:
                sys.exit(f"{src}: no header row")
            column = [f.strip() for f in fields(lines[head])].index("ISIN")
            body = [l for l in lines[head + 1:] if keep(l, column)]
            data = b"".join(lines[:head + 1] + body)
        dst = out / src.relative_to(raw)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
