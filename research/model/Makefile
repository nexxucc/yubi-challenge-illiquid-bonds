# Research pipeline. Needs the research/data panel at $A1_OUT (default ~/wt/data/research/data/out).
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

# robustness check (gap-matched masking, logged as C3_masked_lag0; writes research/eval/masking_C3.md)
masking: c3
	$(PY) mask.py --model C3 --lag $(LAG) $(LOG)

# refit the two filters on burn-in (2022-23) only
fit:
	$(PY) l2_eval.py --lag $(LAG) --fit --slope --name L2slope
	L2_POOL=isin $(PY) l2_eval.py --lag $(LAG) --fit --name L2own

# calibration report for the shipped model: docs/CALIBRATION.md + docs/figures/*.png
MODEL ?= C5
calibration: c5 masking
	$(PY) ../eval/calibration.py --model $(MODEL) --lag $(LAG)

.PHONY: test baselines c1 c3 c4 c5 golden masking fit calibration
