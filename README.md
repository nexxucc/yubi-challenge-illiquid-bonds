# Illiquid bond valuation with calibrated uncertainty

Prices Indian corporate bonds that have not traded today, and gives a 90% and a 95% interval for every price.
Problem 2 of the Yubi Engineering Campus Challenge: "Illiquid Asset Valuation & Uncertainty Calibration".

## How to run

One command builds the engine from source and prices the sample data in `data/sample/` (or your own data with the same layout). It writes `out/predictions.csv`.

### Build from source and run

```sh
make run                               # or DATA=/path/to/data make run
# equivalent:
docker build -t illiquid-pricer .
mkdir -p out
docker run --rm --network=none --user "$(id -u):$(id -g)" \
  -v "$PWD/out:/out" illiquid-pricer
# own data: add  -v /path/to/data:/data:ro
```

From an empty Docker cache this took 85.1 s on a good connection (`docs/PERFORMANCE.md`). Most of the time is the download of the 323 MB pinned Rust toolchain image: on a slow link one cold build took 527 s, of which the image pull took 461.5 s and compiling about 29 s. On a slow connection, use the prebuilt binary below.

Without Docker: `cargo run --release --locked -- run --in data/sample --out out [--requests requests.csv]`.

### Alternative: prebuilt binary

The same engine, committed as a static baseline x86-64 binary (`dist/engine`) and run as-is in a 9 MB distroless image, so nothing is compiled and the toolchain image is not downloaded (19.9 s from an empty Docker cache, median of 3).

```sh
make run-prebuilt                      # or DATA=/path/to/data make run-prebuilt
# equivalent:
docker build --platform linux/amd64 -f Dockerfile.prebuilt -t illiquid-pricer:prebuilt .
mkdir -p out
docker run --platform linux/amd64 --rm --network=none --user "$(id -u):$(id -g)" \
  -v "$PWD/out:/out" illiquid-pricer:prebuilt
# own data: add  -v /path/to/data:/data:ro
```

Verify the binary matches the source: `sha256sum -c dist/SHA256SUMS`. It was produced by `make dist` (the from-source image above, with the toolchain pinned in `rust-toolchain.toml` and the Dockerfile digest, `--locked --offline`, then copied out of the image); rebuilding with `make dist` gives the same sha256, and `make verify-dist` checks it.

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

## Architecture

An offline research pipeline (Python) cleans the data, selects the model and fits it on the 2022–23 burn-in. Its fitted parameters are frozen into the repository and compiled into the engine (Rust, zero dependencies), which values bonds at run time. A parity test ties the two halves together: the engine matches the Python reference on 104,469 rows, and `make train` regenerates the frozen artifacts byte for byte.

```mermaid
flowchart LR
    raw[("data/raw<br/>NSE trades, NSE bond reports,<br/>CCIL zero curves")]

    subgraph research["Research pipeline: Python, offline"]
        build["research/data<br/>clean ISIN-day panel"]
        models["research/model<br/>spread filters, residual corrector,<br/>calibration"]
        evalr["research/eval<br/>walk-forward metrics,<br/>model selection"]
        build --> models --> evalr
    end

    subgraph frozen["Frozen artifacts"]
        art["src/artifacts<br/>fitted parameters,<br/>tree ensemble"]
        golden["tests/golden<br/>reference outputs"]
    end

    subgraph engine["Engine: Rust, src/"]
        direction TB
        io["io.rs, csv.rs, json.rs<br/>loaders: skip and count bad input"]
        panel["panel.rs, schedule.rs<br/>scope, price ↔ yield, spread"]
        model["model.rs<br/>kalman.rs, tiers.rs, gbdt.rs, conformal.rs"]
        predict["predict.rs<br/>statuses, intervals, CSV"]
        io --> panel --> model --> predict
    end

    raw --> build
    models --> art
    models --> golden
    art -- "compiled in" --> model
    golden -. "parity test" .- model
    raw --> io
    predict --> out[("out/predictions.csv")]
```

Both ways in "How to run" run this same engine: `make run` compiles it in the pinned Rust image, `make run-prebuilt` ships it as `dist/engine` (reproducible, checked by `make verify-dist`). Each runs with `--network=none` and the data mounted read-only.

## Data flow

```mermaid
flowchart TB
    req[/"--requests CSV (optional)<br/>valuation_date, isin"/]
    trades[("NSE daily trades")]
    reports[("NSE month-end bond reports")]
    curves[("CCIL zero curves")]

    req -- "latest valuation date<br/>= bond-report cutoff" --> load
    trades --> load
    reports --> load
    curves --> load

    load["Load: parse raw bytes,<br/>skip and count bad rows and files,<br/>ignore reports dated after the cutoff"]
    load --> panel["Panel: in-scope debentures,<br/>clean price → yield (ACT/365, annual effective),<br/>spread = yield − CCIL zero rate at residual maturity"]
    panel --> filt["1. Kalman filters: own-bond level,<br/>issuer level with tenor slope;<br/>blended by liquidity bucket"]
    filt --> corr["2. Residual corrector:<br/>gradient-boosted trees, frozen after the burn-in"]
    corr --> cal["3. Calibration: conformal intervals per<br/>liquidity × credit-tier group, adaptive level (ACI),<br/>volatility-regime multiplier"]
    cal --> sp["Spread point and 90% / 95% intervals"]
    sp --> price["Price and yield intervals<br/>(monotone map through the cash-flow schedule)"]
    price --> csv[("predictions.csv<br/>one row per request, with status")]

    req -. "requests out of scope, matured,<br/>or with no curve on or before the date" .-> csv
```

