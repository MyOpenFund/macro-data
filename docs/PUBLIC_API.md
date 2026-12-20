# Public API

What consumers (quant-lab, the MCP, notebooks) may import from `myopenfund-macro-data`. Anything
else is internal and may change in any release. `tests/test_public_api.py` checks every signature
below with `inspect.signature`: changing one is a breaking change (MAJOR before 1.0 = MINOR).

All read helpers take an open-data-store `Store` (`open_data_store.reader.Store`) and read only
through `Store.read_asof`: no helper returns a value known after `as_of`. Times are
timezone-aware; a naive datetime raises `ValueError`.

## `macro_data.read`

| Name | Signature | Returns |
|---|---|---|
| `series_asof` | `(store, series_id, as_of, *, allow_tier_c=False, divergence_tolerance=0.005)` | one row per period as known at `as_of`: `period, period_start, value, status, known_at, known_at_basis, pit_tier, source_code, initial_backfill, observed_at` |
| `first_release` | `(store, series_id, *, as_of=None)` | the first published value of every period, same columns; the entry's first-release source wins; `initial_backfill` rows excluded |
| `vintage_matrix` | `(store, series_id, start, end, *, as_of=None)` | column `period`, then one column per vintage date in `[start, end]` (provider zone) |
| `releases` | `(store, start, end, *, source_code=None, as_of=None)` | `macro_releases` rows with a reference period starting in `[start, end]` |
| `catalog` | `(store, *, as_of=None, **filters)` | `macro_series` rows |
| `surprises` | `(store, *, series_id=None, release_id=None, method, as_of)` | `macro_surprises` rows known at `as_of`, of the highest rule version published |
| `known_at_kind_effective` | `(basis) -> "published" \| "estimated" \| "collected"` | the spec's three-way kind for a `known_at_basis` (spec §17 S7) |
| `SegmentDivergence` | warning class | two providers of one series disagree on common periods |
| `TierCWarning` | warning class | the result holds tier-C (latest-only) values |
| `RuleVersionNotPublished` | warning class | the catalogue's rule version has no published rows yet: nothing read for that provider series |

Rules: tier-C rows are refused unless `allow_tier_c=True` (then labelled and warned; never for
confirmatory backtests); vintage dates are `known_at` in the provider's zone; providers are never
merged.

**Metadata read latest (spec §17 B3).** The catalogue and the current `rule_version` per provider
series are system knowledge: every read, also of the past, uses the latest catalogue sync and the
highest rule version it lists. Observations, releases and surprises stay strictly as of `as_of`.
Every result carries `metadata_basis = latest` in its schema metadata.

**Superseded rule versions (spec §17 S1).** Rows of an older `rule_version` stay in the store for
audit. Only `macro_data.read` (and the quant-lab source built on it) filters them; a generic
open-data-store read, the MCP or a SQL query sees every rule version and must filter on the
catalogue's `rule_version` itself.

## Mapping to quant-lab (spec §17 S9; formerly impact-lab)

| macro-data | quant-lab |
|---|---|
| `series_asof` / `first_release` rows | `MarketSource` → `SeriesFrame`: `valid_date` = `period_start`, `known_at`, `observed_at` |
| `observed_at` | filled by macro-data for market values only (curves); null for statistics, where quant-lab takes the release instant (`known_at`) |
| `macro_releases`, `macro_surprises` rows | `EventSource`: `event_time` = `released_at`; `round` in the attributes |
| `pit_tier`, `known_at_basis` (through `known_at_kind_effective`), `initial_backfill` | frame metadata |
| `metadata_basis = latest` (schema metadata) | quant-lab's `ex_post_metadata` disclosure: the catalogue and rule version are read latest |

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

`macro-data catalog sync | fetch | backfill | build | publish | verify | report | surprises |
acceptance | daily`; dry run unless
`--write`; exit codes 0 ok, 3 degraded, 1 error (usage errors refused before any work included), 2 argparse usage errors.
