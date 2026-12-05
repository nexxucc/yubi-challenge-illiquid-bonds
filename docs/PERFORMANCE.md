# Performance

Budget: cold `docker build` + run < 180 s (brief); our target ≤ 120 s, median of 3.

## Environment

8 threads, 16 GB RAM, Arch Linux, Docker 29.10.1, rustc 1.100.1. Other workloads were running on the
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

`dist/engine` is a statically linked x86-64 executable for the baseline CPU (3,008,416 bytes), built by `make dist`:
`docker build --platform linux/amd64 --no-cache` with `Dockerfile` (rustc 1.100.1, pinned image
digest, `cargo build --release --locked --offline`, `-C target-feature=+crt-static`, no
`target-cpu`), engine sources at `aaf0645`, then copied out of the image.

sha256: `ac9663f86e78767c13512ac3649f1fae19b790f9d2cfffa23edf4b9eee334e29` (`dist/SHA256SUMS`).

`make verify-dist` checks `dist/engine` against that hash, then rebuilds from the checked-out source
and compares. Two clean builds on one machine matched. Run `make dist` again after any change to the engine sources.

On ARM hosts Option A runs under x86-64 emulation (not tested); Option B builds natively.

## Cold timings (`make docker-cold`)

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
