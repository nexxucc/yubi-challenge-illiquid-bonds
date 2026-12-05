# Full data set

Public market data, 2022-01-03 to 2026-12-04, kept exactly as downloaded.

| Directory | Contents | Files | Source |
|---|---|---|---|
| `nse_cbm_trades/<year>/` | NSE corporate bond market daily trade aggregates per ISIN | 1,192 CSV (one per trading day) | `nsearchives.nseindia.com/archives/debt/cbm/` |
| `nse_bond_report/` | NSE corporate bond reports (static terms), month end plus 2026-12-04 | 56 CSV (not every month is available) | `nsearchives.nseindia.com/content/debt/` |
| `ccil_zero_rates/<year>/` | CCIL zero-coupon government yield curve | 1,186 JSON (one per day published) | `https://www.ccilindia.com/en/zero-rates` |

## How it was collected

The files were downloaded from the public pages above on 2026-12-04. `MANIFEST.json` lists, for each of
the 2,434 data files, its source, URL, download time (UTC), size and sha256. The data belongs to its
publishers.

## Checking the files

```sh
cd data/raw && sha256sum --quiet -c SHA256SUMS
```

`SHA256SUMS` covers every data file and `MANIFEST.json`.
