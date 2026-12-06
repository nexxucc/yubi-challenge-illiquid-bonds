# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: Vansh Jain

Institution & Roll Number: Vellore Institute of Technology, Chennai | 23BRS1280

GitHub Repository Link: https://github.com/nexxucc/yubi-challenge-illiquid-bonds

Target Commit Hash: 038d2e3d9aa40144f33b255107ef430ea1b3cae3

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (median gap between trades 2 sessions, 90th percentile 25), yet holders need a daily fair value and its uncertainty. For any (date, ISIN) we estimate clean price, yield and spread with 90%/95% intervals, coverage tested out of sample.

## 2. Solution Approach with usecase
- **Steps.** (1) Place NSE trades, bond reports and CCIL curves in one folder. (2) `make run` (or `make run-prebuilt`) writes `out/predictions.csv`. (3) Wide intervals or non-`OK` statuses flag bonds for review.
- **Spreads, not prices:** the curve absorbs rate moves; spreads move slowly.
- **Scope:** bonds with NSE-published terms (3,331 ISINs); others return `OUT_OF_SCOPE`.
- **Information set:** day-t curve, trades before t.

## 3. User Interface Design
A command-line batch engine. Input: data folder plus optional request file (`valuation_date,isin`; default: every live bond on the latest date). Output: one CSV row per request: price, yield, spread, σ, 90%/95% spread and price bounds, days since trade, liquidity bucket, credit tier, status (`OK`, `COLD_START`, `NEAR_MATURITY`, `MATURED`, `OUT_OF_SCOPE`, `UNBOUNDED`).

## 4. System Architecture & Technical Approach
- **Formulation.** Spread = YTM − CCIL zero rate at residual maturity. Two scalar Kalman filters track each bond's level and an issuer level with tenor slope; predictive variance grows with time since the last trade, with a large idiosyncratic term. Bucket blend weights fit on 2023.
- **Residual corrector.** Gradient-boosted trees, frozen after burn-in, shift the point forecast.
- **Calibration.** Normalized conformal scores per liquidity × market-implied credit-tier group, adaptive conformal inference (ACI: the level adapts after misses), a volatility-regime multiplier. Coverage is **approximate under drift**.
- **Engine.** Rust, zero dependencies: columnar panel, cached cash-flow schedules, issuer-parallel threads (issuers are independent); matches Python reference outputs on 104,469 rows.
- Grounded in 22 papers and NSE's valuation methodology.

## 5. Invariants, Concurrency & Edge Conditions
Ten invariants, tested automatically (`cargo test`): lo95≤lo90≤point≤hi90≤hi95 (spread and price); one row per request, no NaN/infinity; price reprices from yield (ACT/365, annual effective); yield = zero rate + spread; byte-identical output across runs and thread counts; no look-ahead: trades or curves dated after the valuation date, and bond reports dated after the run's latest valuation date, leave its rows unchanged. A 92-case fuzz suite (malformed quoting, invalid bytes, NaN/1e300, truncated JSON) passes, no panics. A 32-check stress suite (reduced data, hostile requests, input variants) passes.

## 6. Empirical Benchmarks & Performance Metrics
Data: public NSE trades, bond reports, CCIL curves, 2022-01-03–2026-12-04. Walk-forward: six expanding half-year folds (2024H1–2026H2), 76,697 test trades, burn-in 2022–23. Interval score: 90% Winkler, bp (lower is better).

| Model | RMSE bp | MAE bp | Cov. 90% | Cov. 95% | Interval score |
|---|---|---|---|---|---|
| Last-trade carry (baseline) | 39.3 | 17.2 | .887 | .945 | 175.4 |
| NSE-style waterfall (baseline)* | 95.3 | 51.4 | .889 | .943 | 478.0 |
| Kalman filter + conformal intervals | 35.1 | 15.7 | .903 | .951 | 136.1 |
| **Final model** (+ tree corrector, riskiest tiers calibrated separately) | **34.0** | **15.1** | .902 | .951 | **132.8** |
| Final model, untraded simulation (bonds hidden, n = 1,919) | 39.9 | 19.0 | .944 | .973 | 164.6 (carry 237.6) |

*Replication with substitute inputs; not NSE's actual marks.

- **Significance:** vs corrector-only model (133.2), p = .0005 (paired block bootstrap).
- **Disclosures:** 2026H2 coverage .882/.935; 2 of 44 liquidity × tier groups under-cover at 90%; early design choices saw test folds (some selection bias).
- **Environment:** Intel i5-1155G7 (4 cores/8 threads), 16 GB RAM, Arch Linux, Docker 29.10.1, rustc 1.100.1.
- **Cold build + run:** source 85.1 s (slow link: 527 s), prebuilt 19.9 s.
- **Throughput:** 7.0M requests in 79.1 s; per-day batch p50/p95/p99 0.93/1.75/1.89 s.

## 7. Trade-Off Analysis & Scalability Limits
- **Zero dependencies vs. convenience:** reproducible offline builds, hand-written parsing.
- **Filter vs. smoother:** a smoother narrows intervals using future data.
- **Memory vs. speed:** full history in memory (3,164 MiB for 7.0M requests).
- **Bottleneck at 10×:** replicated ×10 data: 24.8 s, 1,358 MiB; calibration (11.93 s, single-threaded) and filtering (7.10 s) dominate.
- **Proposed remediation (not built):** issuer-sharded workers, per-group calibration workers, streaming per-day output, persisted filter state so daily runs process only new trades.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph).

Example: the AI assumed CCIL's date-range form returns every day; it returns two, hidden by a header parsed as data. A day-count probe caught it. Fix: per-day requests (1,186 days).
