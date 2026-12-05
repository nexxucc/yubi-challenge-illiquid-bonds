# Data schema — v1.1, 2026-12-05 (review fixes: tax_free token, burn-in tier, odd first coupon, masking)

All numbers measured on the real files. Reproduce: `cd research/data && uv run python recon.py && uv run python build.py && uv run python test_data.py` (~20 s).
Code: `research/data/`. Parquet (not committed): `research/data/out/{panel,static,curve}.parquet`.

## 1. Raw inputs (`data/raw/`, read-only, untrusted). No CRLF, no quoted fields.
### 1.1 NSE trades `nse_cbm_trades/{YYYY}/cbm_trd{YYYYMMDD}.csv`
Header on line 1, 8 columns by position:
`Trade Date (dd-Mon-yyyy), ISIN (trailing space: trim), Last Trade Price, Last Trade Value (₹ lakh), Total Trade Value (₹ lakh), Last Trade Yield %, Weighted Average Price, Weighted Average Yield %`.
One row per ISIN-day. 353,094 rows, 1,192 days (2022-01-03 → 2026-12-04), 20,311 ISINs. No duplicate (date, ISIN); date always matches the file name; 1 ISIN is not 12 chars.
Anomalies: yield `-` (WAY 125 rows, last yield 72); WAY = 0 10, WAY > 30 214 (max 549.5); WAP = 0 7, WAP > 200 8,615 (max 249,574), WAP in (0,50) 1,853; total value = 0.00 lakh 1,160 (tiny trades, rounding).

### 1.2 NSE month-end static `nse_bond_report/Corporate_bond_report_{YYYY-MM-DD}.csv`
latin-1; 5 preamble lines, header on line 6; 25 columns (read by header name). 56 reports, 203,789 rows, 15,615 ISINs.
Used: `ISIN, Issuer, Sectype, Issue Name (coupon), Issue Desc, Face Value, Issue Date, Maturity Date (dd-Mon-yyyy), Coupon Frequency, Day Count Convention`. `Credit Rating`, `Step up Coupons`, `Floating Benchmark` are always empty.

### 1.3 CCIL zero curve `ccil_zero_rates/{YYYY}/zero_rates_{date}.json`
Array of records; keys `date` ("YYYY-MM-DD hh:mm:ss.0"), `zerorate00, zerorate0_5, zerorate01, … zerorate_10, zerorate_10_5, …` = tenor 0 … 50.5 y step 0.5, in % p.a. 1,186 days.
**Drop every value ≤ 0** (placeholders: 40.5–50 y on 518 days up to 2024-02-20; 50.5 y always). Valid range 3.51–8.22 %. **Also drop values > 100** (% p.a.): junk input, none in the current data.
7 trade days have no curve (2022-02-07, 2024-01-31, 2025-06-20, 2025-07-08, 2025-08-01, 2025-10-21, 2026-10-12): carry the previous curve forward (latest earlier one, **never** a later one). 2022-07-12 has a curve but no trades.

## 2. Static table: one row per ISIN (merge rule — the engine reproduces it)
Order all report rows by (report date, row order in file). For each field take the **latest non-empty** value. `floating` = any report has Issue Name `RESET` (case-insensitive).
- `coupon_pct` = latest Issue Name with a trailing `%` removed, parsed as number (forms seen: `7.99%`, `8.6070`).
- `coupon_freq` = Yearly 1, Half Yearly 2, Quarterly 4, Monthly 12; anything else (`0` = cumulative, blank, `41`, …) = null.
- `issuer_code` = ISIN chars 1–7 (stable across issuer renames; 822 ISINs show >1 name spelling).
- `issuer_type` ∈ PSU, HFC, BANK, NBFC, OTHER: ordered regexes on the upper-cased name, first match wins (`research/data/issuers.py`). PSU = central public sector only; state-government bodies are OTHER.
- `tax_free` = Sectype ∈ {PF, IF} **or** upper(Issue Desc) matches `TAX.?FREE|(?:\b|\d)TF(?:[^A-Z]|$)` (TF not followed by a letter, so the tickers TFCI/TFBL/TFSIL do not match).
This research table merges all reports (final terms), and so does the engine's walk-forward evaluation; later NSE corrections touch about 10 of the 3,331 in-scope bonds. The engine's valuation run is point-in-time: it ignores reports dated after the run's latest valuation date (`output_schema.md`, Information set). Note: 4,222 of 83,447 in-scope rows from 2024 on trade before the first month-end report that lists their ISIN.

