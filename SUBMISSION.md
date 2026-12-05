# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: [FILL]
Institution & Roll Identifier: [FILL | FILL]
GitHub Repository Link: [FILL]
Target Commit Hash: [FILL at freeze]

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (gap between trades: median 2 sessions, p90 26), yet holders need a daily fair price and its uncertainty. We output, for any (date, ISIN), a clean price, yield and spread with 90%/95% intervals whose coverage we measure out of sample.

## 2. Solution Approach with use case
1. A valuation desk puts NSE trade files, NSE bond reports and CCIL curves in one folder.
2. `make run-prebuilt` (verified binary, 23.4 s cold) or `make run` (from source) writes `predictions.csv`.
3. Wide intervals flag bonds to re-mark.

Trade-offs: we model **spreads over the CCIL curve**, which move slowly, not prices. We price only bonds whose terms NSE publishes (3,331 ISINs). The others are `OUT_OF_SCOPE`, never guessed. End-of-day valuation: day-t curve, trades before t.

## 3. User Interface Design
A CLI with a CSV contract (`docs/contracts/output_schema.md`): one row per request, with an explicit status.

## 4. System Architecture & Technical Approach
- **Spread state-space model.** Two scalar Kalman filters: each bond's own spread level, and an issuer level plus tenor slope pooled across its bonds. Predictive variance grows with time since the last trade: the source of the confidence. Blend weights per liquidity bucket are fit on 2023.
- **Residual corrector (C4).** A gradient-boosted tree ensemble, fit on burn-in and frozen, corrects the point forecast. C5 splits calibration groups for tiers 3/4.
- **Calibration.** Normalized conformal scores |y−μ|/σ, Mondrian groups (liquidity × market-implied risk group), adaptive conformal inference (ACI) for drift, and a pooled volatility-regime multiplier. Coverage is **approximate under drift**, not guaranteed; we report it per group.
- **Credit tier.** No public ratings exist; tiers are market-implied issuer spread ranks from data before t.
- **Engine.** Rust, zero dependencies. Price↔yield ACT/365 annual-effective, verified by repricing. Golden files enforce parity with the Python reference.

## 5. Invariants, Concurrency & Edge Conditions
Tested in `tests/invariants.rs` (I1–I10):
- **Ordering:** lo95 ≤ lo90 ≤ point ≤ hi90 ≤ hi95, for both spread and price.
- **Row coverage:** one row per request; no NaN or inf.
- **Exact repricing:** price ↔ yield ↔ spread consistent.
- **Determinism:** byte-identical output across runs and thread counts.
- **No look-ahead:** appending future trades or curves changes nothing for day t.
- **No panics on bad input:** 92-case fuzz suite (bad quoting, invalid bytes, NaN/1e300, truncated JSON, missing columns) passes.

## 6. Empirical Benchmarks & Performance Metrics
Walk-forward: 6 half-year expanding folds (2024H1–2026H2), 76.7k out-of-sample trades, burn-in 2022–23. Winkler90 = 90% interval score in bp (lower is better).

| Model | RMSE bp | MAE bp | cov90 | cov95 | Winkler90 |
|---|---|---|---|---|---|
| B1 carry last spread | 39.7 | 17.3 | .886 | .945 | 176.4 |
| B4 NSE-style waterfall* | | 51.4 | | | 478 |
| C3 Kalman + conformal | 35.1 | 15.7 | .903 | .951 | 136.1 |
| **C5 final** (C4, tier 3/4 split) | 34.0 | **15.1** | .902 | .951 | **132.8** |
| C5, masked bonds (n=1,919, median gap 10) | | 19.0 | .944 | .973 | 164.6 (B1: 237.6) |

*Our replication with substitutes for quotes and ratings; not NSE's actual marks.

- **Significance:** C5 beats C4 (133.2, p = .0005); C4 beats C3; C3 beats B1 (block bootstrap).
- **Tried and dropped:** asymmetric intervals (C6) lost on 2023, our pre-fixed rule, though test favoured them (131.7).
- **Known limitation:** 2026H2 coverage .882/.935; no 2023-chosen setting fixes it (the 2023-selected retune gave .889; dropped). 2 of 44 cells under-cover at 90%.
- **Selection bias:** early choices saw test folds; disclosed in `research/eval/SELECTION.md`.
- **Cold build + run (good link):** prebuilt 23.4 s, from source 69.4 s; slow-link source build 527 s, mostly image pull.

## 7. Trade-Off Analysis & Scalability Limits
- **Dependencies:** zero dependencies keep the build reproducible; CSV/JSON parsing is hand-written.
- **Measured scale (8 threads):** full data 3,695 rows in 1.87 s; all 5,890 ISINs × 1,192 days = 7.0M requests in 79 s (42k priced/s, 3.2 GiB); per-day batch p50/p95/p99 0.93/1.75/1.89 s; synthetic ×10 replica 24.8 s. Issuers run in parallel (1→8 threads: 4.3→1.9 s).
- **Network:** the 323 MB image pull dominates a cold source build.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph). Full log: `docs/AI_AUDIT_LOG.md`.

Example: the AI assumed CCIL's date-range form returns every day; it returns only the last 2, hidden by a header row parsed as data. A day-count probe caught it. Fix: one request per day; 1,186 curve days, sha256-verified.