Information set: a value for day t uses trades dated before t and the CCIL curve of day t, or the latest earlier one (end-of-day valuation); never a smoother. Each model stage forecasts a session before it absorbs that session, so no output depends on its own day's trades or later data, and the result is byte-identical for any thread count. Statuses: `OK`, `COLD_START` (no own trade yet; priced from issuer and tier pooling), `NEAR_MATURITY` (≤ 0.25 years), `UNBOUNDED` (static fallback quantile), `MATURED`, `OUT_OF_SCOPE`.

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
| `research/stress/` | stress tests on the full data: reduced data, hostile requests, input variants, determinism, look-ahead |
| `docs/contracts/` | output schema, data schema, model spec (reference outputs for the Rust↔Python parity test live in `tests/golden/`) |
| `docs/` | method, calibration, performance, development audit log (`docs/AI_AUDIT_LOG.md`, required by the brief) |

## Retraining

`make train` (needs uv, cargo and the full raw data in `data/raw`; 462 s measured, `docs/PERFORMANCE.md`) rebuilds the residual corrector and the reference outputs from the research pipeline. It reproduces the shipped `src/artifacts/c4_model.json` and `tests/golden/c5_tail.csv` byte for byte. The Kalman filter parameters (`research/model/out/L2*_params.json`) are frozen: they were fitted on an earlier build of the cleaned panel (before the tax-free and odd-coupon fixes) at curve lag 1. `make -C research/model fit` repeats that procedure on the current panel and writes `*_refit_params.json` next to them without overwriting them. The optimiser is capped at 60 Nelder–Mead evaluations on a flat objective, so the refit lands near the frozen values but does not match them exactly.

## Checks and stress tests

The full public data set is in `data/raw` (see `data/raw/README.md`). Every command runs from the repository root; the fuzz and stress scripts need only the Python standard library.

| Command | What it checks | Time |
|---|---|---|
| `./scripts/e2e.sh` (or `make e2e`) | One pass/fail table: `make check` (fmt, clippy `-D warnings`, unit and invariant tests, Rust↔Python parity, and the Python data and metric tests when their environments exist; see below), the `dist/engine` checksum, `make verify-dist` (rebuilds the binary from source and compares hashes), release build, full-data run, walk-forward evaluation against the published score, the fuzz suite and every `sh` block of this README | about 3 min |
| `COLD=1 ./scripts/e2e.sh` | The above, plus both Docker options timed from an empty builder; fails if the median exceeds 180 s | depends on the network |
| `python3 research/fuzz/run.py --bin dist/engine` | 92 corrupted inputs (trades 36, bond reports 19, curves 24, requests 11, plus control cases): BOM, CRLF, truncated, binary and empty files, missing folders and columns, NaN, ±inf, 1e400, negative and absurd values, impossible dates. Each case must exit 0, or 2 with an `error:` line and no output, never panic, satisfy invariants I1–I10 of `docs/contracts/output_schema.md` and return one row per request | about 1 min |
| `python3 research/stress/run.py` | 32 checks on the full data: walk-forward coverage on reduced data (2025 only, last 60 trading days, 50% and 75% of trades removed, half the issuers removed; 90% coverage must stay within 0.87–0.94 and 95% within 0.93–0.975), hostile request files, input variants, byte-identical output for any `ENGINE_THREADS`, and no look-ahead (the output for a date equals the output on data cut at that date) | about 1 min |
| `make eval DATA=data/raw` | Walk-forward metrics on the full history | seconds |
| `make docker-cold` | Timed cold build and run, 3 times | depends on the network |

`dist/engine` is a Linux x86-64 binary. On other systems build with `cargo build --release` and pass `--bin target/release/engine`.

The Python data and metric tests in `make check` are reported as skipped until their environments exist. To include them (needs uv and network access the first time):

```
(cd research/data && uv run --frozen python build.py)   # environment + cleaned panel the data tests read, about 15 s
(cd research/model && uv sync --frozen)
```

### Behaviour on unusual input

| Input | Behaviour |
|---|---|
| A data folder missing, or no readable trades, curves or bond reports | Exit 2 with one `error:` line; nothing is written (an existing `predictions.csv` is left as it was) |
| Malformed rows or files (bad dates, NaN, ±inf, negative or absurd values, truncated or binary files, missing columns) | Skipped and counted on stderr; the run continues |
| CRLF line endings, UTF-8 BOM, rows in any order, stray non-data files, trade files with or without year folders | Byte-identical output |
| A second copy of a day's trade file under another name | Read as more trades for that day (files are not deduplicated) |
| Request ISIN in lower case or padded with spaces; date as `DD-Mon-YYYY` | Normalised |
| Duplicate requests | One row each |
| Unknown, malformed or non-corporate ISIN; invalid date; date before the issue date | `OUT_OF_SCOPE` row; invalid dates and dates before the issue date are also counted on stderr |
| Valuation date after the last date in the data | Valued from the last curve and the trades up to that date |
| Bond reports dated after the latest valuation date of the run | Ignored (point-in-time bond terms; a single-date run, such as the default run, uses no report dated after its date) |
| Empty requests file / header-only requests file | Exit 2 / header-only output |
| `ENGINE_THREADS` set to any value (invalid values fall back to the default) | Byte-identical output |
| 256 MB memory and 1 CPU (`docker run --memory 256m --cpus 1`) | Full history in 4.4 s, output identical to an unrestricted run |