Columns of `static.parquet`: `isin, issuer_code, issuer_name, sectype, issue_desc, tax_free, coupon_pct, floating, daycount, coupon_freq, face_value, issue_date, maturity_date, issuer_type, credit_tier`.

## 3. Conventions (verified by repricing WAY against WAP)
- `WAP` is a **clean** price per ₹100 face (the dirty-price hypothesis misses by ~3.8 for annual coupons).
- `WAY` is an **annual effective** yield; time = **ACT/365**; settlement = **trade date** (T+0 vs T+1 cannot be told apart from clean prices).
- Coupon dates step back from maturity by 12/freq months (day clamped to month end, no business-day roll). Cash flow = coupon_pct/freq per period, + 100 at maturity.
- `dirty = Σ CF·(1+y)^(−days/365)` over dates > settle; `accrued = coupon_pct·(settle − previous coupon date)/365`; `clean = dirty − accrued`. Modified duration = Macaulay/(1+y). Reference code: `research/data/schedule.py`.
- Fit: median |reprice − WAP| = 0.007 (annual), 0.029 (half-yearly), 0.074 (quarterly), 0.023 (monthly). Compounding at coupon frequency is clearly wrong (error ~0.6–1.0).
- **Odd first coupon**: if previous schedule date < issue_date ≤ settle, accrued = coupon_pct·(settle − issue_date)/365 and the first coupon = coupon_pct·(first coupon date − issue_date)/365 (affects 9,406 rows; 4 more pass price_ok). Otherwise as above.
- NSE day count: ACT/365 for all in-scope ISINs except 2 marked 30by360, which also reprice under ACT/365 → **use ACT/365 for everything**. (PLAN §2's Actual/Actual claim is not supported by the data.)

## 4. Scope (user decision 2026-12-05) and exclusion counts
**ISIN-level (static only; otherwise `OUT_OF_SCOPE`)**: `INE` + chars 8–9 ∈ {07, 08}; present in a bond report; not floating; 0 < coupon_pct ≤ 25; maturity present; coupon_freq not null; face_value = 100. → 5,214 ISINs, of which 3,331 traded.
**Row-level (training/label rows)**: maturity > trade date; 0 < WAY ≤ 30; 20 ≤ WAP ≤ 200.

| step (applied in order) | rows removed | ISINs removed |
|---|---|---|
| not an INE debenture (07/08) | 47,260 | 10,768 |
| ISIN absent from NSE bond reports | 183,134 | 5,842 |
| floating (RESET) coupon | 1,422 | 148 |
| coupon missing | 2 | 1 |
| zero coupon (redemption amount unknown) | 1,294 | 114 |
| no maturity (incl. perpetuals) | 5,289 | 90 |
| frequency not Y/HY/Q/M | 102 | 1 |
| traded on/after maturity | 20 | 2 |
| WAY missing or outside (0,30] | 39 | 10 |
| WAP outside [20,200] | 16 | 4 |
| **kept: 114,516 rows, 3,331 ISINs, 252 issuer codes** | | |

(coupon > 25 % and face ≠ 100 removed nothing.) ~84 in-scope rows per day (median).

## 5. `panel.parquet` — one row per (date, isin), sorted
| column | type | meaning |
|---|---|---|
| date, day_idx | date, u32 | day_idx = 0-based position in the NSE trading calendar (all 1,192 raw days) |
| isin, issuer_code, issuer_type, sectype, tax_free | | from §2 |
| credit_tier | i32 | §6; 0 = unranked |
| wap, way_pct | f64 | VWAP clean price, VWAP yield % (**target**) |
| ltp, lty_pct | f64 | last trade price / yield (yield nullable) |
| ttv_lakh, ltv_lakh | f64 | total / last trade value, ₹ lakh. No trade count exists |
| coupon_pct, coupon_freq, issue_date, maturity_date | | terms |
| tau_y | f64 | (maturity − date)/365 |
| mod_duration, accrued | f64 | §3, at way_pct |
| curve_date, zero_pct | date, f64 | latest curve dated ≤ date; linear interpolation at tau_y, flat outside |
| spread_bp | f64 | (way_pct − zero_pct)·100. Negative is real (tax-free). Never clip |
| px_err | f64 | reprice(way_pct) − wap |
| price_ok | bool | \|px_err\| ≤ 1.0. False = static terms do not describe the bond (amortising etc.) |
| outlier | bool | same (date, issuer_code, tax_free) group with ≥3 bonds and \|spread − median\| > 5·max(1.4826·MAD, 20 bp) |
| valid | bool | ttv_lakh > 0 and tau_y > 0.25 |
| gap_days | i32 | trading days since this ISIN's previous panel row (null on its first) |

`curve.parquet`: long `date, tenor_y, zero_pct` (placeholders dropped).

`spread_bp` is a yield spread (annual-effective YTM − published zero rate at residual maturity, no compounding conversion), not a z-spread; see docs/METHOD.md.

**Leakage rules.** `spread_bp`, `zero_pct`, `price_ok`, `outlier` of a row use that day's data: they are labels/quality flags. A feature for day t may use rows dated < t only; a prediction for t uses the latest curve dated **≤ t** (user decision 2026-12-05: EOD valuation, curve_lag=0; review fix). Trades dated t are never used. Static bond terms are merged across all month-end reports (contractual terms); the no-lookahead invariant I9 covers trades and curves only. Do not use a target row's own flags as features.
Recommended training/eval filter: `valid & price_ok & ~outlier` → 103,817 rows (76,169 from 2024 on).

Counts: price_ok 109,803 (95.9 %; half-yearly only 72 %, mostly one amortising ISIN, INE516Y07444); outlier 989; tax_free 3,337 rows / 106 ISINs (median spread −130 bp vs +140 bp for the rest).

## 6. Market-implied credit tier (**not a rating**)
Burn-in rows: date ≤ 2023-12-31, price_ok, not outlier, not tax_free. Per issuer_code: n rows and median spread_bp. Keep issuers with n ≥ 10, sort by (median, issuer_code), tier = rank·5 // N + 1 (1 = tightest). Others → 0.
**panel.credit_tier = 0 for date ≤ 2023-12-31** (no look-ahead); static.credit_tier is the shipped issuer map and applies only to later dates.
129 ranked issuers. Median spread by static (shipped-map) tier, all years: T1 69, T2 100, T3 126, T4 197, T5 427, unranked 300 bp.
**Evaluate only from 2024-01-01** (the tier uses 2022–23). Input without 2022–23 history → every tier 0 (engine must handle it, or ship the issuer→tier map in the artifact).

## 7. Gaps (illiquidity)
Gap between consecutive own trades of in-scope ISINs, trading days: q25 1, q50 2, q75 7, q90 25, q95 53, q99 188; 29 % > 5 days, 12 % > 20 days; 278 ISINs trade once.

## 8. Validation helpers (`research/data/masking.py`)
- `walk_forward_folds(panel)` → 5 expanding folds: test 100 days each (consecutive, last ends 2026-12-04), calib 60 days, purge 5 days train→calib and calib→test. First test day_idx 692.
- `pseudo_illiquid_targets(panel, fold.test, fit_before=fold.train[1])` → 30 % of eligible (valid, price_ok, non-outlier) test trades with `mask_gap` drawn from train-period gaps ≥ 6 days and `visible_to = day_idx − mask_gap` (hide the ISIN's own rows after it) and `true_gap` = day_idx − last visible own trade (≥ mask_gap; bucket by this). 2.5k–4.4k targets per fold, median true_gap 18–23. Empty frame if no gap ≥ min_gap exists.
- Primary metric should still be all real out-of-sample trades, bucketed by their true gap; masking is the robustness check.
