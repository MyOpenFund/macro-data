# Public API

What consumers (impact-lab, the MCP, notebooks) may import from `myopenfund-macro-data`. Anything
else is internal and may change in any release. `tests/test_public_api.py` checks every signature
below with `inspect.signature`: changing one is a breaking change (MAJOR before 1.0 = MINOR).

All read helpers take an open-data-store `Store` (`open_data_store.reader.Store`) and read only
through `Store.read_asof`: no helper returns a value known after `as_of`. Times are
timezone-aware; a naive datetime raises `ValueError`.

## `macro_data.read`

| Name | Signature | Returns |
|---|---|---|
| `series_asof` | `(store, series_id, as_of, *, allow_tier_c=False, catalog_as_of=None, divergence_tolerance=0.005)` | one row per period as known at `as_of`: `period, period_start, value, status, known_at, known_at_basis, pit_tier, source_code` |
| `first_release` | `(store, series_id, *, as_of=None, catalog_as_of=None)` | the first published value of every period, same columns |
| `vintage_matrix` | `(store, series_id, start, end, *, as_of=None, catalog_as_of=None)` | column `period`, then one column per vintage date in `[start, end]` |
| `releases` | `(store, start, end, *, source_code=None, as_of=None)` | `macro_releases` rows with a reference period starting in `[start, end]` |
| `catalog` | `(store, *, as_of=None, **filters)` | `macro_series` rows |
| `surprises` | `(store, *, series_id=None, release_id=None, method, as_of)` | reserved: arrives with the surprise models |
| `SegmentDivergence` | warning class | two providers of one series disagree on common periods |
| `TierCWarning` | warning class | the result holds tier-C (latest-only) values |
| `RuleVersionFallback` | warning class | the catalogue's rule version has no published rows yet; an older one was read |

Rules: tier-C rows are refused unless `allow_tier_c=True` (then labelled and warned; never for
confirmatory backtests); only the highest `rule_version` listed in the catalogue per provider
series is read, and the segments of the latest catalogue sync; the catalogue is read as currently
known (`catalog_as_of`); vintage dates are `known_at` in the provider's zone; providers are never
merged.

## `macro_data.contracts`

`contracts()` and the five contract constants `MACRO_SERIES`, `MACRO_OBSERVATIONS`,
`MACRO_RELEASES`, `MACRO_SURPRISES`, `MACRO_FETCH_LOG` (open-data-store `Contract`, version
1.0.0). Their fingerprints are pinned in `tests/fixtures/contract_fingerprints.json`.

## `macro_data.vocab`

`KNOWN_AT_BASES`, `ESTIMATED_BASES`, `PIT_TIERS`, `OBS_STATUSES`, `REDISTRIBUTION`, `FREQUENCIES`,
`SURPRISE_METHODS`, `FETCH_STATUSES`, `RELEASE_ROUNDS`, `SOURCE_CODES`. A consumer that needs the
spec's `estimated` kind maps `ESTIMATED_BASES` to it.

## `macro_data.sources`

`sources()` (entry point `open_data_store.sources`) and `source_info(code)`.

## Command line

`macro-data catalog sync | fetch | backfill | build | publish | verify | report`; dry run unless
`--write`; exit codes 0 ok, 3 degraded, 1 error, 2 usage.
