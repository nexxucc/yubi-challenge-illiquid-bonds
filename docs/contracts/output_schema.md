# Output schema — `out/predictions.csv`

One row per (valuation_date, isin) requested. CSV, header row, `.` decimal, no NaN/inf (use empty only where marked nullable).

| column | type | unit | notes |
|---|---|---|---|
| valuation_date | date | YYYY-MM-DD | |
| isin | str | 12 chars | |
| status | enum | | OK, COLD_START, NEAR_MATURITY, MATURED, OUT_OF_SCOPE, UNBOUNDED |
| clean_price | f64 | per ₹100 face | point estimate |
| ytm_pct | f64 | % | |
| spread_bp | f64 | bp | **yield spread**: ytm_pct (annual-effective) minus the CCIL zero rate at the bond's residual maturity, as published (no compounding conversion). Not a z-spread; see docs/METHOD.md |
| sigma_bp | f64 | bp | model predictive std of spread |
| spread_lo90_bp, spread_hi90_bp | f64 | bp | conformal 90% interval |
| spread_lo95_bp, spread_hi95_bp | f64 | bp | conformal 95% interval |
| price_lo90, price_hi90, price_lo95, price_hi95 | f64 | per ₹100 | monotone image of the spread interval |
| days_since_trade | i32 | trading days | NSE sessions in the input since this ISIN's last usable trade dated < t (nullable if never traded) |
| liquidity_bucket | str | | Mondrian group label |
| credit_tier | str | | market-implied tier (not a rating) |

Invariants: lo95 ≤ lo90 ≤ point ≤ hi90 ≤ hi95 (spread and price); every requested row present; status ≠ OK rows still have all numeric fields unless status is OUT_OF_SCOPE/MATURED (then numeric fields empty).

## v1 freeze additions

**Input request file** `--requests <csv>` with header `valuation_date,isin` (ISIN trimmed, upper-case). If absent: one row per ISIN in the latest NSE bond report that is not matured, at the last trading date in the data. Output rows keep the request order; every request row gets its own output row, duplicates included (never merged).

**Status rules (first match wins):**
1. `OUT_OF_SCOPE` — ISIN is not an INE…07/08 corporate debenture with fixed coupon + maturity in NSE's bond report (user decision 2026-12-05), or valuation_date is before the bond's issue date (counted on stderr). Numerics empty; `credit_tier`, `liquidity_bucket` empty.
2. `MATURED` — maturity_date ≤ valuation_date. Numerics empty.
3. `NEAR_MATURITY` — τ ≤ 0.25 y (`model_spec.md` §2); all numerics present, interval from the **pooled** conformal window (model_spec §3 step 3, then step 4).
4. `COLD_START` — in scope but no own trade before valuation_date; priced from issuer/tier pooling; all numerics present, `days_since_trade` empty.
5. `UNBOUNDED` — exactly when model_spec §3 step 4 (static artifact quantile) was used, i.e. neither the group's ACI/windowed quantile nor the pooled window was finite. A group→pooled fallback (step 2/3) is NOT UNBOUNDED. Numerics present.
6. `OK` otherwise.

**Sign and segments.** `spread_bp` may be negative (tax-free PSU bonds trade ~150 bp below the CCIL zero curve); never clip it. Tax-free bonds are their own pooling segment (see `data_schema.md` flag `tax_free`).

**Information set.** Every number for (t, isin) uses only data dated < t (real-time filter; never the smoother). Exception (user decision 2026-12-05, EOD valuation): the CCIL curve of day t itself may be used (curve_lag=0); if day t has no curve, use the latest curve dated < t, never a later one. Trades dated t (any bond) are never used.

**Static terms are point-in-time.** In a run, an NSE bond report whose file-name date is after the latest valuation_date of the run is ignored (counted on stderr: `bond report: after valuation date, ignored: N`); terms are merged from the remaining reports. For a single-date run, as in the default run, no report dated after the valuation date is used. The walk-forward evaluation (`engine eval`) uses the final terms from all reports; later NSE corrections touch about 10 of the 3,331 in-scope bonds.

**Valuation dates after the last curve.** A valuation_date later than the last CCIL curve in the input is valued on the last available curve, and its interval does not widen for the calendar gap.

**Invariants (tested in tests/invariants.rs and asserted by the research pipeline):**
- I1 header and column order exactly as the table above.
- I2 one output row per request row; `valuation_date`/`isin` echo the request.
- I3 no NaN/inf anywhere; empty cells only where allowed above.
- I4 spread: lo95 ≤ lo90 ≤ spread_bp ≤ hi90 ≤ hi95; price: lo95 ≤ lo90 ≤ clean_price ≤ hi90 ≤ hi95 (price bounds are the image of the *opposite* spread bounds).
- I5 sigma_bp > 0; clean_price > 0; days_since_trade ≥ 0.
- I6 repricing: clean_price equals the price of ytm_pct under the bond's ACT/365 annual-effective convention within 1e-6.
- I7 ytm_pct equals CCIL zero (interpolated per `model_spec.md`) + spread_bp/100 consistently with I6.
- I8 determinism: two runs on the same input give byte-identical output.
- I9 no-lookahead: appending trades dated ≥ t, CCIL curves dated > t, or NSE bond reports dated after the run's latest valuation date, does not change any row for date t.
- I10 bad input rows (unparseable, NaN, missing columns) are skipped and counted on stderr; the binary never panics.
