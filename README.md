# macro-data

Official macroeconomic open data with full vintage history, for
[MyOpenFund](https://github.com/MyOpenFund). It collects series from official statistical
providers and central banks, keeps every raw answer in an immutable archive, builds one row per
vintage with the time each value became known (`known_at`), and writes look-ahead-free batches
into [open-data-store](https://github.com/MyOpenFund/open-data-store).

Status: alpha. The first release is 0.1.0; a 0.x minor version may break ([changelog](https://github.com/MyOpenFund/macro-data/blob/main/CHANGELOG.md)).

**Before using a series, read [the known data issues](https://github.com/MyOpenFund/macro-data/blob/main/docs/DATA_ISSUES.md)**: dates corrected
because the provider dated a value before its publication, and the limits of some histories.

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

## Quick start

You need Python 3.11+ and, for US series, a free FRED key
(https://fred.stlouisfed.org/docs/api/api_key.html). No other MyOpenFund brick is needed.

```
pip install myopenfund-macro-data
export FRED_API_KEY=...                # never written to any file by macro-data
```

**One series, no store.** `pull` takes a catalogue `series_id`, or **any FRED code**:

```
macro-data pull UNRATE --as-of 2020-03-01        # US unemployment as known on 1 March 2020
macro-data pull UMCSENT                          # any FRED series, as known now
macro-data pull CPIAUCSL --first-release         # first published value of every month
macro-data pull GDPC1 --vintages 2020-01-01 2020-12-31 --out gdp.parquet
```

Rows go to stdout as CSV (or `--out file.csv|file.parquet`); the run report goes to stderr. Every
row carries `known_at` (when the value became known, UTC) and its tier. A date-only `--as-of`
means the end of that day, UTC. Without `--write` everything runs in a temporary store that is
removed at the end (DuckDB caches its `ducklake` extension under `~/.duckdb` once per machine).

**Keep the data in a local store.**

```
macro-data init --local ~/macro      # a local store, every macro contract approved
source ~/macro/macro-data.env        # sets the store, archive and user-catalogue paths
macro-data pull UNRATE --write
```

Then read it from Python, or run any operator command below on that store:

```python
from datetime import UTC, datetime
from open_data_store.config import StoreConfig
from open_data_store.reader import Store
from macro_data import read

with Store.open(StoreConfig.from_env()) as store:
    t = read.series_asof(store, "us_unemployment_rate", datetime(2020, 3, 1, tzinfo=UTC))
```

What to know:

- **Any FRED code** that is not in the catalogue becomes an ad-hoc series `xx_fred_<code>`
  (area unknown), written to `~/macro/user_catalog.toml` on `--write`. Its release time is
  unknown, so each vintage is known at the end of its day in Chicago, the next UTC day: never
  early, so `--as-of D` does not yet see a vintage dated D. A catalogue series (`UNRATE` is
  `us_unemployment_rate`) keeps its exact release rule (08:30 New York for BLS data). Editing an
  entry after a `--write` pull re-dates published rows: not supported, start a fresh home.
- **Served sources:** ALFRED and the ECB Real-Time Database keep every vintage (tier A: a single
  pull is point-in-time). ECB, Eurostat and Bundesbank series serve today's values only: a first
  pull is tier C, refused unless `--allow-tier-c` (then today's values, labelled, not
  point-in-time); repeat `pull --write` into a local store and values seen in later captures are
  tier B. Curves from Treasury, calendars, nowcasts and Philadelphia Fed files need the operator
  commands.
- **Release times without a store:** times come from `calendar/rules.toml` and the day from
  ALFRED's vintage date (finding `no_release_calendar`). A store dates a release by its calendar
  only when the daily job captured that calendar **before** the release (a later capture never
  re-dates rows), so fetching a calendar at pull time would change nothing. For every release
  before a store's daily job started, both give the same `known_at`; after that, the store can
  date a release later (an unusual hour, or a calendar day after ALFRED's vintage date). When a
  store exists, it is the reference.
- A local store admits one process at a time (DuckDB file catalogue).
- If a later release adds one of your ad-hoc codes to the catalogue, every command stops with
  `user_entry_shadowed` and the fix: remove the entry and start a fresh home.

Python: `macro_data.standalone.pull(code, as_of=..., write=False)` does the same
(`docs/PUBLIC_API.md`).

## Install (development)

```
pip install -e ".[dev]"
pytest -q
```

## Operator use (a shared store)

Environment (never a value in the repo): `FRED_API_KEY` (free key,
https://fred.stlouisfed.org/docs/api/api_key.html), `MACRO_DATA_ARCHIVE` (raw archive, outside any
git checkout), `MACRO_DATA_LANDING` (open-data-store landing zone; default: the store's own, from
`OPEN_DATA_STORE_*`), `MACRO_DATA_REPORTS` (optional run reports), `MACRO_DATA_ADAPTERS`
(optional allow-list, comma-separated source codes), `MACRO_DATA_CONTACT_EMAIL` (optional: BLS
serves its release calendar only to clients that identify themselves by a contact e-mail; it is
sent to BLS only, as the User-Agent; without it BLS dates come from FRED with the 08:30 rule).

Sources (`--source`): `alfred`, `fredmd`, `treasury`, `ecb`, `eurostat`, `bundesbank`, `ecb_rtd`,
`philly_rtdsm`, `philly_spf`, and the calendars `bls_calendar`, `bea_calendar`,
`eurostat_calendar` (their `build` writes `macro_releases`). `fetch --source treasury --keys 2025`
fetches one year; without keys, the current year.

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
macro-data surprises --write                      # after the backfills: macro surprises
macro-data acceptance                             # spec §11 checks on the configured store
macro-data daily --write                          # the daily job (the NAS image runs it on a cron)
```

The daily job and its NAS recipe: `deploy/nas/README.md`.

Exit codes: 0 ok, 3 degraded, 1 error (a usage error refused before any work included, as
market-data), 2 argparse usage errors only. Reading: `docs/PUBLIC_API.md`.

## Parameters

Every choice the method does not fix is a parameter with a documented default.

| Parameter | Default | Where | Why |
|---|---|---|---|
| FRED requests per minute | 60 | `MACRO_DATA_FRED_RATE_PER_MIN` | FRED documents no limit: conservative |
| FRED-MD requests per minute | 20 | `adapters/fredmd.py` `RATE_PER_MIN` | static files |
| HTTP attempts / backoff | 5 / 2 s doubling, max 120 s, `Retry-After` honoured | `http.py` | 429 and 5xx only |
| ALFRED vintages per request | FRED's maximum 2,000; windows of 1,900 | `adapters/fred.py` `MAX_VINTAGES_PER_REQUEST`, `VINTAGES_PER_WINDOW` | FRED's count can exceed its own vintage-date list |
| ECB RTD deletions | a `Delete` is dated by `VALID_TO`; one reloaded later the same day is no withdrawal | `adapters/sdmx.py` `EcbRtdAdapter` | live answers, 2026-12-21 |
| ALFRED vs calendar tolerance | 1 business day | `build_observations(tolerance_bdays=)` | spec §6.4 |
| calendar match window | 10 days | `build_observations(match_window_days=)` | nearest release of the series |
| release-time rules | `calendar/rules.toml` | `load_rules(path)` | each row with its source and `effective_from` |
| end-of-day zone, unknown provider | `Etc/GMT+12` | `timing.DEFAULT_TZ`, `tz=` | the latest zone: never early |
| ALFRED end-of-day zone | `America/Chicago` | `timing.PROVIDER_TZ` | St. Louis dates |
| FRED-MD vintage time | end of the vintage month, 23:59:59 New York | `build.FREDMD_TZ` | files carry a month only |
| FRED-MD revised file | its fetch time, but never before 1 s after the end of its month (the time of the regular file it corrects) | `build.REVISED_FILE_DELAY` | rule 7 of 2026-12-23: fetched inside its month, it would sort before the file it corrects |
| segment divergence | median relative difference 0.005 | `series_asof(divergence_tolerance=)` | units or scale mismatch |
| tier-C use in reads | refused, `TierCWithheldWarning` counts the periods left out | `allow_tier_c=True` | spec §6.2 |
| first release before a segment | a period that a provider showed before its own segment starts (a live capture before the switch) has no first release from it: its later values are revisions; `FirstReleaseWithheldWarning` counts them | `read.first_release` | rule 6 of 2026-12-23: no first release rather than a false one |
| rule version | 1 | `macro_data.RULE_VERSION` | bumped when a rule changes a `known_at` |
| curve publication | Treasury d 18:00 NY; H.15 d+1 16:30 NY; ECB d+1 TARGET 12:00 Berlin; Bundesbank d+1 13:00 Berlin | `calendar/rules.toml` | spec §17 B1, fact check 2026-12-20 |
| first year of the Treasury real curve | 2003 | `adapters/treasury.py` `FIRST_YEAR` | earlier years are a 404: not requested |
| curve `observed_at` | 15:30 New York (Treasury) | `adapters/treasury.py` `OBSERVED_TIME` | Treasury methodology |
| one-off closures | executive-order and mourning days | `calendar/closures.toml` | a closed day only moves a point later |
| ECB RTD vintage time | end of the Economic Bulletin day, Berlin | `build.RTD_TZ` | vintages carry dates only |
| RTDSM vintage day | last day of the vintage quarter's middle month, end of day New York | `adapters/philly.py` | later than the documented mid-month date |
| SPF known_at | official News Release Date, end of day New York; rounds before 1990 Q2 left out | `adapters/philly.py` | spec §17 B2 |
| surprise `naive` (version 2) | AR(p), p ≤ 4 by BIC, 10-year window, vintage just before the release; no row when the largest root is ≥ 1; an unpublished period drops only the rows it touches | `surprises.NAIVE_V2` (`NAIVE_V1`: the first parameterisation) | spec §9, D3d |
| `naive` scale | 1.4826 × MAD of the surprises of the last 5 years, at least the last 24 | `NAIVE_V2` `scale`, `scale_years` | one month like April 2020 does not flatten the next ten years |
| AR minimum observations | 3 target observations per parameter | `surprises.MIN_OBS_PER_PARAM` | no saturated fit on a short history |
| `surprise_std` history | 24 past surprises | `compute_surprises(min_history=)` | spec §16 |
| nowcast and survey sources | Cleveland Fed (CPI/PCE m/m), GDPNow (GDP), Philadelphia Fed SPF (GDP, quarterly) | `surprises.NOWCAST_FOR`, `SURVEY_FOR` | spec §9 |
| daily run | 06:45 Europe/Paris; surprises of the releases since 7 days before the last good run: recorded, `ok`, no step degraded or in error (never less than the last 7 days) | `MACRO_DATA_DAILY_CRON`, `daily.SURPRISE_DAYS` | spec §8, §16; rule 3 of 2026-12-24: a first value that lands late after a stop, failed or degraded days still gets its surprise |
| surprise catch-up limit | 92 days; a run with no good run in that window (the first run too) starts there and reports `surprise_catch_up_capped` (never degrading) | `daily.SURPRISE_CATCH_UP_DAYS`, `run_daily(max_surprise_catch_up_days=)` | a chosen limit, not in the spec: one quarter covers a quarterly release; a published surprise is never restated, so a wider window adds only missing rows |
| dump before publishing | `MACRO_DATA_BACKUP_DIR` | `publish --write` | the store's convention |
| curve capture lag | 7 days | `build_observations(max_capture_lag_days=)` | a point first seen later than this after publication was not observed then: tier C |
| calendar dating | schedules captured before the event only | `build.calendar_times` | a later capture never re-dates built rows |
| RTD → Eurostat boundary | RTD vintages to 2027-12-31, Eurostat captures from 2028-01-01 | `catalog/ea_core.toml` | captured history is tier C, refused by reads: an earlier switch would empty the series. First published values come from the releases themselves (`eurostat_releases`) |
| daily release check | first-print rounds only (single, advance, preliminary flash, HICP flash), since the last `--write` run that read the releases, at most 7 days back | `daily.FIRST_PRINT_ROUNDS`, `run_daily(max_catch_up_days=)` | a revision round brings no first print; a skipped day is caught up. A series with a `release_check_exemption` in the packaged catalogue (date and reason) is listed under `exempted_releases`, not missing |
| daily fetch of ALFRED | a series is fetched when FRED lists a vintage date the archive lacks, during the 2 days after a vintage, and every 30 days | `pipeline.SETTLE_DAYS`, `FULL_FETCH_DAYS` | a date can be listed before its values; FRED can rewrite the past without a new date |
| repeated answers | recorded without a second copy of the payload | `archive.RawArchive.put` | the record proves what a source served that day |
| daily degrading findings | only those absent from the `--write` runs of the last 7 days whose outcome reached ntfy (or needed not); a finding that describes a state (`known_before_release`, `date_correction_unmatched`, `series_not_in_store`, `catalog_not_published`) every day while it lasts | `daily.verdict`, `daily._history`, `daily.STATE_CODES` | the build re-reads the whole archive every day; rule 2 of 2026-12-24: an early row stays in the store until a `RULE_VERSION` bump |
| Eurostat release time | 11:00 Luxembourg from 2005; end of day before; the next day for an entry the feed dates after 11:00 | `calendar/rules.toml`, `adapters/eurostat_releases.py` `_feed_day` | the feed's own hours are wrong before November 2014 |
| GDP rounds | first values more than 55 days after the quarter are `single` | `surprises._round` | no flash existed before 2003 |
| weights-only corrigendum | a weights statement within 300 characters of the correction notice | `adapters/eurostat_releases.py` `NOTICE_WINDOW` | Marc's rule 2026-12-20: explicit text and no `rr` on a rate |
| acceptance thresholds | euro-area first values from 2001-10 (GDP from 2001-Q2), ≤ 2 missing periods; curves ≥ 200 days in the last full year | `acceptance.py` | spec §11 |
| ad-hoc FRED series | id `xx_fred_<code>`, area `xx`, concept `fred`, tier A, no release rule | `catalog/user.py` | area unknown; never collides with a curated id |
| ad-hoc release time | end of the vintage day, America/Chicago | `timing` fallback | never early |
| `pull` sources | vintage `alfred`, `ecb_rtd`; capture `ecb`, `eurostat`, `bundesbank` | `standalone.PULL_SOURCES` | keyed fetches; capture sources tier C on a first pull |
| `pull` release hours without a store | rules only, no calendar fetched | `standalone` | documented gap (Marc, 2026-12-21) |
| `--as-of` date only | end of that day, UTC | `cli.parse_as_of` | a date means everything known that day |
| contract approver | `macro-data init` | `standalone.APPROVED_BY` | trace in the store's contract table |
| user catalogue | `MACRO_DATA_USER_CATALOG` (set by the env file of `init --local`) | `catalog/user.py` | the NAS never sets it |

## Known limits

- `pull` without a store times releases by rule only: a store whose daily job captured the
  release calendar before a release can date it later (the hour, or the day after ALFRED's
  vintage date); releases before the daily job started date the same either way.
- Editing a user-catalogue entry after a `--write` pull re-dates published rows: not supported,
  start a fresh local home.
- An exceptional release published at another time than its rule (a shutdown delay) gets the
  rule time unless the release calendar has the day.
- All vintage files of a FRED-MD panel must be archived before its first publish: an older month
  archived later reorders history (`verify` reports it).
- A provider that rewrites past ALFRED history is reported (`provider_history_changed`), never
  applied: published rows stay reproducible.
- Adding past days to the release calendar changes `known_at` values: bump `RULE_VERSION`. So
  does removing an early row after adding its case to `calendar/date_corrections.toml`:
  published rows are never changed, so the next build only adds the corrected row beside the
  early one. Until the bump, `first_release` and reads before the corrected time return the early
  row, and the daily job stays degraded (`known_before_release`).
- `macro_releases` rows from calendars are keyed by the scheduled day: calendars (BLS,
  Eurostat) do not state the reference period, which is in `reference_period` when they do (BEA)
  and `unstated` otherwise.
- German inflation-linked yields are not in the Bundesbank term-structure data (per-bond real
  yields only, `BBSSY`); a 10y real yield would be interpolated: chantier 2.
- Release calendars date observations only from schedules captured before the event. Rare
  cases move a row later on a rebuild (never earlier): a schedule first captured after an
  off-calendar vintage was built, or a capture imported with an old timestamp. A same-day delay
  seen only after the event is not applied (the row keeps the scheduled time).
- A published surprise is never restated: a backfill that changes its inputs leaves it as
  published; restating is a new `method_version`. Compute surprises after the backfills.
- Survey surprises cover US GDP (Philadelphia Fed SPF); quarterly-average CPI and the ECB SPF are
  not done yet. The NY Fed Staff Nowcast offers no downloadable file (deferred).
- Eurostat news releases corrected in place are excluded (their original values are lost),
  except a correction of the component weights only: kept when the text says so explicitly and
  no rate read carries Eurostat's `rr` mark (`corrected_weights_only` in the report).
- Euro-area first published values (unemployment, HICP, GDP growth, industrial production, retail
  trade) go back to 2001 and are read in the sentence that opens each release; anything that is
  not an exact known wording is refused, never guessed. Earlier releases are not online as text.
- Eurostat news releases: an unreadable release is reported (`unreadable_release`) when a later
  release parses; the newest unreadable one fails the build (a layout change).
- The euro area is EA21 since January 2026: monthly Eurostat series use `EA21`, which a future
  enlargement replaces with a dated segment.

## How to release

The `release` workflow publishes `myopenfund-macro-data` to PyPI by trusted publishing (tag
`vX.Y.Z`, or Actions -> release -> Run workflow with target `pypi`, or `testpypi` for a
rehearsal) once the `pypi` environment's reviewer approves. Before the first release, PyPI needs a
pending trusted publisher for this repository, workflow `release.yml` and environment `pypi`, and
the repository needs the `pypi` environment with a required reviewer (and `testpypi`, the same way,
for a rehearsal): the build stops while the target environment has none.

1. Set the version in `src/macro_data/__init__.py` and the `CHANGELOG.md` entry, on a branch,
   through a pull request.
2. Run the workflow on `main`. Its guard (`scripts/check-no-direct-references.sh`) fails the build
   while `pyproject.toml` pins a dependency by git URL, and checks the built wheel's
   `Requires-Dist` again.
3. The workflow then creates the tag `vX.Y.Z` and the GitHub Release with the repository secret
   `RELEASE_TOKEN`, a fine-grained personal access token with Contents and Workflows read/write on
   this repository (the workflow's own token may not create a tag once `main` changed a file under
   `.github/workflows/`). Without the secret the run stops before publishing; there is no fallback
   to the workflow's token. A tag pushed with that token starts the workflow again; the release
   writes a mark in the tag annotation and that second run skips every job.
4. If PyPI got the package but the tag is missing, re-run the failed job or run the workflow again
   (the upload skips files already there); if the tag exists but the Release is missing, re-run
   only the failed `github-release` job.

The `image` workflow builds the daily job's image (`ghcr.io/myopenfund/macro-data`) on `main`
(tags `main` and the full commit sha) and on a release tag; the NAS recipe pins one with
`MACRO_DATA_IMAGE_TAG` (`deploy/nas/README.md`).

## Sources and notices

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of
St. Louis.

Cleveland Fed inflation nowcasts (CC BY 4.0): Inflation Nowcasting. Federal Reserve Bank of
Cleveland. https://doi.org/10.26509/frbc-inflationnowcast

## Licence

Code: MIT. Data keep the licence of their source; see `docs/SOURCES.md`.
