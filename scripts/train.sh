#!/usr/bin/env bash
# Rebuild the model artifacts from the raw data with the research pipelines and compare them with the
# committed ones. Works on a copy of the committed research/ tree, so nothing in the repository changes.
# Needs uv (versions pinned by research/*/uv.lock), cargo and the full data set in data/raw.
# TOL=<x>  allowed numeric difference (default 1e-6)
# The two filter parameter sets (research/model/out/L2*_params.json, fitted on 2022-23) are frozen inputs
# and are not refitted here: rerunning `make -C research/model fit` does not give the committed values.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
TOL=${TOL:-1e-6}
test -d data/raw/nse_cbm_trades || { echo "train: data/raw (full data set) is required" >&2; exit 1; }
mkdir -p target
work=$(mktemp -d "$root/target/train.XXXXXX") # on disk: the Python environments are large
git archive HEAD research | tar -x -C "$work"
mkdir -p "$work/data" "$work/golden"
ln -s "$(realpath data/raw)" "$work/data/raw"
# golden.py fills these two sections of c3_params.json, so it only needs them to exist.
echo '{"fallback": {}, "conformal": {}}' >"$work/golden/c3_params.json"
export PANEL_DIR="$work/research/data/out" GOLDEN="$work/golden"
unset TIER L2_POOL RESULT_CMD
start=$SECONDS
step() { # label log command...
  local label=$1 log=$work/$2.log t0=$SECONDS; shift 2
  "$@" >"$log" 2>&1 || { tail -n 20 "$log" >&2; echo "train: $label failed, log $log" >&2; exit 1; }
  echo "train: $label $((SECONDS - t0))s"
}
model() { make -C "$work/research/model" PY="uv run --frozen python" "$@"; }
step "data panel" data bash -c 'cd "$1/research/data" && uv run --frozen python build.py' _ "$work"
step "models and golden files" models model golden
python3 scripts/compare_artifacts.py "$TOL" \
  src/artifacts/c4_model.json "$work/golden/c4_model.json" \
  tests/golden/c5_tail.csv "$work/golden/c5_tail.csv"
# The remaining constants are compiled into the engine: it must reproduce every regenerated score row.
step "engine parity on all rows" parity env C5_GOLDEN="$work/golden/c5_full.csv" \
  cargo test --release --locked --test parity -- --nocapture
echo "train: all artifacts match; $((SECONDS - start))s total; work files in $work"
