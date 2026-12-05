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

`dist/engine` is a statically linked x86-64-v2 executable (1,576,480 bytes), built by `make dist`:
`docker build --platform linux/amd64 --no-cache` with `Dockerfile` (rustc 1.100.1, pinned image
digest, `cargo build --release --locked --offline`, `-C target-cpu=x86-64-v2
-C target-feature=+crt-static`), then copied out of the image.

sha256: `1156e341773904846765908bbf0afc2a87b2f819b4ecd4072d7830a4ac41a619` (`dist/SHA256SUMS`).

`make verify-dist` rebuilds from the checked-out source and compares the hash. Two clean builds on
one machine matched. Run `make dist` again after any change to the engine sources.

On ARM hosts Option A runs under x86-64 emulation (not tested); Option B builds natively.

## Cold timings (`make docker-cold`)

2026-12-05, about 11:20 IST, with the bundled sample. Link speed probes: 0.6 to 1.0 MB/s.

| Option | Total per run | Median |
|---|---|---|
| A: `DOCKERFILE=Dockerfile.prebuilt` | 19.5 / 18.7 / 21.6 s | **19.5 s** |
| B: `Dockerfile` | 363.6 s (one run) | **over the 180 s limit at this speed** |

In the Option B run the 295 MB toolchain layer alone took 319.5 s. An earlier run of an older
engine at about 0.5 MB/s took 417.9 s. On an 8.1 MB/s link, an early skeleton engine (no model, no
sample data) had a median of 83.5 s, below; the current engine has not been timed on a fast link.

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
- **Offline:** crates are vendored and built with `--locked --offline`; only base images need network.
- **CPU target:** `x86-64-v2` for x86-64 targets, never `native`.
- **LTO:** fat LTO, one codegen unit. At the sizes measured above there is no reason to trade it for
  thin LTO; revisit when the model code lands.
- **Runtime user:** the image runs as root so that a plain `docker run -v ./out:/out` can write.
  `make run` passes the host user's uid.
- **Prebuilt option:** `Dockerfile.prebuilt` packages the committed `dist/engine`; see "Two ways to run".

## Runtime (`make bench`)

`make bench` (engine `1ac1e68`, sample data, 10 runs): 196 ± 10 ms wall, about 28 MiB memory.
One container run of the same engine on the full raw data wrote 3,695 rows: 1.59 s reported by the
engine, 2.0 s including container start.
