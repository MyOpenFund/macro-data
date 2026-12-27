# Changelog

## 0.1.0 — 2026-12-27

First release. The entries below are the development history, most recent work first; an entry that says
"was" or "no longer" compares with an earlier commit, never with a published version.

**Reading without a store, and for the MCP**

- **Find a series in ordinary words**: `search.search_series("euro area inflation")`, over the
  packaged catalogue or a store's; each hit says whether it can be read without a store.
- **`macro_data.live`**: series, naive surprises and the release calendars without a store, for a
  caller that must not mislead. What a live read cannot say truthfully is refused with its reason
  (a past `as_of` on a source of today's values, the first release of a euro-area flash).
- **`read.collect_findings()`** gives what a read has to say (withheld periods, corrected dates) as a
  list, per call: capturing Python warnings is not safe with threads. Warnings are unchanged.
- **`read.releases`**: `release_id`, `event_status` and `time_basis`; only the highest rule version (a
  rule change would have doubled every event). Its documentation said the range was on the
  reference period: it is on the scheduled day. New `read.calendar_coverage`.
- **`read.first_release` warns when the store lacks the series' own first-release source** (the
  Eurostat flash): the ECB's first value would pass for the first one published. New `read.holds`.

**If you installed macro-data from git before this release**

- A store or an archive written by commit `9169d40` (2026-12-23) or later works as it is: contracts
  (1.0.0) and `RULE_VERSION` (1) are unchanged since.
- A store made before commit `332e4bc` must be made again: contracts changed without a new version
  (`series_ids` left `macro_releases`; the columns of corrected dates and flags were added).
- Do not go back to an older commit with an archive this version has written to.
- Code that turns warnings into errors must filter `FirstReleaseWithheldWarning`,
  `TierCWithheldWarning` and `DateCorrectedWarning`.
- `known_before_release` and `date_correction_unmatched` now keep the daily job degraded (exit 3)
  every day while they last.

- **open-data-store 0.6 allowed** (`>=0.4.1,<0.7`): the store stack can move to 0.6.0 without
  failing at install. The macro contracts are the same in both; CI runs the suite on the
  released version and on the store's `main`.
- **The Docker image installs open-data-store 0.6.0** (was 0.5.0). Run it only on a store already on
  0.6.0: the image publishes everything waiting in `landing/`, and a publisher and a batch of
  different versions can end in quarantine.
- **Euro-area first published values since 2001**, read in the opening sentence of each Eurostat
  release: `ea_unemployment_rate`, `ea_hicp_yoy`, `ea_gdp_qoq`, and two new series, `ea_ip_mom`
  (industrial production) and `ea_retail_mom` (retail trade), change on the previous month.
  Unemployment is now known the morning of its release instead of up to a month later, so it no
  longer needs an exemption from the daily check. 2001-2004 comes from the Commission's press
  corner (176 releases listed in the package). An unknown wording is refused, never guessed.
- **No first release rather than a false one at the euro-area switch.** A period that a provider
  showed before its own segment starts (a Eurostat value captured live in 2027, before its segment
  starts on 2028-01-01) has no first release from it: its next value, inside the segment, is a
  revision. `first_release` counts them with `FirstReleaseWithheldWarning`; surprises and the
  daily check use the same rule. Code that turns warnings into errors must filter it.
- **A revised FRED-MD/QD file comes after the file it corrects.** Fetched inside its own month,
  it is dated 1 s after the end of that month (`build.REVISED_FILE_DELAY`), not at its fetch,
  which sorted it before the regular file. No published row changes: a build of the first-load
  archive gives the same 1,137,192 `fredmd` rows before and after (its only revised files,
  `2026-rev-08`, were fetched months after August).
- **The daily job stays degraded while an early row is in the store.** `known_before_release`
  and `date_correction_unmatched` now degrade every run while they last, not only the first day.
  A date correction added after its row is published only adds the corrected row beside the
  early one; the early row stays until a `RULE_VERSION` bump (the toml header, `DATA_ISSUES.md`
  and the README say so).
- **Surprises since the last good run.** The daily job computes surprises for the releases since
  7 days before the last good run (recorded, `ok`, no step degraded or in error), at most 92 days
  back (`daily.SURPRISE_CATCH_UP_DAYS`), so a first value that lands after a stop, failed or
  degraded days still gets its surprise. Without a good run in that window (the first run too) it
  starts there and reports `surprise_catch_up_capped`, never degrading. A build degraded every day
  by old findings keeps the window at 92 days: only missing surprises are added. The report
  records `surprises_since`.

