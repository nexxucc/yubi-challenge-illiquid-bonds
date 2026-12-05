# Problem 2 – Illiquid Asset Valuation & Uncertainty Calibration

Candidate Name: [FILL]
Institution & Roll Identifier: [FILL | FILL]
GitHub Repository Link: [FILL]
Target Commit Hash: [FILL at freeze]

## 1. Problem Definition
Most Indian corporate bonds do not trade on a given day (gap between trades: median 2 sessions, p90 26), yet holders need a daily fair price and its uncertainty. We output, for any (date, ISIN), a clean price, yield and spread with 90%/95% intervals whose coverage we measure out of sample.

## 2. Solution Approach with use case
1. A valuation desk puts NSE trade files, NSE bond reports and CCIL curves in one folder.
2. `make run-prebuilt` (verified binary, 47 s cold median) or `make run` (from source) writes `predictions.csv`.
3. Wide intervals flag bonds to re-mark.

Trade-offs: we model **spreads over the CCIL curve**, not prices, because spreads move slowly. We price only bonds whose terms NSE publishes (3,331 ISINs). The others are `OUT_OF_SCOPE`, never guessed. Valuation is end-of-day: day-t curve, trades strictly before t.

## 3. User Interface Design
A CLI with a CSV contract (`docs/contracts/output_schema.md`): one row per request, with an explicit status.

## 4. System Architecture & Technical Approach
- **Spread state-space model.** Two scalar Kalman filters: each bond's own spread level, and an issuer level plus tenor slope pooled across its bonds. Predictive variance grows with time since the last trade: the source of the confidence. Blend weights per liquidity bucket are fit on 2023.
- **Residual corrector (C4).** A gradient-boosted tree ensemble, fit on burn-in and frozen, shifts the point forecast using features dated before t.
- **Calibration.** Normalized conformal scores |y−μ|/σ, Mondrian groups (liquidity × market-implied risk group), adaptive conformal inference (ACI) for drift, and a pooled volatility-regime multiplier. Coverage is **approximate under drift**, not guaranteed; we report it per group.
- **Credit tier.** No public ratings exist. Tiers are issuer spread ranks computed at run time from data before t, labelled market-implied.
- **Engine.** Rust, zero dependencies. Price↔yield ACT/365 annual-effective, verified by repricing. Golden files enforce parity with the Python reference.

## 5. Invariants, Concurrency & Edge Conditions
Tested in `tests/invariants.rs` (I1–I10):
- **Ordering:** lo95 ≤ lo90 ≤ point ≤ hi90 ≤ hi95, for both spread and price.
- **Row coverage:** one row per request; no NaN or inf.
- **Exact repricing:** price ↔ yield ↔ spread consistent.
- **Byte-identical determinism:** two runs give the same output.
- **No look-ahead:** appending future trades or curves changes nothing for day t.
- **No panics on bad input:** 92-case fuzz suite (bad quoting, invalid bytes, NaN/1e300, truncated JSON, missing columns) passes.

## 6. Empirical Benchmarks & Performance Metrics
Walk-forward test: 6 half-year expanding folds (2024H1–2026H2), 76.7k out-of-sample trades, burn-in 2022–23. Winkler score is the 90% interval score in bp: lower is better.

| Model | RMSE bp | MAE bp | cov90 | cov95 | Winkler90 |
|---|---|---|---|---|---|
| B1 carry last spread | 39.7 | 17.3 | .886 | .945 | 176.4 |
| C1 Kalman stack | 34.8 | 15.6 | .891 | .947 | 151.5 |
| B4 NSE-style waterfall* | | 51.4 | | | 478 |
| C3 Kalman + conformal | 35.1 | 15.7 | .903 | .951 | 136.1 |
| **C4 final** (C3 + corrector) | | **15.1** | .902 | .952 | **133.2** |
| C3, masked bonds (n=1,919, median gap 10) | 41.1 | 20.3 | .934 | .972 | 166.1 (B1: 237.6) |

*Our replication with substitutes for quotes and ratings; not NSE's actual marks.

- **Significance:** C4 beats C3 (CRPS 12.67 vs 12.99) and C3 beats B1, block bootstrap p < 0.001.
- **Coverage weak spots:** 2026H2 cov90 .884; tier-4 cells under-cover (.87–.88) while tier 3 over-covers, because one Mondrian group pools them.
- **Selection bias:** early design choices saw test folds (`research/eval/SELECTION.md`); later tuning used 2023 only.
- **Cold build + run:** prebuilt 47.0 s median (31–70 s); from source 171–407 s depending on the link, so it can exceed 180 s on slow links.

## 7. Trade-Off Analysis & Scalability Limits
- **Dependencies:** zero dependencies keep the build reproducible; CSV/JSON parsing is hand-written.
- **Filter, not smoother:** a smoother uses the future.
- **At 10× data:** the sequential filter is the bottleneck; issuers are independent, so parallelise over issuers.
- **Network:** the 323 MB base image download dominates a cold build; `Dockerfile.prebuilt` is the fallback.

## 8. AI Assistance Audit Log
Tools: Claude Code (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5), CodeRabbit CLI (code review), graphify (paper graph). Full log: `docs/AI_AUDIT_LOG.md`.

Example: the AI assumed CCIL's date-range form returns every day; it returns only the last 2 business days, hidden because the HTML header was parsed as data. A day-count probe caught it. Fix: one request per day; 1,186 curve days, sha256-verified.
