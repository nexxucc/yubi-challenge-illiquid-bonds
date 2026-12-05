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
| LightGBM residual corrector on C3 (`gbdt.py`): refit per fold (C4X) / frozen on burn-in (C4F) / frozen, no correction on or before 2023-12-31 (C4) | 130.9 / 133.3 / 133.2 | hyperparameters chosen on 2023 only (12-point grid, fit 2022); C4 adopted because it is the only variant consistent with the no-look-ahead rule for a shipped model (fitted on burn-in, inactive inside it), not because of its test score |
| C4 conformal: groups R34 vs R3/R4 (`recal.py` step 1, default settings) | C5 (R3/R4) 132.8 vs C4 133.2, p = .0005; tier-4 test c90 .87-.88 -> .89-.91 | R3/R4 chosen on 2023 (tier-4 c90 .866 -> .904, winkler90 148.56 -> 148.36) and adopted as C5. Neither grouping reaches nominal 95 % in 2023 (both c95 .9476); the eligibility floor for this step was set afterwards to the incumbent grouping's own 2023 coverage, which R3/R4 meets (c90 .9069 vs .9055, c95 equal) |
| C5 + grid over ACI gamma {.005, .01, .02}, window {250, 500}, regime window {0, 5, 10, 20}, clamp {[.7, 2], [.5, 3]} (`recal.py` step 2, logged as C5grid) | 132.3, but cov90 .897 / cov95 .948 (F4 .880 / .937); F6 c90 .889 vs .882 | 2023 picked gamma .005, window 250 (only variants with 2023 cov95 >= .95 qualify); dropped because it under-covers on the test folds (adoption gate). The F6 dip is not fixed by any 2023-chosen setting |
| C6 candidates (`c6.py`): point C4 / C4f (freq60 corrector feature) x symmetric / asymmetric (per-side signed-score ACI) conformal x freq60 none / group dimension / sigma scale; rule fixed before running: 2023 coverage >= C5's 2023 coverage (.9069 / .9476), then lowest 2023 winkler90 | 2023 pick = C5 itself (148.36). Test, not used: asym 131.87 (p = .002 vs C5, misses up/down 4.9 / 4.8 % vs C5 6.0 / 3.8 %), asym + scale 131.66 (p = .001), sym + group 133.60 | dropped: in 2023 misses were symmetric (4.6 / 4.7 %) and asym scored worse (149.38); freq60 groups missed the 2023 coverage floor; freq60 as corrector feature: 2023 validation MAE 14.644 vs 14.674 but test MAE 15.138 vs 15.109, and identical conformal rows in 2023 (no correction before 2024) |

Robustness rows (not used for selection): `C2_masked_lag0`, `C3_masked_lag0` (gap-matched masking, `masking_C3.md`).

Number of model variants that reached the test folds: 5 baselines + 4 L2 rows + C1, C2, C3 (lag0/lag1 duplicates
excluded), plus C4X, C4F, C4, C5, C5grid, C4f and the 12 C6 candidates. These comparisons used the test folds, so the reported test scores of the chosen
models carry some selection bias; its size is not quantified here. The paired block-bootstrap p-values (e.g. C3 vs B1,
C4 vs C3, both p < 0.001) test each final model against its incumbent only.
