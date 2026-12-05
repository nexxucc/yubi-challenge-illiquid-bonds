# Method

Equations and parameters are frozen in `docs/contracts/model_spec.md`; this page explains the choices.

## Information set
A value for (t, ISIN) uses trades dated strictly before t and the CCIL zero curve of day t (end-of-day valuation). If day t has no curve, the latest earlier curve. Filter only, never the smoother.

## Price, yield, spread
- NSE's weighted average price is the **clean** price per ₹100; its yield is **annual-effective, ACT/365**. Verified by repricing: median |reprice − WAP| = 0.010 for annual payers (data_schema §).
- **Spread definition (yield spread).** `spread_bp = 100 × (ytm_pct − z_t(τ))`, where z_t(τ) is the CCIL zero rate at the bond's residual maturity τ, linearly interpolated, used as published (no compounding conversion).
  - It is not a z-spread: it ignores the coupon timing along the curve, and compounding differences between CCIL zeros and an annual-effective YTM land in the spread level.
  - This does not bias prices: the engine models the spread, adds it back to the same z_t(τ), and reprices from that YTM (invariant I7), so the definition is internally consistent.
  - A z-spread (constant shift of the whole zero curve that reprices the bond) is the cleaner economic quantity. It would be adopted only if a walk-forward bootstrap test shows a gain.

## Model (C5 = C3 + residual corrector + tier 3/4 calibration split)
Full equations and parameters: `docs/contracts/model_spec.md` (v2.0).
- **Own-bond filter.** A scalar Kalman filter (local level) on each bond's spread. Observation noise falls with traded value. Predictive variance grows with the sessions since the last trade.
- **Issuer filter.** A second filter tracks an issuer level plus a tenor slope, pooled across the issuer's bonds. It prices bonds that trade rarely or never.
- **Blend.** The two forecasts are mixed with one weight per liquidity bucket, fit on 2023 only.
- **Calibration.** Normalized scores |y−μ|/σ, conformal quantiles per Mondrian group (liquidity bucket × market-implied risk group), ACI on the level, and a pooled volatility-regime multiplier.
- **Fallbacks.** If a group window is thin, the pooled window is used. The fallback spread level uses only the 20 sessions before t.
- **Residual corrector (C4).** A LightGBM ensemble (15 leaves, 256 rounds, L1 loss) fit on the burn-in only, then frozen and switched off for dates ≤ 2023-12-31. It adds a correction to the C3 point forecast from features dated before t. The strongest features are the curve move since the bond's last trade and its last residual. The engine evaluates the dumped trees natively. Some tree thresholds sit about 1e-13 from data values, so a different floating-point order can flip a leaf (largest seen: 0.019 bp).
- **Tier 3/4 split (C5).** Calibration groups R3 and R4 are separate, a choice made on 2023 data. Tier-4 test coverage at 90% rose from .87–.88 to .89–.91.
- **Statuses.** COLD_START, NEAR_MATURITY, UNBOUNDED and the rest are defined in `docs/contracts/output_schema.md`.

## Papers that shaped decisions
- Cortazar, Schwartz & Naranjo: Kalman filtering with missing observations. This is our state-space treatment of no-trade days.
- Choi, Kronlund & Oh: staleness is predictable. Time since the last trade drives the predictive variance.
- Collin-Dufresne, Goldstein & Martin: spread changes are mostly bond-specific. We keep a large idiosyncratic noise term.
- Jithendranathan (Indian ratings): ratings are not sufficient for Indian credit risk. Hence a market-implied tier with issuer type.
- Hosseinkhani et al.: marginal coverage hides undercovered cells. Hence Mondrian groups and per-group coverage reports.
- Gibbs & Candès: adaptive conformal inference gives long-run coverage under drift. This is our ACI step, including the rule for infinite intervals.

## Deliberately not built
- **Own Nelson–Siegel(-Svensson) or dynamic NS curve:** CCIL already publishes a fitted zero curve. The curve error is small next to the spread error.
- **Kalman smoother:** it uses future data, which breaks real-time valuation.
- **Profile-guided optimisation:** a full run takes about 1.7 s, and the build dominates total time.

## Comparison with an NSE-style valuation baseline
`research/baselines/nse_waterfall.py` follows NSE's published corporate bond valuation waterfall as closely as our data allows. We had no quotes, primary-market data or ratings, so the market-implied tier stands in for "similar issuer". On the same 76,697 out-of-sample trades it scores MAE 51.4 bp and Winkler90 478. A variant tuned after seeing the results scores 35.8 bp and 370. C5 scores 15.1 bp and 132.8. The baseline is weak mainly because of these data substitutions and NSE's ₹5 crore lot rule. So this shows only that C5 beats our approximation of the method. It does not show that C5 beats NSE's actual valuations.

## Calibration claim
Conformal coverage is finite-sample valid under exchangeability. Bond spreads drift, so ours is **approximate** (adaptive/online). We report coverage per fold and per group instead of claiming a guarantee. Known weak spots: 2026H2 cov90 is .882. A retuned ACI grid chosen on 2023 data barely moved it and lowered overall coverage, so it was dropped (`research/eval/SELECTION.md`). 2 of 44 liquidity × tier cells still under-cover at 90%.
