# Performance

Budget: cold `docker build` + run < 180 s (brief); our target ≤ 120 s, median of 3.

## Environment

Intel i5-1155G7 (4 cores/8 threads), 16 GB RAM, Arch Linux, Docker 29.10.1, rustc 1.100.1. Other workloads were running on the
machine during these measurements.

## Measured so far (2026-12-05)

These used the locally cached `rust:1-slim-trixie` as builder (via `--build-arg RUST_IMAGE=...`),
**not** the pinned bookworm builder, with `--network=none`. They are compile costs, not cold-build
times.

| Crate | Case | Dependency step | Crate + fat LTO | Wall |
|---|---|---|---|---|
| Planned deps, vendored (rayon, memmap2, mimalloc, ryu, xxhash-rust), toy `main` | first build, base cached | 19.0 s | 8.5 s | 30.0 s |
| same | after a source edit | cached | 8.9 s | 11.1 s |
| Engine skeleton `729974e` (zero deps) | first build, base cached | 6.9 s | 7.2 s | 16.1 s |

## Base image download: the main risk

| Image | Compressed size |
|---|---|
| `rust:1.100.1-slim-bookworm` (builder) | 322.9 MB |
| `gcr.io/distroless/cc-debian12` (runtime) | 9.2 MB |

A cold build has to fetch both, so about 332 MB. With about 30 s of compile, finishing within 120 s
leaves roughly 90 s for the download, which needs about **4 MB/s**. This machine's link measured
about 0.18–0.27 MB/s around 02:50 on 2026-12-05 (8.1 MB/s around 06:15), and at the slow rate the
download alone takes over 20 minutes. No code change
can remove this cost.

## Two ways to run

Both produce the same engine binary and the same `out/predictions.csv`.

**Option A: prebuilt binary** (needs only the 9.2 MB runtime base)

```sh
make run-prebuilt
# or
docker build --platform linux/amd64 -f Dockerfile.prebuilt -t illiquid-pricer:prebuilt .
mkdir -p out
docker run --platform linux/amd64 --rm --user "$(id -u):$(id -g)" -v "$PWD/out:/out" illiquid-pricer:prebuilt
```

**Option B: build from source** (pulls the 323 MB Rust toolchain image, then compiles)

```sh
make run
# or
docker build -t illiquid-pricer .
mkdir -p out
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/out:/out" illiquid-pricer
```

To price other data, add `-v /path/to/data:/data:ro` to `docker run` (or `DATA=/path/to/data` to
`make`). With the bundled sample, expect the line `engine: 517 rows -> /out/predictions.csv in ...`.

### The prebuilt binary

`dist/engine` is a statically linked x86-64 executable for the baseline CPU (3,056,096 bytes), built by `make dist`:
`docker build --platform linux/amd64 --no-cache` with `Dockerfile` (rustc 1.100.1, pinned image
digest, `cargo build --release --locked --offline`, `-C target-feature=+crt-static`, no
`target-cpu`) from the committed engine sources, then copied out of the image. `make verify-dist`
rebuilds it and compares the hash.

sha256: `ca6bec31ab75e52d4f39f32562528c03b4aa5deceed8bb44eecadf4fb44a212e` (`dist/SHA256SUMS`).

`make verify-dist` checks `dist/engine` against that hash, then rebuilds from the checked-out source
and compares. Two clean builds on one machine matched. Run `make dist` again after any change to the engine sources.

On ARM hosts Option A runs under x86-64 emulation (not tested); Option B builds natively.

### Small container: 256 MB, 1 CPU

2026-12-06. The prebuilt image (Option A, `dist/engine` sha256 `ca6bec31...`) on `data/raw`, default
requests, run with `docker run --platform linux/amd64 --memory 256m --memory-swap 256m --cpus 1`.

| Runs | Engine time per run | Median | Output |
|---|---|---|---|
| 3 | 4.36 s, 4.34 s, 4.53 s | **4.36 s** | 3,695 rows, byte-identical to an unrestricted run |

## Cold timings (`make docker-cold`)

### Latest run, final engine

2026-12-06, about 00:00 IST, engine sources `64a612e` (binary `35538c11...`), bundled sample, empty
builder, good connection.

| Option | Runs | Total per run | Result |
|---|---|---|---|
| A: `Dockerfile.prebuilt` | 3 | per-run totals not kept | **19.9 s** (median) |
| B: `Dockerfile` | 1 | 85.1 s | **85.1 s** (toolchain layer download 26.1 s) |

