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
| `series_asof` | `(store, series_id, as_of, *, allow_tier_c=False, divergence_tolerance=0.005)` | one row per period as known at `as_of`: `period, period_start, value, status, known_at, known_at_basis, pit_tier, source_code, initial_backfill, observed_at, known_at_provider, date_correction_id` |
| `first_release` | `(store, series_id, *, as_of=None)` | the first published value of every period, same columns; the entry's first-release source wins; `initial_backfill` rows excluded (history in a series' first vintage, added by a later vintage, or in its first FRED-MD/QD file), and so are the revisions of a period first seen in a tier-C capture or in a version its provider dated before its own segment starts |
| `vintage_matrix` | `(store, series_id, start, end, *, as_of=None)` | column `period`, then one column per vintage date in `[start, end]` (provider zone) |
| `releases` | `(store, start, end, *, source_code=None, release_id=None, as_of=None)` | `macro_releases` rows whose **scheduled day** (`valid_date`) is in `[start, end]`, of the highest rule version published, plus `event_status` (`released`, `scheduled`, or `unconfirmed`: its time has passed and no later capture saw it released) and `time_basis` (`calendar`, or `rule` when the calendar gives a day only). A release moved to another day keeps a row on its first day; the series of a release: `catalog(store, release_id=...)` |
| `calendar_coverage` | `(store, *, as_of=None)` | one row per calendar: `source_code, release_ids, first_day, last_day, captured_at`; a release not listed is unknown, not absent |
| `collect_findings` | `()` context manager | inside, the reads of this thread append a `ReadFinding(code, detail)` per warning below to the yielded list instead of warning, and `first_release_unknown` counts the older periods left out (safe with threads, unlike `warnings.catch_warnings`) |
| `catalog` | `(store, *, as_of=None, **filters)` | `macro_series` rows |
| `holds` | `(store, series_id, view="asof", *, method=None)` | whether the store can answer for `asof`, `first_release` (its first-release source included) or `surprises`: then an empty read is an answer |
| `surprises` | `(store, *, series_id=None, release_id=None, method, as_of, latest_method_version=False)` | `macro_surprises` rows known at `as_of`, of the highest rule version published; `latest_method_version=True` keeps the newest version of the method; `expectation_flag` marks an expectation to treat with caution (`unstable_fit`): filter on it to drop such rows |
| `date_corrections` | `(series_id=None)` | the documented corrections of provider dates that came too early: vintage day, `periods` (null = all of the vintage), corrected `known_at`, `certainty` (`proven` or `precaution`), reason, evidence ([list](DATA_ISSUES.md)) |
| `known_at_kind_effective` | `(basis) -> "published" \| "estimated" \| "collected"` | the spec's three-way kind for a `known_at_basis` (spec §17 S7) |
| `SegmentDivergence` | warning class | two providers of one series disagree on common periods |
| `TierCWarning` | warning class | the result holds tier-C (latest-only) values |
| `TierCWithheldWarning` | warning class | the result lacks periods held only as tier C; the message gives their number, never a value (`series_asof` also counts periods captured after `as_of`) |
| `DateCorrectedWarning` | warning class | the result holds values whose provider date was too early and was corrected; the rows carry `date_correction_id` and `known_at_provider` |
| `FirstReleaseWithheldWarning` | warning class | `first_release` lacks periods that a provider showed before its own segment starts (a live capture before the euro-area switch): their later values are revisions, never a first print (a version dated after a segment ends stays out, as before); the message gives their number |
| `FirstReleaseSourceMissingWarning` | warning class | the store has nothing from the source of the series' first releases (the Eurostat flash): those returned are the first ones of its revision source |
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

## `macro_data.standalone`

One series end to end, with or without a store (the CLI `init --local` and `pull` wrap it).

| Name | Signature | Returns |
|---|---|---|
| `init_local` | `(home, *, approve=True)` | a `LocalProfile`: `home/archive`, `home/store`, `home/catalog.ducklake`, `home/user_catalog.toml`, `home/macro-data.env`; contracts approved; nothing existing rewritten |
| `approve_all` | `(cfg)` | approves the five macro contracts and `sources`: counts `approved`, `already_approved` |
| `LocalProfile` | frozen dataclass `home, archive, store_config, user_catalog`; `from_env()`, `env_lines()` | where a store lives |
| `resolve` | `(code, *, catalog=None, fetch_meta=True, transport=None)` | a catalogue entry: a `series_id`, the FRED key of an entry, else any FRED code (ad-hoc `xx_fred_*`) |
| `pull` | `(code, *, as_of=None, view="asof", vintages=None, allow_tier_c=False, profile=None, write=False, transport=None)` | `PullResult` |
| `PullResult` | frozen dataclass `table, series_id, entry, steps, status` | `table` is the read helper's table unchanged |
| `UnknownSeries` | `KeyError` | not a catalogue series and not a FRED series |

Rules:
- `view` is `asof` (`series_asof`), `first_release` or `vintages` (`vintage_matrix`, needs
  `vintages=(start, end)`). A naive `as_of` raises `ValueError`.
