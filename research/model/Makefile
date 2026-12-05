# Research pipeline. Needs the research/data panel at $PANEL_DIR (default research/data/out; build it with `cd research/data && uv run python build.py` or scripts/train.sh).
PY = uv run --offline python
LAG ?= 0
# make <target> LOG=--log appends result rows via $$RESULT_CMD (see common.log_result)
LOG ?=

test:
	$(PY) ../eval/test_metrics.py
	$(PY) test_calib.py

baselines:
	$(PY) baselines.py --lag $(LAG) $(LOG)

# C1 = frozen model (docs/contracts/model_spec.md); params are the burn-in fits in out/*_params.json
c1: baselines
	$(PY) l2_eval.py --lag $(LAG) --name L2slope --params "$$(tr -d '\n ' < out/L2slope_params.json)"
	L2_POOL=isin $(PY) l2_eval.py --lag $(LAG) --name L2own --params "$$(tr -d '\n ' < out/L2own_params.json)"
	$(PY) combo.py out/pred_L2own_lag$(LAG).parquet out/pred_L2slope_lag$(LAG).parquet --lag $(LAG) --name C1 --aci 0.002 $(LOG)

# C3 = current frozen model (model_spec v1.2): C1 point model + liquidity x risk Mondrian ACI + regime multiplier
c3: c1
	$(PY) combo.py out/pred_L2own_lag$(LAG).parquet out/pred_L2slope_lag$(LAG).parquet --lag $(LAG) --name C3 \
	  --aci 0.01 --window 500 --mondrian bucket_risk --alpha-shift 0.01 --regime 10 --incumbent C1 $(LOG)

# C4 = C3 + LightGBM residual corrector frozen on burn-in (no correction on or before 2023-12-31)
c4: c3
	$(PY) gbdt.py --base C3 --name C4 --mode frozen --burn-corr none --lag $(LAG) $(LOG)
	$(PY) coverage.py --model C4 --lag $(LAG) $(LOG)

# C5 = C4 point forecast + conformal groups with tiers 3 and 4 separate (chosen on 2023; recal.py also logs
# the tried-and-dropped tuned variant C5grid)
c5: c4
	$(PY) recal.py --base C4 --name C5 --lag $(LAG) $(LOG)
	$(PY) coverage.py --model C5 --lag $(LAG) $(LOG)

# golden files + artifact constants for the engine (written to $$GOLDEN)
golden: c5
	$(PY) golden.py

# robustness check (gap-matched masking, logged as C3_masked_lag0 / C5_masked_lag0; writes research/eval/masking_C3.md, masking_C5.md)
masking: c5
	$(PY) mask.py --model C3 --lag $(LAG) $(LOG)
	$(PY) mask.py --model C5 --lag $(LAG) $(LOG)

# Refit the filter parameters on burn-in (2022-23) only, with the procedure that produced the frozen
# out/L2{fit,slope,own}_params.json: a pooled fit from default parameters, then the slope and per-ISIN fits
# warm-started from it, all at curve lag 1 (Nelder-Mead, 60 evaluations each). Results go to *_refit_params.json
# and never overwrite the frozen files, which were fitted on the earlier panel build (before the tax-free and
# odd-first-coupon fixes); the budget-capped search also lands on different local optima from other starts.
# Every model above (c1 .. c5, golden) reads the frozen files.
fit:
	$(PY) l2_eval.py --lag 1 --fit --name L2fit_refit
	$(PY) l2_eval.py --lag 1 --fit --slope --name L2slope_refit --params "$$(tr -d '\n ' < out/L2fit_refit_params.json)"
	L2_POOL=isin $(PY) l2_eval.py --lag 1 --fit --name L2own_refit --params "$$(tr -d '\n ' < out/L2fit_refit_params.json)"

# calibration report for the shipped model: docs/CALIBRATION.md + docs/figures/*.png
MODEL ?= C5
calibration: c5 masking
	$(PY) ../eval/calibration.py --model $(MODEL) --lag $(LAG)

.PHONY: test baselines c1 c3 c4 c5 golden masking fit calibration