Both are within the 180 s limit and the 120 s target on this connection.

### Slow connection

Earlier on 2026-12-05, a from-source build on a slow link took 527 s (**over the 180 s limit**: image
pull 461.5 s, compile about 29 s). Option B depends mostly on the toolchain download.

### Earlier runs on a varying link

2026-12-05, about 16:30 IST, engine `89de506`, with the bundled sample. The link speed varied during
the runs.

| Option | Total per run | Median |
|---|---|---|
| A: `DOCKERFILE=Dockerfile.prebuilt` | 47.0 / 69.5 / 30.7 s | **47.0 s** |
| B: `Dockerfile` | 407.1 s (one run) | **over the 180 s limit** |

Option B depends mostly on the toolchain download: with engine `ff1fe59` one run took 171.2 s, and
with `8d6dbfd` 388.7 s, of which the 295 MB toolchain layer alone took 333.1 s.

### Earlier skeleton engine

2026-12-05, about 06:15 IST, engine `fdf0bf4` (zero dependencies, no model yet, no sample data) with
Dockerfile commit `2608cc0`. Link speed probe just before: 8.1 MB/s.

| Run | Build (including base pull) | Container run | Total |
|---|---|---|---|
| 1 | 106.5 s | 0.4 s | 107.0 s |
| 2 | 83.2 s | 0.3 s | 83.5 s |
| 3 | 79.7 s | 0.4 s | 80.1 s |
| **Median** | | | **83.5 s** |

Within the 120 s target and the 180 s limit **at this link speed**. Re-measure once the model and
sample data landed (see above). An earlier first-time `make run` on a link of about 0.2 MB/s took roughly 20
minutes (estimated, not timed).

Where the time went in run 3 (from its build log): Rust base pull and extract 48.8 s (the runtime
base, 12.7 s, downloads in parallel), the two cargo steps 6.1 s + 17.7 s.

`make docker-cold` exports the committed tree with `git archive` (what a fresh clone contains),
builds it with `--network=none` for `RUN` steps in a throwaway `docker-container` builder, runs the
image, and removes that builder. Base images are fetched again on every run, and no other project's
images or cache are touched. `--load` adds a small export step that a plain `docker build` does not
have.

## Design choices

- **Pinned by digest:** both base images, and the BuildKit image used for timing.
- **No BuildKit-only syntax:** no `RUN --mount` cache mounts and no `# syntax=` frontend. Cache
  mounts do not help a fresh machine, and they fail on the legacy builder. Faster rebuilds come from
  the dependency layer.
- **Offline:** the engine has no third-party crates and is built with `--locked --offline`; only base
  images need network.
- **CPU target:** the compiler's baseline for the architecture (no `target-cpu`), so the binary runs
  on any x86-64 machine.
- **LTO:** fat LTO, one codegen unit. The final compile step is small next to the toolchain
  download, so there is no reason to trade it for thin LTO.
- **Runtime user:** the image runs as root so that a plain `docker run -v ./out:/out` can write.
  `make run` passes the host user's uid.
- **Prebuilt option:** `Dockerfile.prebuilt` packages the committed `dist/engine`; see "Two ways to run".

## Runtime (`make bench`)

One run of `dist/engine` (engine `89de506`) on the full raw data wrote 3,695 rows in 4.2 s (reported
by the engine, no container).

## Rebuilding the model artifacts (`make train`)

Needs [uv](https://docs.astral.sh/uv/) (package versions pinned by `research/*/uv.lock`; the first run
may download them), cargo and the full data set in `data/raw`.

```sh
make train
```

It copies the committed `research/` tree under `target/`, builds the data panel from `data/raw`, runs
the C1, C3, C4 and C5 models, writes the golden files, and then checks that:

- `src/artifacts/c4_model.json` and `tests/golden/c5_tail.csv` match the committed files (numeric
  tolerance 1e-6, set with `TOL=`);
- the engine reproduces every row of the regenerated full golden file (parity test).

Measured 2026-12-05 (8 threads, packages already cached): both files byte-identical, parity passed,
**462 s** total (data panel 13 s, models and golden files 409 s, parity 39 s).

The two filter parameter sets (`research/model/out/L2own_params.json`, `L2slope_params.json`) are
frozen inputs and are **not** refitted. Rerunning `make -C research/model fit` on 2026-12-05 gave
different values, which changed the blend weights and the corrector.

## Scale and throughput (`make bench-scale`)

