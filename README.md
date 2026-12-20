# macro-data

Official macroeconomic open data with full vintage history, for
[MyOpenFund](https://github.com/MyOpenFund). It collects series from official statistical
providers and central banks, keeps every raw answer in an immutable archive, builds one row per
vintage with the time each value became known (`known_at`), and writes look-ahead-free batches
into [open-data-store](https://github.com/MyOpenFund/open-data-store).

Status: under construction (chantier 1). Nothing is released yet.

## Principles

- **Vintages, not only series.** Every value carries its reference period, the time it was
  released and every later revision. Using a revised value in a backtest is look-ahead; the read
  helpers never return a value known after the date you ask for.
- **Point-in-time tiers.** Each row says how its vintage is known: `A` historical vintages from the
  provider, `B` vintages captured by this package, `C` latest value only (refused by default).
- **Official sources only**, through their official APIs and files, with their terms respected and
  an honest User-Agent. Keys come from environment variables and are never logged or archived.
- **Conservative times.** When the exact release time is unknown, `known_at` is later, never
  earlier.

## Install (development)

```
pip install -e ".[dev]"
pytest -q
```

## Use

Environment (never a value in the repo): `FRED_API_KEY` (free key,
https://fred.stlouisfed.org/docs/api/api_key.html), `MACRO_DATA_ARCHIVE` (raw archive, outside any
git checkout), `MACRO_DATA_LANDING` (open-data-store landing zone; default: the store's own, from
`OPEN_DATA_STORE_*`), `MACRO_DATA_REPORTS` (optional run reports), `MACRO_DATA_ADAPTERS`
(optional allow-list, comma-separated source codes).

Operator order, each a dry run unless `--write`:

```
macro-data fetch --source alfred --write          # or: backfill --source alfred --write
macro-data fetch --source alfred --kind meta --write
macro-data fetch --source fredmd --write
macro-data catalog sync --write
macro-data build --source alfred --write          # landing batches
macro-data build --source fredmd --write
macro-data publish --write                        # open-data-store publisher, macro tables
macro-data verify --source alfred                 # rebuild from the archive, compare with the store
```

Exit codes: 0 ok, 3 degraded, 1 error (a usage error refused before any work included, as
market-data), 2 argparse usage errors only. Reading: `docs/PUBLIC_API.md`.

## Parameters

Every choice the method does not fix is a parameter with a documented default.

| Parameter | Default | Where | Why |
|---|---|---|---|
| FRED requests per minute | 60 | `MACRO_DATA_FRED_RATE_PER_MIN` | FRED documents no limit: conservative |
| FRED-MD requests per minute | 20 | `adapters/fredmd.py` `RATE_PER_MIN` | static files |
| HTTP attempts / backoff | 5 / 2 s doubling, max 120 s, `Retry-After` honoured | `http.py` | 429 and 5xx only |
| ALFRED vs calendar tolerance | 1 business day | `build_observations(tolerance_bdays=)` | spec §6.4 |
| calendar match window | 10 days | `build_observations(match_window_days=)` | nearest release of the series |
| release-time rules | `calendar/rules.toml` | `load_rules(path)` | each row with its source and `effective_from` |
| end-of-day zone, unknown provider | `Etc/GMT+12` | `timing.DEFAULT_TZ`, `tz=` | the latest zone: never early |
| ALFRED end-of-day zone | `America/Chicago` | `timing.PROVIDER_TZ` | St. Louis dates |
| FRED-MD vintage time | end of the vintage month, 23:59:59 New York | `build.FREDMD_TZ` | files carry a month only |
| segment divergence | median relative difference 0.005 | `series_asof(divergence_tolerance=)` | units or scale mismatch |
| tier-C use in reads | refused | `allow_tier_c=True` | spec §6.2 |
| rule version | 1 | `macro_data.RULE_VERSION` | bumped when a rule changes a `known_at` |

## Known limits

- An exceptional release published at another time than its rule (a shutdown delay) gets the
  rule time unless the release calendar has the day.
- All vintage files of a FRED-MD panel must be archived before its first publish: an older month
  archived later reorders history (`verify` reports it).
- A provider that rewrites past ALFRED history is reported (`provider_history_changed`), never
  applied: published rows stay reproducible.
- Adding past days to the release calendar changes `known_at` values: bump `RULE_VERSION`.

## Sources and notices

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of
St. Louis.

Cleveland Fed inflation nowcasts (CC BY 4.0): Inflation Nowcasting. Federal Reserve Bank of
Cleveland. https://doi.org/10.26509/frbc-inflationnowcast

## Licence

Code: MIT. Data keep the licence of their source; see `docs/SOURCES.md`.
