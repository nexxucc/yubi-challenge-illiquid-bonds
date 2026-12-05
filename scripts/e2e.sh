#!/usr/bin/env bash
# End-to-end check of the committed tree; prints a pass/fail table.
# RAW=<dir>  full data set (default data/raw; those steps are skipped when absent)
# COLD=1     also time both Docker options from an empty builder (several minutes)
# EXPECT_WINKLER=<x>  expected 90% Winkler score of `eval` on the full data
set -uo pipefail
cd "$(dirname "$0")/.."
RAW=${RAW:-data/raw}
EXPECT_WINKLER=${EXPECT_WINKLER:-133.20}
logs=$(mktemp -d -t illiquid-e2e.XXXXXX)
rows=()
failed=0
step() { # name command...
  local name=$1 t0=$SECONDS res=PASS; shift
  "$@" >"$logs/$name.log" 2>&1 || { res=FAIL; failed=1; }
  rows+=("$(printf '%-12s %-4s %4ss' "$name" "$res" $((SECONDS - t0)))")
}
skip() { rows+=("$(printf '%-12s SKIP  %s' "$1" "$2")"); }
full_run() {
  mkdir -p "$logs/full" && ./target/release/engine run --in "$RAW" --out "$logs/full"
}
eval_score() {
  local out score
  out=$(./target/release/engine eval --in "$RAW") || return 1
  echo "$out"
  score=$(echo "$out" | awk -F, '/^n,/{getline; print $6}')
  awk -v a="$score" -v b="$EXPECT_WINKLER" 'BEGIN{d=a-b; if (d<0) d=-d; exit !(a!="" && d<=0.05)}'
}
cold() { # docker-cold arguments; fails when the median total exceeds the 180 s limit
  local out
  out=$(make docker-cold "$@") || return 1
  echo "$out"
  echo "$out" | awk '/^median total:/{ok = ($3 + 0 <= 180)} END{exit !ok}'
}
readme_commands() { # run every ```sh block of README.md as written
  awk '/^```sh/{on=1; next} /^```/{on=0} on' README.md >"$logs/readme.sh"
  test -s "$logs/readme.sh" && bash -euxo pipefail "$logs/readme.sh"
}

step check make check
step sha256 sha256sum -c dist/SHA256SUMS
step verify-dist make verify-dist
step build cargo build --release --locked
if [ -d "$RAW" ]; then
  step full-run full_run
  step eval eval_score
else
  skip full-run "no $RAW"; skip eval "no $RAW"
fi
if [ -f research/fuzz/run.py ]; then
  step fuzz python3 research/fuzz/run.py --bin target/release/engine
else
  skip fuzz "no research/fuzz"
fi
step readme readme_commands
if [ "${COLD:-}" = 1 ]; then
  step cold-A cold DOCKERFILE=Dockerfile.prebuilt RUNS=3
  step cold-B cold RUNS=1
  grep -h -E '^run |^median' "$logs"/cold-?.log
else
  skip cold "set COLD=1"
fi
printf '%s\n' "${rows[@]}"
echo "logs: $logs"
exit "$failed"