2026-12-05, about 21:35 IST, `dist/engine` from engine sources `c3efb44`, real data in `data/raw`,
8 threads, 16 GB. In the tables below, `write` includes building the output rows; later engines report
that as a separate `render` stage and `write` is the file output only. Other workloads were running (load average about 4), so expect some variation.
Times are process wall time; curve and thread rows are medians of 3, peak memory is the largest
resident set of those runs. Stage times come from the engine (`ENGINE_TIMINGS=1`), in seconds.
`STAGES="curve threads"` runs a subset; a full run took several minutes.

### Real data, scaled down

Default requests. "Issuers" keeps a fixed hash sample of issuers with all days; "days" keeps the most
recent share of trade files (bond reports and curves stay whole).

| Cut | Share | Trade rows | Output rows | Wall s | Peak MiB | parse | panel | filter | calibration | write |
|---|---|---|---|---|---|---|---|---|---|---|
| issuers | 10 % | 25,986 | 329 | 0.26 | 34 | 0.064 | 0.020 | 0.099 | 0.062 | 0.001 |
| issuers | 25 % | 64,570 | 820 | 0.40 | 46 | 0.077 | 0.041 | 0.158 | 0.108 | 0.003 |
| issuers | 50 % | 156,152 | 1,469 | 0.84 | 77 | 0.120 | 0.093 | 0.332 | 0.275 | 0.005 |
| issuers | 100 % | 353,094 | 3,695 | 1.87 | 153 | 0.253 | 0.211 | 0.751 | 0.603 | 0.014 |
| days | 10 % | 76,802 | 3,695 | 0.50 | 77 | 0.214 | 0.050 | 0.144 | 0.060 | 0.013 |
| days | 25 % | 162,214 | 3,695 | 0.80 | 97 | 0.221 | 0.102 | 0.284 | 0.159 | 0.014 |
| days | 50 % | 247,539 | 3,695 | 1.28 | 110 | 0.237 | 0.153 | 0.514 | 0.332 | 0.013 |
| days | 100 % | 353,094 | 3,695 | 1.85 | 152 | 0.257 | 0.209 | 0.742 | 0.598 | 0.014 |

Log-log fit against trade rows, and **extrapolation (not measured)** to 10 times the rows:

| Cut | Time exponent | Time at 10x | Memory exponent | Memory at 10x |
|---|---|---|---|---|
| issuers | 0.77 | about 11 s | 0.58 | about 577 MiB |
| days | 0.85 | about 13 s | 0.41 | about 393 MiB |

The replicated run below measured more than these extrapolations (24.8 s, 1,358 MiB), so do not rely
on them: the exponents are depressed by fixed costs in the small runs.

### Throughput on the real history

One request for every debenture ISIN (`INE…07/08`, 5,890 of them) on every trading day (1,192).

| Measure | Value |
|---|---|
| Requests | 7,020,880, of which 3,353,495 priced (the rest matured or out of scope) |
| Wall time (one run, including input parsing) | 79.1 s |
| Rate | 88,714 requests/s; 42,374 priced valuations/s |
| Peak memory | 3,164 MiB |
| Stages (s) | parse 0.27, panel 0.21, filter 9.0, calibration 41.5, write 19.3 |

Latency: single requests are not separable, so these are **per-day batches** of 5,890 requests, one
process per day including the full history load, over 100 days spread across the history:
p50 0.93 s, p95 1.75 s, p99 1.89 s.

### Replicated x10 (synthetic stress test)

The real data copied ten times under relabelled issuers. It tests memory and filter state, not market
behaviour. 36,950 output rows in 24.8 s, peak 1,358 MiB; stages (s): parse 2.46, panel 2.69,
filter 7.10, calibration 11.93, write 0.15. That is about 13 times the single-copy time.

### Threads

Full data, default requests, cores limited with `taskset`.

| Cores | Wall s | Peak MiB | parse | panel | filter | calibration | write |
|---|---|---|---|---|---|---|---|
| 1 | 4.26 | 108 | 0.776 | 0.214 | 2.594 | 0.621 | 0.014 |
| 2 | 2.76 | 129 | 0.426 | 0.212 | 1.482 | 0.612 | 0.014 |
| 4 | 2.05 | 139 | 0.274 | 0.212 | 0.911 | 0.621 | 0.014 |
| 8 | 1.86 | 157 | 0.264 | 0.213 | 0.740 | 0.604 | 0.013 |

Parsing and filtering use the extra cores; panel and calibration do not, and they limit the speed-up.