- **The daily job keeps only what is new.** ALFRED: a small request per series lists its vintage
  dates, and its history is fetched only when one is missing from the archive (always during the 2
  days after a vintage, and in full every 30 days; `fetch --source alfred --full` fetches
  everything). Other sources: an answer identical to the previous one is recorded without storing
  its payload again. The report counts the series left `unchanged`.
- The build reads the archive one answer at a time and keeps only changes: a new capture adds
  little to the memory it needs, and the whole FRED-MD/QD history (1999 to 2026, 1.1 million rows)
  is built under 1 GB. The rows are the same. A corrigendum stated by several captures of a listing
  is reported once.
- Older versions cannot read an archive that holds such short records: do not go back to one with
  the same archive.
- NAS compose: the catalogue password goes through `PGPASSWORD`, no longer inside the catalogue
  string; reports redact it too.
- **Corrected dates, visible to users.** 42 entries of `calendar/date_corrections.toml` give the
  right time to vintages their provider dated before publication (ECB vintages of the eve of a
  Eurostat release or filed under the wrong month, US PCE prices published at 10:00, H.15 yields of
  1 and 2 April 2015). Each row says so (`known_at_basis = corrected`, `known_at_provider`,
  `date_correction_id`), reads warn (`DateCorrectedWarning`), `read.date_corrections()` and
  `docs/DATA_ISSUES.md` list them. Code that turns warnings into errors must filter it.
- `macro-data acceptance` and the daily job report `known_before_release`: a value dated before
  its official first release.
- Three longer US series, each with first published values: `us_cpi_nsa_index` (`CPIAUCNS`, vintages
  from 1949), `us_retail_sales_sic` (`RETAIL`, 1966 to 2001, discontinued) and `us_ahe_production`
  (`AHETPI`, from 1999). They differ in definition from `us_cpi_sa_index`, `us_retail_sales` and
  `us_ahe_private`, so they are separate series; no surprise is computed for them. CPI vintages
  have their own index base (1953, 1962, 1971, 1988), and 34 first values of the old retail series
  arrive a month late in ALFRED. A user catalogue that already holds one of these codes is refused
  with the way to fix it.
- `macro_releases` no longer has `series_ids`: it came from the current catalogue, so adding a
  series changed rows already published and the store refused the whole calendar batch. The series
  of a release are the `macro_series` rows with its `release_id`.
  The contract keeps version 1.0.0 (never released); a store made from an earlier commit must be
  made again.
- Treasury: years before a curve exists (real yields before 2003) are not requested. A 1990-to-today
  load stopped on their 404 before any real yield was fetched.
- Works with open-data-store 0.5 (`>=0.4.1,<0.6`, was `<0.5`).
- Euro-area HICP, real GDP, unemployment and sentiment stay on the ECB Real-Time Database until
  2027-12-31 (was 2026-12-31): on the switch to Eurostat captures their history is tier C, which
  reads refuse, so the series would have been empty on 1 January 2027.
- `read.series_asof`, `first_release` and `vintage_matrix` warn with the number of periods left out
  because only tier-C rows hold them (`TierCWithheldWarning`; `pull` finding `tier_c_withheld`). Code that turns warnings into errors
  must filter it: a read of the past starts to warn once a later capture holds more periods.
- Treasury: the record id that real-yield entries carry (`DailyTreasuryRealYieldCurveRateDataId`)
  no longer fails the build of both curves.
- Surprises: `naive` is now version 2. An unstable AR fit is published with
  `expectation_flag = unstable_fit` (the May 2020 payrolls forecast was −200 million jobs) and
  never enters the scale of the other surprises, a month never published drops only the
  regression rows it touches instead of restarting the window, and `surprise_std` uses the median
  absolute deviation of the last 5 years. Each row records `n_obs`, `p`, `root` and `scale_n`.
  Version 1 stays computable (`NAIVE_V1`).
- FRED-MD/QD: the appendix zips of the official page are skipped, and the history zips' member
  names (`FRED-MD-2025m05.csv`, `FRED-QD_2018m05.csv`, `FRED-QD_2019m1.csv`) are read.
