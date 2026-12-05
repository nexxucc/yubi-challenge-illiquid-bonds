SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
# Multi-line recipes rely on one shell per recipe.
.ONESHELL:

IMAGE    ?= illiquid-pricer
DATA     ?=
OUT      ?= out
RUNS     ?= 3
BENCH_IN ?= data/sample
# Optional: CRATE_REF=<git ref> overlays this branch's files on that ref when the crate is not in HEAD.
CRATE_REF ?=
# DOCKERFILE=Dockerfile.prebuilt times the committed-binary option.
DOCKERFILE ?= Dockerfile
BUILDER  := illiquid-cold
BUILDKIT_IMAGE := moby/buildkit:buildx-stable-1@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c
# Mount DATA over the baked-in sample when given.
# The committed binary is x86-64 only; source builds stay on the host platform.
COLD_PLATFORM = $(if $(filter Dockerfile.prebuilt,$(notdir $(DOCKERFILE))),--platform linux/amd64)
DATA_MOUNT = $(if $(DATA),-v "$(abspath $(DATA)):/data:ro")

.PHONY: bench-scale train e2e verify-dist run run-prebuilt docker-build check eval bench docker-cold dist

## One command: build the image and price the sample data (or DATA=dir) into OUT/.
run: docker-build
	mkdir -p "$(OUT)"
	docker run --rm --network=none --user "$$(id -u):$$(id -g)" $(DATA_MOUNT) -v "$(abspath $(OUT)):/out" $(IMAGE)

## Option A: package the committed binary on the 9 MB runtime base and run it (no compile).
run-prebuilt:
	docker build --platform linux/amd64 -f Dockerfile.prebuilt -t $(IMAGE):prebuilt .
	mkdir -p "$(OUT)"
	docker run --platform linux/amd64 --rm --network=none --user "$$(id -u):$$(id -g)" $(DATA_MOUNT) -v "$(abspath $(OUT)):/out" $(IMAGE):prebuilt

docker-build:
	docker build -t $(IMAGE) .

# Rust-vs-Python parity is part of cargo test (tests/parity.rs; it skips without data/raw).
check:
	cargo fmt --all -- --check
	cargo clippy --all-targets --locked -- -D warnings
	cargo test --locked
	# Research tests run only where their venv already exists (never installs anything).
	if [ -x research/data/.venv/bin/python ]; then (cd research/data && .venv/bin/python test_data.py); else echo "skip: research/data tests (no venv)"; fi
	if [ -x research/model/.venv/bin/python ] && [ -f research/eval/test_metrics.py ]; then research/model/.venv/bin/python research/eval/test_metrics.py; else echo "skip: research/eval tests (no venv)"; fi

eval:
	cargo run --release --locked -- eval --in "$(or $(DATA),$(BENCH_IN))"

bench:
	cargo build --release --locked
	mkdir -p target/bench-out
	hyperfine --warmup 1 --runs 10 './target/release/engine run --in "$(BENCH_IN)" --out target/bench-out'

## Cold build + run of the committed HEAD, RUNS times. Each run uses a throwaway builder,
## so base images and layers are fetched again and no other project's cache is touched.
## The exported source and build logs stay in the printed temp directory.
docker-cold:
	work=$$(mktemp -d -t illiquid-cold.XXXXXX); mkdir "$$work/src"; times=()
	trap 'docker buildx rm -f $(BUILDER) >/dev/null 2>&1 || true' EXIT
	for ref in $(CRATE_REF) HEAD; do git archive "$$ref" | tar -x -C "$$work/src"; done
	echo "$(DOCKERFILE), commit $$(git rev-parse --short HEAD) crate $$(git rev-parse --short $(or $(CRATE_REF),HEAD)), export and logs in $$work"
	for i in $$(seq $(RUNS)); do
	  docker buildx rm -f $(BUILDER) >/dev/null 2>&1 || true
	  docker buildx create --name $(BUILDER) --driver docker-container --driver-opt image=$(BUILDKIT_IMAGE) --bootstrap >/dev/null
	  t0=$$(date +%s.%N)
	  docker buildx build --builder $(BUILDER) $(COLD_PLATFORM) --network=none --progress=plain --load -f "$$work/src/$(DOCKERFILE)" -t $(IMAGE):cold "$$work/src" 2> "$$work/build-$$i.log"
	  t1=$$(date +%s.%N)
	  docker run $(COLD_PLATFORM) --rm --network=none $(IMAGE):cold
	  t2=$$(date +%s.%N)
	  read -r b r t <<< "$$(awk -v a=$$t0 -v b=$$t1 -v c=$$t2 'BEGIN{printf "%.1f %.1f %.1f", b-a, c-b, c-a}')"
	  echo "run $$i: build $${b}s  run $${r}s  total $${t}s"
	  times+=("$$t")
	done
	printf '%s\n' "$${times[@]}" | sort -g | awk '{a[NR]=$$1} END{print "median total: " a[int((NR+1)/2)] "s"}'

## Rebuild dist/engine from source in the pinned toolchain image and record its hash.
dist:
	docker build --platform linux/amd64 --no-cache -t $(IMAGE):dist .
	mkdir -p dist
	id=$$(docker create $(IMAGE):dist); docker cp "$$id:/engine" dist/engine; docker rm "$$id" >/dev/null
	sha256sum dist/engine > dist/SHA256SUMS; cat dist/SHA256SUMS

## Check dist/engine against its recorded hash, then rebuild from source and compare (dist/ is not touched).
verify-dist:
	sha256sum -c dist/SHA256SUMS
	docker build --platform linux/amd64 --no-cache -t $(IMAGE):verify .
	tmp=$$(mktemp -d); id=$$(docker create $(IMAGE):verify); docker cp "$$id:/engine" "$$tmp/engine"; docker rm "$$id" >/dev/null
	want=$$(cut -d' ' -f1 dist/SHA256SUMS); got=$$(sha256sum "$$tmp/engine" | cut -d' ' -f1)
	echo "committed $$want"; echo "rebuilt   $$got"; test "$$want" = "$$got"

## End-to-end check of the committed tree (see scripts/e2e.sh for RAW= and COLD=1).
e2e:
	./scripts/e2e.sh

## Rebuild the model artifacts from data/raw and compare them with the committed ones.
train:
	./scripts/train.sh

## Scale, throughput and thread benchmark on the full data set (RAW=dir, ENGINE=binary, STAGES="curve ...").
RAW    ?= data/raw
ENGINE ?= dist/engine
bench-scale:
	python3 scripts/bench_scale.py "$(RAW)" "$(ENGINE)" target/bench-scale $(STAGES)
