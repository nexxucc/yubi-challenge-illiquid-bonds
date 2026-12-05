# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: [FILL]
Institution & Roll Identifier: [FILL | FILL]
GitHub Repository Link: [FILL]
Target Commit Hash: [FILL at freeze]

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (gap between own trades: median 2 sessions, 90th percentile 26), yet holders need a daily fair price and its uncertainty. We output, for any (date, ISIN), a clean price, yield and spread with 90%/95% intervals whose coverage we measure out of sample.

## 2. Solution Approach with use case
1. A valuation desk puts NSE trade files, NSE bond reports and CCIL curves in one folder.
2. `make run-prebuilt` (verified binary, 20.3 s cold) or `make run` (from source) writes `predictions.csv`.
3. Wide intervals flag bonds to re-mark by hand.

Trade-offs: we model **spreads over the CCIL curve**, not prices, because spreads move slowly. We price only bonds whose terms NSE publishes (3,331 ISINs). The others are `OUT_OF_SCOPE`, never guessed. Valuation is end-of-day: day-t curve, trades strictly before t.

## 3. User Interface Design
A command-line tool with a CSV contract (`docs/contracts/output_schema.md`): one row per request, always, with an explicit status.

## 4. System Architecture & Technical Approach
- **Spread state-space model.** Two scalar Kalman filters per day. One tracks each bond's own spread level. The other tracks an issuer level plus a tenor slope, pooled across the issuer's bonds. Observation noise falls with traded value. Predictive variance grows with time since the last trade, which is the mathematical source of the confidence. The two are blended with weights per liquidity bucket, fit on 2023.
- **Calibration.** Normalized conformal scores |y−μ|/σ, Mondrian groups (liquidity × market-implied risk group), adaptive conformal inference (ACI) for drift, and a pooled volatility-regime multiplier. Coverage is **approximate under drift**, not guaranteed; we report it per group.
- **Credit tier.** No public ratings exist. Tiers are issuer spread ranks computed at run time from data before t, labelled market-implied.
- **Engine.** Rust, zero runtime dependencies, columnar panel, cached cash-flow schedules. Price↔yield: ACT/365, annual-effective (checked by repricing the data). Golden files enforce parity with the Python (polars) reference.

## 5. Invariants, Concurrency & Edge Conditions
Tested in `tests/invariants.rs` (I1–I10):
- **Ordering:** lo95 ≤ lo90 ≤ point ≤ hi90 ≤ hi95, for both spread and price.
- **Row coverage:** one row per request; no NaN or inf.
- **Exact repricing:** price ↔ yield ↔ spread consistent.
- **Byte-identical determinism:** two runs give the same output.
- **No look-ahead:** appending future trades or curves changes nothing for day t.
- **No panics on bad input:** we fuzzed malformed CSV quoting, invalid bytes, NaN/1e400, truncated JSON, empty days and missing columns.

Statuses cover matured, near-maturity, never-traded and thin-history cases.

## 6. Empirical Benchmarks & Performance Metrics
Walk-forward test: 6 half-year expanding folds (2024H1–2026H2), 76.7k out-of-sample trades, burn-in 2022–23. Winkler score is the 90% interval score in bp: lower is better.

| Model | RMSE bp | MAE bp | cov90 | cov95 | Winkler90 |
|---|---|---|---|---|---|
| B1 carry last spread | 39.7 | 17.3 | .886 | .945 | 176.4 |
| C1 Kalman stack | 34.8 | 15.6 | .891 | .947 | 151.5 |
| **C3 final** | 35.1 | 15.7 | .903 | .951 | **136.1** |
| C3, masked bonds (n=1,919, median hidden gap 10 sessions) | 41.1 | 20.3 | .934 | .972 | 166.0 (B1: 237.6) |

- **Significance:** C3 beats B1 on every fold (block bootstrap p < 0.001).
- **Coverage:** per-fold cov90 is .888–.916.
- **Selection bias:** some design choices saw the test folds. We disclose this in `research/eval/SELECTION.md`, and later tuning used 2023 only.
- **Build and run time:** cold Docker build + run has a median of 83.5 s over 3 runs (8 threads, 16 GB). Full data loads in 0.39 s.

## 7. Trade-Off Analysis & Scalability Limits
- **Dependencies:** zero dependencies give a fast, reproducible build, at the cost of hand-written CSV/JSON parsing.
- **Filter, not smoother:** the smoother would give tighter intervals but uses the future.
- **At 10× data:** the per-day sequential filter is the bottleneck. Issuers are independent, so we would parallelise over issuers with rayon and memory-map the input.
- **Network:** the 323 MB base image download dominates a cold build; `Dockerfile.prebuilt` is the fallback.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph). Full log: `docs/AI_AUDIT_LOG.md`.

Example: the AI assumed CCIL's date-range form returns every day in the range. It returns only the last 2 business days, because the HTML header row had been parsed as data. A live probe caught the day-count mismatch. Fix: one request per day; 1,186 curve days, sha256-verified.
