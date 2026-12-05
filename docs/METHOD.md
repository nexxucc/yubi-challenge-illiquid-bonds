# Method

Equations and parameters are frozen in `docs/contracts/model_spec.md`; this page explains the choices.

## Information set
A value for (t, ISIN) uses trades dated strictly before t and the CCIL zero curve of day t (end-of-day valuation). If day t has no curve, the latest earlier curve. Filter only, never the smoother.
- **Static terms are point-in-time.** A valuation run ignores NSE bond reports dated after its latest valuation date, so a report published later (for example a corrected maturity or coupon frequency) cannot change an earlier valuation. For a single-date run, such as the default run, this means no report dated after the valuation date is used. The walk-forward evaluation uses the final terms from all reports; later NSE corrections touch about 10 of the 3,331 in-scope bonds.
- **Dates after the last curve.** A valuation date later than the last CCIL curve in the input is valued on the last available curve. Its interval does not widen for the calendar gap.

## Data facts
On the cleaned panel (`research/data/build.py`: 114,516 ISIN-days, 3,331 ISINs), the gap between consecutive trades of the same bond is 2 trading sessions at the median, 25 at the 90th percentile and 188 at the 99th.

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
- **Tier 3/4 split (C5).** Calibration groups R3 and R4 are separate, a choice made on 2023 data. The 2023 eligibility floor for this step was fixed after the fact (`research/eval/SELECTION.md`). Tier-4 test coverage at 90% rose from .87–.88 to .89–.91.
- **Statuses.** COLD_START, NEAR_MATURITY, UNBOUNDED and the rest are defined in `docs/contracts/output_schema.md`.

## Literature
The design draws on a review of 22 papers and NSE's corporate bond valuation methodology; all are listed under References. The ones that shaped a decision:
- Cortazar, Schwartz & Naranjo (n.d.): Kalman filtering with missing observations, our state-space treatment of no-trade days.
- Choi, Kronlund & Oh (2021): stale pricing is predictable, so time since the last trade drives the predictive variance.
- Collin-Dufresne, Goldstein & Martin (1999): spread changes are mostly bond-specific, so a large idiosyncratic noise term is kept.
- Jithendranathan (n.d., ratings): ratings are not sufficient statistics for Indian credit risk; hence a market-implied tier with issuer type.
- Hosseinkhani (n.d.): marginal coverage can hide under-covered cells; hence Mondrian groups and per-group coverage reports.
- Gibbs & Candès (2021): adaptive conformal inference keeps long-run coverage under drift; this is the ACI step, including the rule for infinite intervals.
- Ke et al. (2017): LightGBM, used for the residual corrector.
- NSE (2026): the valuation waterfall that the NSE-style baseline follows.
- Considered, not adopted: conformalized quantile regression (Romano, Patterson & Candès 2019) for asymmetric intervals; Nelson–Siegel factor forecasting (Diebold & Li 2002), not needed because CCIL publishes a fitted curve.

## Deliberately not built
- **Own Nelson–Siegel(-Svensson) or dynamic NS curve:** CCIL already publishes a fitted zero curve. The curve error is small next to the spread error.
- **Kalman smoother:** it uses future data, which breaks real-time valuation.
- **Profile-guided optimisation:** a full run on the complete data takes 1.87 s (`docs/PERFORMANCE.md`), and the build dominates total time.

## Walk-forward results
Out-of-sample test folds F1–F6 (2024H1–2026H2), 76,697 priced trades, curve lag 0. Values as written by `research/eval` to the results log, rounded to the precision shown in `SUBMISSION.md`.

| Model | RMSE bp | MAE bp | cov90 | cov95 | Winkler90 | CRPS |
|---|---|---|---|---|---|---|
| B1 carry last spread | 39.284 | 17.193 | 0.8865 | 0.9454 | 175.444 | |
| B4 NSE-style waterfall | 95.302 | 51.354 | 0.889 | 0.943 | 477.999 | |
| B4a, tuned after seeing results | 75.767 | 35.754 | 0.887 | 0.947 | 370.096 | |
| C3 Kalman + conformal | 35.077 | 15.655 | 0.9025 | 0.9512 | 136.071 | 12.992 |
| C4 C3 + residual corrector | 33.980 | 15.109 | 0.9024 | 0.9515 | 133.198 | 12.668 |
| C5 shipped | 33.980 | 15.109 | 0.9020 | 0.9512 | 132.791 | 12.668 |
| C5, gap-matched masked targets (n = 1,919) | 39.863 | 19.038 | 0.9442 | 0.9734 | 164.582 | 15.872 |

B1 on the same masked targets: Winkler90 237.6 (`research/eval/masking_C5.md`). C5 vs C4: p = .0005, paired block bootstrap (`research/eval/SELECTION.md`).

