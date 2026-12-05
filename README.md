# Illiquid bond valuation with calibrated uncertainty

Prices Indian corporate bonds that have not traded today, and gives a 90% and a 95% interval for every price.
Problem 2 of the Yubi Engineering Campus Challenge: "Illiquid Asset Valuation & Uncertainty Calibration".

## How to run

Two equivalent ways to run the same engine on `data/sample/` (or your own data with the same layout). Both write `out/predictions.csv`.

Why two: building from source pulls a 323 MB Rust toolchain image and compiles (388.7 s cold measured at 0.26–0.48 MB/s; an earlier, smaller version of the engine built in about 80 s on a faster link). The prebuilt binary is a static baseline x86-64 build that runs as-is in a 9 MB distroless image (20.3 s cold, median of 3) and is byte-for-byte reproducible from this source.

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

`out/predictions.csv` with 517 rows for the sample (one per live in-scope bond on the last sample date), and a stderr summary of skipped input rows. The engine itself runs in about 0.2 s; see `docs/PERFORMANCE.md` for measured build and run times.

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
            ──► L2: two Kalman filters per day (own bond level; issuer level + tenor slope), blended by liquidity bucket
            ──► L4: Mondrian conformal per (liquidity × risk group) with adaptive (ACI) level and a volatility-regime multiplier
            ──► spread interval ──► price interval (monotone map) ──► predictions.csv
```

Information set: a value for day t uses trades dated before t and the CCIL curve of day t (end-of-day valuation). Never the smoother.

## Scope

Only traded corporate debentures (ISIN `INE…`, chars 8–9 `07`/`08`) with a fixed coupon and maturity in NSE's bond report are priced: 3,331 ISINs, 114.5k ISIN-days. Every other requested ISIN still gets a row with status `OUT_OF_SCOPE`. 5,842 traded ISINs are absent from NSE's report (probably BSE-listed); we have no terms for them.

No credit ratings exist in any public source we could reach, so the "credit tier" is market-implied (issuer spread rank). It is **not a rating**.

## Repository

| Path | What |
|---|---|
| `src/`, `tests/` | Rust engine (zero runtime dependencies) and invariant tests |
| `research/data/` | Python data recon, cleaning, folds (polars) |
| `research/model/`, `research/eval/` | Python reference model, baselines, walk-forward evaluation |
| `docs/contracts/` | output schema, data schema, model spec (golden parity files live with the tests) |
| `docs/` | method, calibration, performance, development audit log (`docs/AI_AUDIT_LOG.md`, required by the brief) |

## Checks

`make check`: fmt, clippy `-D warnings`, unit + invariant tests, Rust↔Python parity, Python data tests.
`make eval`: walk-forward metrics. `make docker-cold`: timed cold build + run, 3 times.
