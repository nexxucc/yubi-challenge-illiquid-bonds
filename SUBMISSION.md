# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: Vansh Jain
Institution & Roll Identifier: Vellore Institute of Technology, Chennai | 23BRS1280
GitHub Repository Link: https://github.com/nexxucc/yubi-challenge-illiquid-bonds
Target Commit Hash: [FILL at freeze]

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (median gap between trades 2 sessions, 90th percentile 25; `docs/METHOD.md`), yet holders need a daily fair value and its uncertainty. For any (date, ISIN) we estimate clean price, yield and spread with 90%/95% intervals, coverage verified out of sample.

## 2. Solution Approach with usecase
- **Steps.** (1) A desk places NSE trades, bond reports and CCIL curves in one folder. (2) `make run-prebuilt` or `make run` writes `out/predictions.csv`. (3) Wide intervals and non-`OK` statuses flag bonds for review.
- **Spreads, not prices:** spreads move slowly; the curve absorbs rate moves.
- **Scope:** only bonds whose terms NSE publishes (3,331 ISINs) are priced; others return `OUT_OF_SCOPE`, never a guess.
- **Information set:** day-t curve, trades before t; filtering, never smoothing.

## 3. User Interface Design
A CLI with a CSV contract (`docs/contracts/output_schema.md`): one row per request, explicit status.

## 4. System Architecture & Technical Approach
- **Formulation.** Spread = YTM − CCIL zero rate at residual maturity. Two scalar Kalman filters (Cortazar et al.) track each bond's level and an issuer level with tenor slope; predictive variance grows with time since the last trade (Choi et al. 2021), with a large idiosyncratic term (Collin-Dufresne et al. 1999). Blend weights per liquidity bucket are fit on 2023.
- **Corrector.** Gradient-boosted trees (Ke et al. 2017), frozen after burn-in, shift the point forecast.
- **Calibration.** Normalized conformal scores in Mondrian groups (liquidity × market-implied tier), adaptive conformal inference (Gibbs & Candès 2021), a volatility-regime multiplier. Coverage is **approximate under drift**.
- **Engine.** Rust, zero dependencies: columnar panel, cached cash-flow schedules, issuer-parallel threads; matches the Python reference on 104,469 golden rows.
- Grounded in 22 papers plus NSE's methodology (`docs/METHOD.md`).

## 5. Invariants, Concurrency & Edge Conditions
Tested in `tests/invariants.rs` (I1–I10): lo95 ≤ lo90 ≤ point ≤ hi90 ≤ hi95 (spread and price); one row per request, no NaN/infinity; consistent price, yield and spread; byte-identical output across runs and thread counts; no look-ahead (later data leaves day-t rows unchanged). A 92-case fuzz suite (`research/fuzz/`: malformed quoting, invalid bytes, NaN/1e300, truncated JSON) passes without panics.

## 6. Empirical Benchmarks & Performance Metrics
Walk-forward: six half-year expanding folds (2024H1–2026H2), 76,697 out-of-sample trades, burn-in 2022–23. Winkler90: 90% interval score (bp; lower is better).

| Model | RMSE bp | MAE bp | cov90 | cov95 | Winkler90 |
|---|---|---|---|---|---|
| B1 carry last spread | 39.3 | 17.2 | .887 | .945 | 175.4 |
| B4 NSE-style waterfall* | 95.3 | 51.4 | .889 | .943 | 478.0 |
| C3 Kalman + conformal | 35.1 | 15.7 | .903 | .951 | 136.1 |
| **C5 shipped** | **34.0** | **15.1** | .902 | .951 | **132.8** |
| C5, masked bonds (n = 1,919) | 39.9 | 19.0 | .944 | .973 | 164.6 (B1 237.6) |

*Replication with substitute inputs; not NSE's actual marks.

- **Significance:** C5 beats C4 (133.2), p = .0005, paired block bootstrap.
- **Disclosures:** 2026H2 coverage .882/.935 (2023-selected retune: .889, dropped); 2 of 44 cells under-cover at 90%; asymmetric intervals (C6) lost on 2023 and were dropped despite 131.66 on test; early choices saw test folds (`research/eval/SELECTION.md`).
- **Environment:** Intel i5-1155G7 (4 cores/8 threads), 16 GB RAM, Arch Linux, Docker 29.10.1, rustc 1.100.1 (`docs/PERFORMANCE.md`).
- **Cold build + run:** prebuilt 19.9 s (median of 3), source 85.1 s; slow link 527 s.
- **Throughput:** 7.0M requests (5,890 ISINs × 1,192 days) in 79.1 s; per-day batch p50/p95/p99 0.93/1.75/1.89 s.

## 7. Trade-Off Analysis & Scalability Limits
- **Zero dependencies vs. convenience:** reproducible offline builds, hand-written parsing.
- **Filter vs. smoother:** smoothing narrows intervals but uses future data.
- **Memory vs. speed:** the full history stays in memory (3,164 MiB for 7.0M requests).
- **Bottleneck at 10×:** a replicated ×10 run took 24.8 s, 1,358 MiB; calibration (11.93 s, single-threaded) and filtering (7.10 s) dominate.
- **Proposed remediation (not built):** issuer-sharded workers (issuers are independent); per-group calibration workers; streaming per-day output; persisted filter state so daily runs process only new trades.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph). Full log: `docs/AI_AUDIT_LOG.md`.

Example: the AI assumed CCIL's date-range form returns every day; it returns two, masked by a header parsed as data. A day-count probe caught it; fix: one request per day (1,186 days).