- FRED-QD vintages are dated at the end of their month, like FRED-MD: a file of one panel no
  longer makes the other panel's file of the same month a revised one.
- FRED-MD/QD: a revised (or second) file of a month is no longer applied when a newer vintage of
  its panel is already known; it is reported (`revised_vintage_not_applied`). Applied at its fetch
  time, it took current reads back to its own month.
- `read.first_release` no longer returns the revision of a period first seen in a tier-C capture:
  that period was published before we captured it and has no first print from that provider.
- `initial_backfill` also marks history a vintage source adds later (US payrolls 1939–1950 in the
  vintage of 1961-11-04) and the whole first FRED-MD/QD file of a series, so `read.first_release`
  no longer returns them as first prints. New periods after the latest known one stay first prints.
- Daily job: a packaged catalogue entry can carry a `release_check_exemption` (`until`, `reason`). Euro-area
  unemployment has one until 2028-01-01, the switch from the ECB vintages to Eurostat: its release
  is listed under `exempted_releases` instead of degrading the run about twelve times a year.
- `build` of a release calendar reports its findings (`calendar_no_mapped_event`,
  `superseded_bad_payload`), which were dropped; the step's status and the daily verdict do not
  change.
- Eurostat news releases: eight flash releases of 2015-2021 that the parser refused are read (table
  header split over lines, `EA` row without a composition, PDF without a date line, feed code with
  a leading zero). Among them the first GDP estimate of 2020 Q1 (-3.8%). Found on a trial load.
- `publish` reports one finding (`batch_refused`) per batch the open-data-store publisher refused,
  with its contract, batch id and reasons; the exit code does not change.
- `publish` also reports one finding (`batch_error`) per batch the publisher left in `landing/` on an
  error: from open-data-store 0.5, a batch of an unknown contract is one of them.
- Security: the store's connection string and password no longer appear in any finding (every field
  is scrubbed), in either JSON report or in an error printed by a command, whatever the quoting.
  An unexpected error prints its place and its scrubbed text instead of a raw traceback (exit 1 as
  before), and every report cuts a text at 2,000 characters, as the daily report did.
- ALFRED series with more than 2,000 vintage dates (long daily series such as `DGS10`) are
  fetched in real-time windows; ECB RTD `Delete` rows are dated by `VALID_TO`, and one reloaded
  the same day is no withdrawal. Both found on live data.
- Standalone use: `macro-data init --local DIR` (a local store with every macro contract
  approved), `macro-data pull CODE` (one series end to end, any FRED code, with or without a
  store) and the public module `macro_data.standalone`; ad-hoc FRED series in a user catalogue
  (`MACRO_DATA_USER_CATALOG`); HTTP errors keep the provider's message (`HttpError.detail`).
- Package scaffold and CI.
- Producer-owned open-data-store contracts `macro_series`, `macro_observations`,
  `macro_releases`, `macro_surprises`, `macro_fetch_log` (1.0.0) and source declarations.
- Release-time rules and conservative `known_at`; immutable raw archive; series catalogue with
  dated provider segments; FRED/ALFRED and FRED-MD/QD adapters.
- Deterministic vintage build, pipeline and `macro-data` CLI; point-in-time read API
  (`docs/PUBLIC_API.md`).
- Euro area, curves and calendars (chantier 1, PR 2): SDMX-CSV adapters (ECB, Eurostat,
  Bundesbank), ECB Real-Time Database vintages, US Treasury par and real curves, H.15 through
  ALFRED, ECB AAA and all-issuer curves, Bundesbank 10y; curve points dated by publication rules
  with `observed_at`; Philadelphia Fed RTDSM vintages and SPF at its official release dates;
  BLS, BEA and Eurostat release calendars into `macro_releases`; US federal and TARGET business
  days.
- Nowcasts, surprises and the daily job (chantier 1, PR 3): Cleveland Fed inflation nowcasts and
  the Atlanta Fed GDPNow archive before ALFRED; macro surprises (`naive` AR by BIC on the
  pre-release vintage, `nowcast`, quarterly `survey`) with actuals inside one vintage and
  `known_at` = the latest input; `read.surprises`; `macro-data surprises`, `daily` (verdict,
  report, ntfy, `pg_dump` before publishing), `acceptance`; Docker image, Dockge recipe and the
  release workflow.
- Contracts partitioned by `source_code`, like every open-data-store standard contract;
  `macro_surprises` carries the release `round` in its key.
