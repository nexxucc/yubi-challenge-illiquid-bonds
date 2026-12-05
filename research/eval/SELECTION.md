# Model selection log: what was compared on which data 

Rule from 2026-12-05 09:16 onward: choices are made on **2023 only** (the last burn-in year); test folds
F1-F6 (2024H1-2026H2) are only reported. Before that, some *design* choices were informed by test-fold
results. They are listed here so the reader can discount them.

## Chosen on burn-in / 2023 only (no test data)
- Kalman filter hyperparameters (pool and own): fit on 2022-23 by CRPS (`make fit`).
- Blend weights per liquidity bucket: 2023 MAE grid.
- Conformal settings of C2/C3: ACI gamma 0.01, window 500, alpha shift 0.01 (target .09/.045): 2023 coverage >= nominal
  with the smallest Winkler. (So MED-5 "gamma on 2023" is already satisfied for the frozen model.)
- Regime multiplier short window (10 days, clip [0.7, 2]): 2023 selection.
- Fallback matrix constants, tier map, static quantiles: burn-in.

## Compared on the test folds (design choices informed by test results)
| comparison | test winkler90 | what it decided |
|---|---|---|
| B0, B1, B2, B3, NW baselines | 177.4 / 176.2 / 479 / 192.6 / 206.7 | B1 picked as incumbent baseline |
| L2 pooled filter without / with tenor slope | 163.2 / 162.5 | slope factor kept |
| L2 pooled vs per-ISIN own filter | 162.8 / 162.1 (own better liquid, worse illiquid) | motivated the two-filter blend (weights then set on 2023) |
| curve_lag 0 vs 1 | differences < 0.3 | lag0 used (user decision, not a metric choice) |
| C1 conformal: Mondrian by liquidity only (ACI 0.002) | 151.5 | test coverage by credit tier (tier5 .74) motivated the liquidity x risk groups of C2 |
| C2 vs C3 (regime multiplier) | 134.9 / 135.6 (p = .97) | test fold F3 under-coverage (.853) motivated adding a regime layer; its window was then picked on 2023 |
| pass-through (beta) correction to the curve move | MAE gain 0.5 % | not adopted |

Robustness rows (not used for selection): `C2_masked_lag0`, `C3_masked_lag0` (gap-matched masking, `masking_C3.md`).

Number of model variants that reached the test folds: 5 baselines + 4 L2 rows + C1, C2, C3 (lag0/lag1 duplicates
excluded). The final C3 margin over B1 (135.6 vs 176.4, p < 0.001) is far larger than the spread among these
variants, so the selection bias from these comparisons is small relative to the reported gain.
