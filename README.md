# Illiquid bond valuation with calibrated uncertainty

Prices Indian corporate bonds that have not traded today, and gives a 90% and a 95% interval for every price.
Problem 2 of the Yubi Engineering Campus Challenge: "Illiquid Asset Valuation & Uncertainty Calibration".

## How to run

Two equivalent ways to run the same engine on `data/sample/` (or your own data with the same layout). Both write `out/predictions.csv`.

Why two: building from source pulls a 323 MB Rust toolchain image and compiles (85.1 s cold on a good connection; 527 s on a slow link, where pulling the 323 MB image took 461.5 s and compiling about 29 s, so Option B is bound by download speed). The prebuilt binary is a static baseline x86-64 build that runs as-is in a 9 MB distroless image (19.9 s cold on a good connection, median of 3) and is byte-for-byte reproducible from this source.

### Option A: prebuilt binary

```sh
make run-prebuilt                      # or DATA=/path/to/data make run-prebuilt
# equivalent:
docker build -f Dockerfile.prebuilt -t illiquid-pricer:prebuilt .
mkdir -p out
docker run --rm --network=none --user "$(id -u):$(id -g)" \
  -v "$PWD/out:/out" illiquid-pricer:prebuilt
# own data: add  -v /path/to/data:/data:ro
```

Verify the binary matches the source: `sha256sum -c dist/SHA256SUMS`. It was produced by `make dist` (the Option B image with the toolchain pinned in `rust-toolchain.toml` and the Dockerfile digest, `--locked --offline`, then copied out of the image); rebuilding with `make dist` gives the same sha256.

### Option B: build from source

```sh
make run                               # or DATA=/path/to/data make run
# equivalent:
docker build -t illiquid-pricer .
mkdir -p out
docker run --rm --network=none --user "$(id -u):$(id -g)" \
  -v "$PWD/out:/out" illiquid-pricer
# own data: add  -v /path/to/data:/data:ro
```

Without Docker: `cargo run --release --locked -- run --in data/sample --out out [--requests requests.csv]`.

### Expected output

`out/predictions.csv` with 517 rows for the sample (one per live in-scope bond on the last sample date), and a stderr summary of skipped input rows. Measured build and run times, including the full-data run (1.87 s) and throughput, are in `docs/PERFORMANCE.md`.

## Input layout

```
<data>/nse_cbm_trades/<YYYY>/cbm_trd<YYYYMMDD>.csv      NSE daily ISIN aggregates
<data>/nse_bond_report/Corporate_bond_report_<date>.csv  NSE month-end static terms
<data>/ccil_zero_rates/<YYYY>/zero_rates_<date>.json    CCIL G-sec zero curve
```

Optional `--requests` CSV: `valuation_date,isin`. Without it the engine values every live in-scope bond on the last date in the data.

## Output

`out/predictions.csv`, one row per request: point price, yield and spread, model σ, 90%/95% intervals for spread and price, status (`OK`, `COLD_START`, `NEAR_MATURITY`, `MATURED`, `OUT_OF_SCOPE`, `UNBOUNDED`), days since the bond last traded, liquidity bucket and market-implied credit tier. Full contract: `docs/contracts/output_schema.md`.

## Execution flow

```
raw CSV/JSON ──► io (skip-and-count bad rows) ──► panel: scope filter, clean price ↔ yield (ACT/365, annual-effective), spread over CCIL zero
            ──► spread model: two Kalman filters per day (own bond level; issuer level + tenor slope), blended by liquidity bucket
            ──► residual corrector: gradient-boosted trees fitted on the 2022–23 burn-in, then frozen
            ──► calibration: conformal intervals per group (liquidity bucket × credit tier; the two riskiest tiers separate), adaptive conformal inference (ACI) and a volatility-regime multiplier
            ──► spread interval ──► price interval (monotone map) ──► predictions.csv
```

Information set: a value for day t uses trades dated before t and the CCIL curve of day t (end-of-day valuation). Never the smoother.

## Scope

Only traded corporate debentures (ISIN `INE…`, chars 8–9 `07`/`08`) with a fixed coupon and maturity in NSE's bond report are priced: 3,331 ISINs, 114.5k ISIN-days. Every other requested ISIN still gets a row with status `OUT_OF_SCOPE`. 5,842 traded ISINs are absent from NSE's reports, so their terms are unavailable (presumably BSE-listed; not verified).

No public source of credit ratings was available, so the "credit tier" is market-implied (issuer spread rank computed from data before the valuation date). It is **not a rating**.

## Repository

| Path | What |
|---|---|
| `src/`, `tests/` | Rust engine (zero runtime dependencies) and invariant tests |
| `research/data/` | Python data recon, cleaning, folds (polars) |
| `research/model/`, `research/eval/` | Python reference model, baselines, walk-forward evaluation, model-selection log (`research/eval/SELECTION.md`) |
| `research/baselines/` | NSE-style valuation waterfall baseline |
| `research/fuzz/` | adversarial-input fuzz suite for the engine |
| `docs/contracts/` | output schema, data schema, model spec (reference outputs for the Rust↔Python parity test live in `tests/golden/`) |
| `docs/` | method, calibration, performance, development audit log (`docs/AI_AUDIT_LOG.md`, required by the brief) |

## Retraining

`make train` (needs uv, cargo and the full raw data in `data/raw`; 462 s measured, `docs/PERFORMANCE.md`) rebuilds the residual corrector and the reference outputs from the research pipeline. It reproduces the shipped `src/artifacts/c4_model.json` and `tests/golden/c5_tail.csv` byte for byte. The Kalman filter parameters (`research/model/out/L2*_params.json`) are frozen: they were fitted on an earlier build of the cleaned panel (before the tax-free and odd-coupon fixes) at curve lag 1. `make -C research/model fit` repeats that procedure on the current panel and writes `*_refit_params.json` next to them without overwriting them. The optimiser is capped at 60 Nelder–Mead evaluations on a flat objective, so the refit lands near the frozen values but does not match them exactly.

## Checks

The full public data set is in `data/raw` (see `data/raw/README.md`); it enables the parity test in `make check`, `make eval DATA=data/raw` on the full history and `make train`.

`make check`: fmt, clippy `-D warnings`, unit + invariant tests, Rust↔Python parity, Python data tests.
`make eval`: walk-forward metrics. `make docker-cold`: timed cold build + run, 3 times.