- `write=False` is the **no-store profile**: a throwaway local store, removed at the end; the
  store environment is ignored (`MACRO_DATA_USER_CATALOG` is read, never written). Reads go
  through `macro_data.read` over a real open-data-store store, as with a store.
- `write=True`: `profile` or `LocalProfile.from_env()`; an ad-hoc code needs a user catalogue.
- Served sources: `PULL_SOURCES` (`alfred`, `ecb_rtd` vintage; `ecb`, `eurostat`, `bundesbank`
  capture: tier C on a first pull, finding `capture_source_tier_c`). Other segments are skipped
  with `segment_skipped` / `first_release_source_skipped`; an entry with none served raises
  `ValueError`.
- **Release times without a store:** times come from the release rules and each vintage keeps
  ALFRED's vintage day (finding `no_release_calendar`). A store dates a release by its
  BLS/BEA/Eurostat calendar only when the daily job captured that calendar before the release
  (`build.calendar_times`), so a calendar fetched at pull time would change nothing. Releases
  before a store's daily job started date the same in both modes; later ones can be dated later
  by the store (an unusual hour, or a calendar day after ALFRED's vintage day), never earlier. A
  consumer with both modes treats the store as the reference.
- Errors: a failed fetch, build or publish is not raised (`status` is `error`, `table` has the
  read helper's columns and no row). Raised before any store work: `ValueError` (arguments,
  unsupported entry, busy store), `UnknownSeries`, `UserCatalogError`; while resolving a code
  that is not in the catalogue (its FRED metadata is fetched): `HttpError` (`detail` keeps
  FRED's message, key scrubbed), `MissingKeyError` (no `FRED_API_KEY`), `ParseError`.
- `transport` (an `httpx` transport) serves every request: tests, or a caller with its own HTTP
  stack. The FRED key always comes from `FRED_API_KEY`.

## `macro_data.search`

| Name | Signature | Returns |
|---|---|---|
| `search_series` | `(query=None, *, store=None)` | the series a few words describe ("euro area inflation"), every one without a query: `SeriesHit`s, published figures before forecasts. The packaged catalogue and the user file; with a store, the catalogue it holds. No match is an empty list |
| `stored_series` | `(store, code)` | the `SeriesHit` a `series_id` or a FRED key names in the store's catalogue, or `None` |
| `SeriesHit` | frozen dataclass | `series_id, title, area, concept, unit, frequency, seasonal_adjustment, pit_tier, release_id, headline_transform, surprise_methods, source_codes, live` (`live`: one of its sources can be read without a store) |

## `macro_data.live`

Live reads that refuse what they cannot say truthfully. `standalone.pull` shows what a source gives
and lists what it left out; these raise `LiveUnsupported` (a `ValueError`) with the reason.

| Name | Signature | Returns |
|---|---|---|
| `live_series` | `(code, *, view="asof", as_of=None, allow_tier_c=False, transport=None)` | `PullResult`; `view` `asof` or `first_release` |
| `live_surprises` | `(code, *, as_of=None, transport=None)` | `PullResult` whose table has the columns of `read.surprises`: the `naive` method, computed as the store's |
| `live_calendar` | `(start, end, *, release_id=None, transport=None)` | `LiveCalendar(table, coverage, missing)`: the columns of `releases` and `calendar_coverage`, and the calendars not read (`no_contact`, `unreachable`, `unreadable`, `no_known_event`: its titles changed) |

Refused: a series no live source serves (on that date); a past `as_of` on a source that serves only
today's values (`CAPTURE_SOURCES`); first releases and surprises when the series has a
first-release source (the euro-area flashes) or a capture source. A future `as_of` reads as now.
Release times come from the rules, as for `pull`.

## `macro_data.contracts`

`contracts()` and the five contract constants `MACRO_SERIES`, `MACRO_OBSERVATIONS`,
`MACRO_RELEASES`, `MACRO_SURPRISES`, `MACRO_FETCH_LOG` (open-data-store `Contract`, version
1.0.0). Their fingerprints are pinned in `tests/fixtures/contract_fingerprints.json`.

## `macro_data.vocab`

`KNOWN_AT_BASES`, `ESTIMATED_BASES`, `PIT_TIERS`, `OBS_STATUSES`, `REDISTRIBUTION`, `FREQUENCIES`,
`SURPRISE_METHODS`, `SURPRISE_METHOD_NOTES` (what "expected" is, in words), `FETCH_STATUSES`, `RELEASE_ROUNDS`, `SOURCE_CODES`. A consumer that needs the
spec's `estimated` kind maps `ESTIMATED_BASES` to it.

## `macro_data.sources`

`sources()` (entry point `open_data_store.sources`) and `source_info(code)`.

## Command line

`macro-data catalog sync | fetch | backfill | build | publish | verify | report | surprises |
acceptance | daily | init --local | pull`; dry run unless
`--write`; exit codes 0 ok, 3 degraded, 1 error (usage errors refused before any work included), 2 argparse usage errors.
