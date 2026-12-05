# Sample data

A cut of the raw NSE and CCIL files, same layout and file names, so the engine reads it like the full
data. Made by `python3 -I make_sample.py <raw dir> <this dir>`.

- Time span: every file of the raw set (trade days 2022-01-03 to 2026-12-04), so the burn-in and
  filter histories are intact.
- Instruments: ISINs whose issuer code (first 7 characters) hashes into 1 bucket of 5
  (`sha256(code)[0] % 5 == 0`). The rule looks only at the code, never at prices or outcomes.
  Rows are copied byte for byte.
- Curves: all CCIL zero-curve files, unchanged.
- Result: 51,171 trade rows (full: 353,094) and 24,170 bond report rows (full: 203,789).

Scores and credit tiers computed on this sample are **not** the full-data ones: tiers are ranks
across the issuers present, and pooling sees fewer issuers. Use it to run the pipeline, not to
quote accuracy.

Sources: NSE corporate bond trade and bond reports, CCIL zero rates.
