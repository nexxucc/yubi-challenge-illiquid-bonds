# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: Vansh Jain
Institution & Roll Identifier: Vellore Institute of Technology, Chennai | 23BRS1280
GitHub Repository Link: https://github.com/nexxucc/yubi-challenge-illiquid-bonds
Target Commit Hash: [FILL at freeze]

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (median gap between trades 2 sessions, 90th percentile 25; `docs/METHOD.md`), yet holders need a daily fair value and its uncertainty. For any (date, ISIN) we estimate clean price, yield and spread with 90%/95% intervals, coverage tested out of sample.

## 2. Solution Approach with usecase
- **Steps.** (1) Place NSE trades, bond reports and CCIL curves in one folder. (2) `make run-prebuilt` or `make run` writes `out/predictions.csv`. (3) Wide intervals or non-`OK` statuses flag bonds for review.
- **Spreads, not prices:** the curve absorbs rate moves; spreads move slowly.
- **Scope:** only bonds with NSE-published terms (3,331 ISINs); others return `OUT_OF_SCOPE`.
- **Information set:** day-t curve, trades before t.

## 3. User Interface Design
A CLI with a CSV contract (`docs/contracts/output_schema.md`): one row per request, explicit status.

## 4. System Architecture & Technical Approach
- **Formulation.** Spread = YTM − CCIL zero rate at residual maturity. Two scalar Kalman filters (Cortazar et al.) track each bond's level and an issuer level with tenor slope; predictive variance grows with time since the last trade (Choi et al. 2021), with a large idiosyncratic term (Collin-Dufresne et al. 1999). Bucket blend weights fit on 2023.
- **Residual corrector.** Gradient-boosted trees (Ke et al. 2017), frozen after burn-in, shift the point forecast.
- **Calibration.** Normalized conformal scores per liquidity × market-implied credit-tier group, adaptive conformal inference (ACI: the level adapts online after misses; Gibbs & Candès 2021), a volatility-regime multiplier. Coverage is **approximate under drift**.
- **Engine.** Rust, zero dependencies: columnar panel, cached cash-flow schedules, issuer-parallel threads; matches Python reference outputs on 104,469 rows.
- Grounded in 22 papers plus NSE's methodology (`docs/METHOD.md`).

## 5. Invariants, Concurrency & Edge Conditions
Ten invariants in `tests/invariants.rs`: lo95≤lo90≤point≤hi90≤hi95 (spread and price); one row per request, no NaN/infinity; consistent price, yield and spread; byte-identical output across runs and thread counts; no look-ahead: trades or curves dated after the valuation date, and bond reports dated after the run's latest valuation date, leave its rows unchanged. A 92-case fuzz suite (`research/fuzz/`: malformed quoting, invalid bytes, NaN/1e300, truncated JSON) passes, no panics. A 32-check stress suite (`research/stress/`: reduced data, hostile requests, input variants) passes; commands in README.md.

## 6. Empirical Benchmarks & Performance Metrics
Walk-forward: six expanding half-year folds (2024H1–2026H2), 76,697 test trades, burn-in 2022–23. Interval score: 90% Winkler score, bp (width plus miss penalties; lower is better).

| Model | RMSE bp | MAE bp | Cov. 90% | Cov. 95% | Interval score |
|---|---|---|---|---|---|
| Last-trade carry (baseline) | 39.3 | 17.2 | .887 | .945 | 175.4 |
| NSE-style waterfall (baseline)* | 95.3 | 51.4 | .889 | .943 | 478.0 |
| Kalman filter + conformal intervals | 35.1 | 15.7 | .903 | .951 | 136.1 |
| **Final model** (+ tree corrector, two riskiest tiers calibrated separately) | **34.0** | **15.1** | .902 | .951 | **132.8** |
| Final model, untraded simulation (bonds hidden, n = 1,919) | 39.9 | 19.0 | .944 | .973 | 164.6 (carry 237.6) |

*Replication with substitute inputs; not NSE's actual marks.

- **Significance:** vs corrector-only model (133.2), p = .0005 (paired block bootstrap).
- **Disclosures:** 2026H2 coverage .882/.935 (2023-selected retune: .889, dropped); 2 of 44 liquidity × tier groups under-cover at 90%; asymmetric intervals dropped (lost on 2023; 131.66 on test); early choices saw test folds (`research/eval/SELECTION.md`).
- **Environment:** Intel i5-1155G7 (4 cores/8 threads), 16 GB RAM, Arch Linux, Docker 29.10.1, rustc 1.100.1 (`docs/PERFORMANCE.md`).
- **Cold build + run:** prebuilt 19.9 s (median of 3), source 85.1 s (slow link: 527 s).
- **Throughput:** 7.0M requests in 79.1 s; per-day batch p50/p95/p99 0.93/1.75/1.89 s.

## 7. Trade-Off Analysis & Scalability Limits
- **Zero dependencies vs. convenience:** reproducible offline builds, hand-written parsing.
- **Filter vs. smoother:** a smoother narrows intervals using future data.
- **Memory vs. speed:** full history held in memory (3,164 MiB for 7.0M requests).
- **Bottleneck at 10×:** replicated ×10 data: 24.8 s, 1,358 MiB; calibration (11.93 s, single-threaded) and filtering (7.10 s) dominate.
- **Proposed remediation (not built):** issuer-sharded workers (issuers are independent), per-group calibration workers, streaming per-day output, persisted filter state so daily runs process only new trades.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph). Full log: `docs/AI_AUDIT_LOG.md`.

Example: the AI assumed CCIL's date-range form returns every day; it returns two, hidden by a header parsed as data. A day-count probe caught it. Fix: per-day requests (1,186 days).