## Comparison with an NSE-style valuation baseline
`research/baselines/nse_waterfall.py` follows NSE's published corporate bond valuation waterfall as closely as our data allows. We had no quotes, primary-market data or ratings, so the market-implied tier stands in for "similar issuer". On the same 76,697 out-of-sample trades it scores MAE 51.4 bp and Winkler90 478. A variant tuned after seeing the results scores 35.8 bp and 370. C5 scores 15.1 bp and 132.8. The baseline is weak mainly because of these data substitutions and NSE's ₹5 crore lot rule. So this shows only that C5 beats our approximation of the method. It does not show that C5 beats NSE's actual valuations.

## Calibration claim
Conformal coverage is finite-sample valid under exchangeability. Bond spreads drift, so ours is **approximate** (adaptive/online). We report coverage per fold and per group instead of claiming a guarantee. **Known limitation: 2026H2 (fold F6) coverage is .882 / .935.** No setting chosen on 2023 data fixes it. A grid of 48 ACI and regime settings (3 × 2 × 4 × 2), selected on 2023, picked γ = 0.005, W = 250; only that setting was scored on the test folds. That raised F6 90% coverage only from .882 to .889, while overall coverage fell to .897 / .948 (F4 .880 / .937). It was tried and dropped (`research/eval/SELECTION.md`). 2 of 44 liquidity × tier cells still under-cover at 90%.

## References
Papers 1–22 are cited in the version held in the review; dates are those printed on that version ("n.d." when none is printed).

1. Jacobsen, S., Venkataraman, K. & Xu, D. X. (January 2026). Illiquidity meets intelligence: AI-driven price discovery in corporate bonds. Working paper.
2. Boudry, W. I., Liu, C. H., Mühlhofer, T. & Torous, W. N. (October 2022). Assessing proxies for market prices of thinly traded assets with scheduled cash flows. MIT Center for Real Estate Research Paper No. 22/09.
3. Cortazar, G., Schwartz, E. S. & Naranjo, L. F. (n.d.). Term structure estimation in markets with infrequent trading. Working paper.
4. Vochozka, M. & Vrbka, J. (n.d.). Calibration that counts: Conformal prediction intervals for automated valuation models. Working paper.
5. Chen, X., Li, H., Lu, Y. & Zhou, R. (September 2024). Unveiling nonlinear dynamics in catastrophe bond pricing: A machine learning perspective. Working paper.
6. Hosseinkhani, N. T. (n.d.). False confidence in machine-learning asset pricing. Working paper.
7. Cici, G., Gibson, S. & Merrick, J. J., Jr. (July 2010). Missing the marks? Dispersion in corporate bond valuations across mutual funds. Working paper.
8. Cici, G., Gibson, S., Gündüz, Y. & Merrick, J. J., Jr. (2014). Market transparency and the marking precision of bond mutual fund managers. Deutsche Bundesbank Discussion Paper No. 09/2014.
9. Choi, J., Kronlund, M. & Oh, J. Y. J. (July 2021). Sitting bucks: Stale pricing in fixed income funds. Working paper.
10. Robertson, A. Z. & Spiegel, M. (November 2017). Better bond indices and liquidity gaming the rest. Working paper.
11. Jithendranathan, T. (n.d.). A corporate bond market in transition: Trading activity, credit risk, and issuer heterogeneity in India. Working paper.
12. Jithendranathan, T. (n.d.). Credit ratings and the pricing of risk in the Indian corporate bond market. Working paper.
13. Müller, M., Reichenbacher, M., Schuster, P. & Uhrig-Homburg, M. (August 2025). Expected bond liquidity. Working paper.
14. Cabrol, A., Drobetz, W., Otto, T. & Puhan, T. (December 2023). Predicting corporate bond illiquidity via machine learning. Working paper.
15. Bell, S., Kakhbod, A., Lettau, M. & Nazemi, A. (November 2025). Glass box machine learning and corporate bond returns. Working paper.
16. Bianchi, D., Büchner, M. & Tamoni, A. (April 2020). Bond risk premia with machine learning. Working paper.
17. Longstaff, F., Mithal, S. & Neis, E. (April 2004). Corporate yield spreads: Default risk or liquidity? New evidence from the credit-default swap market. NBER Working Paper 10418.
18. Chen, L., Lesmond, D. A. & Wei, J. (April 2005). Corporate yield spreads and bond liquidity. Working paper.
19. Collin-Dufresne, P., Goldstein, R. S. & Martin, J. S. (November 1999). The determinants of credit spread changes. Working paper.
20. Diebold, F. X. & Li, C. (August 2002). Forecasting the term structure of government bond yields. PIER Working Paper 02-026.
21. Romano, Y., Patterson, E. & Candès, E. J. (2019). Conformalized quantile regression. arXiv:1905.03222.
22. Gibbs, I. & Candès, E. J. (2021). Adaptive conformal inference under distribution shift. arXiv:2106.00170.
23. National Stock Exchange of India (July 2026). Corporate Bonds Valuation Methodology Document.
24. Ke, G., Meng, Q., Finley, T., Wang, T., Chen, W., Ma, W., Ye, Q. & Liu, T.-Y. (2017). LightGBM: A highly efficient gradient boosting decision tree. *Advances in Neural Information Processing Systems 30*.
