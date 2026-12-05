# Validation design

## What we predict
For bond *i* on day *t*: the weighted-average yield `y_it` reported by NSE, scored in
spread space `s_it = y_it − z_t(τ_it)` (bp), where `z_t` is the CCIL zero curve of day *t*
(linear interpolation between 0.5y knots, placeholder 0.0 knots dropped) and
`τ_it = (maturity − t)/365`. Because `z_t(τ)` is known at prediction time, the error in
spread bp equals the error in yield bp. Price metrics come from the yield via the cashflow
schedule (later, once the coupon schedules in research/data exist).

## Information set (no look-ahead)
- A prediction for day *t* uses **trade rows dated < t only** (all ISINs, including the
  same issuer). Same-day trades of other bonds are NOT used (strict reading of the team rule;
  it also matches an end-of-previous-day snapshot).
- The CCIL curve of day *t* **is** used (exogenous market input, published end of day *t*;
  B1 "spread + today's curve" needs it). Confirmed: the day-t curve is allowed (end-of-day valuation).
- Static terms (coupon, maturity, issuer) are contractual and treated as known for every
  ISIN regardless of report date. Credit tier / issuer rank: burn-in 2022-01-03 → 2023-12-31 only.

## Evaluation rows = real out-of-sample trades
Every valid ISIN-day observation on a test day is an evaluation point: the model has not
seen it, and its gap (days since that ISIN last traded) is the **real** illiquidity gap.
So the test set already has the judge's target distribution of gaps; no synthetic masking
is needed for the headline score.
- Valid observation: in scope (corporate, has coupon + maturity), WAY present and in
  (0, 30)%, price per ₹100 (WAP ≤ 200), total value > 0, τ > 0.25y.
- Rows of ISINs never seen before *t* are scored separately (`COLD_START`, matrix only).

Gap-matched masking (secondary check): for liquid ISINs (gap = 1 day) on a test
day, additionally hide their last *g* days, with *g* drawn from the empirical gap distribution
of illiquid trades in the burn-in window. Reported as a robustness line, not the headline.

## Folds (walk-forward, expanding)
| fold | fit (hyperparams, tiers) | test |
|---|---|---|
| F1 | 2022-01-03 → 2023-12-22 | 2024-01-01 → 2024-06-30 |
| F2 | … → 2024-06-21 | 2024-07-01 → 2024-12-31 |
| F3 | … → 2024-12-24 | 2025-01-01 → 2025-06-30 |
| F4 | … → 2025-06-23 | 2025-07-01 → 2025-12-31 |
| F5 | … → 2025-12-24 | 2026-01-01 → 2026-06-30 |
| F6 | … → 2026-06-23 | 2026-07-01 → 2026-12-04 |
Purge/embargo: 5 trading days between end of fit and start of test. Filter states
(Kalman) run continuously through time; only *parameters* are frozen per fold.
Conformal calibration is online: on day *t*, the quantile uses the scores of the trailing
W trading days (< t). This is valid in real time and needs no separate calibration fold.

## Metrics (research/eval/metrics.py)
rmse_bp, mae_bp, cov90, cov95, width90_bp, winkler90 (headline), winkler95, CRPS (Gaussian
closed form), pinball, PIT KS. All overall, per fold, and per liquidity bucket:
gap = 1, 2–5, 6–20, 21–60, 61+ trading days, cold start.

## Significance
`block_bootstrap_pvalue`: paired moving-block bootstrap over days (block 10 days, 2000
resamples) of the per-row Winkler90 difference; one-sided p for "candidate better".
Accept a change only if p < 0.05 overall and it does not lose on any fold by > 2%.
