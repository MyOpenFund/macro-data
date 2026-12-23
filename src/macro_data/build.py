"""Deterministic build: archive + catalogue + rules → contract tables (spec §6, plan Task 9).

A pure function of the archive, the catalogue, the release-time rules, the release calendar and
``now``. Rules:

- One row per change: within a provider series and period, a version whose value and status equal
  the previous emitted version's emits nothing.
- Vintage-dated sources (ALFRED): ``known_at`` from the vintage day — the official calendar time
  when the release calendar has the release that day; when the nearest calendar day for that
  release (within ``match_window_days``) differs, the later of the two days is kept, and beyond
  ``tolerance_bdays`` a ``vintage_date_mismatch`` finding is added; else the release-time rule,
  else end of day. A value whose real-time period ends with no successor version was deleted by
  the provider: a ``withdrawn`` row (value null) is emitted the day after.
- FRED-MD/QD files: ``known_at`` = end of the vintage month, New York (``vintage_month_end``). A
  revised file for a month already seen is dated at its first fetch (``collected``, ``fetch_time``);
  when a newer month of its panel is already known then, it is reported and not applied.
  A period missing from a later full vintage is ``withdrawn``.
- Captured sources (tier B, no vintage dates): a change seen in a capture is dated at the latest
  calendar release time of the series' release between the previous capture and this one; with
  none, at the capture's fetch time (``collected``, ``fetch_time``), and a change to an existing
  value adds an ``unscheduled_revision`` finding. Periods before ``tier_b_since`` are tier C:
  ``known_at`` = the first capture that saw them (``collected``, ``backfill_fetch``).
- ``fetch_id`` is the archive reference of the first fetch that saw the version, so reruns
  republish identical rows. Within a period, ``known_at`` strictly increases; a version that would
  not is moved to the end of its day, then to its fetch time.
- A vintage listed in ``calendar/date_corrections.toml`` takes the corrected time (basis
  ``corrected``); the row keeps the provider's time in ``known_at_provider``.
- A row whose ``known_at`` is still after ``now`` is held back (``held_back_future``) until a later
  run: open-data-store refuses a known_at in the future.
- Only complete fetches are used: a paged fetch missing a page is skipped (``incomplete_fetch``).
"""

from __future__ import annotations

import bisect
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pyarrow as pa
from open_data_store.contracts.rules import conform

from macro_data.adapters.base import RAW_OBS_SCHEMA, Adapter, ParseError
from macro_data.archive import FetchResult, RawArchive
from macro_data.catalog import Catalog, CatalogEntry
from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_SERIES
from macro_data.corrections import DateCorrection, load_corrections
from macro_data.corrections import index as index_corrections
from macro_data.sources import source_info
from macro_data.timing import (
    DEFAULT_TZ,
    PROVIDER_TZ,
    KnownAt,
    ReleaseRule,
    dates_agree,
    end_of_day,
    release_known_at,
)

__all__ = ["BuildResult", "Finding", "build_catalog_rows", "build_observations"]

FREDMD_TZ = "America/New_York"
# Archive kinds that carry observations, per source.
VINTAGE_KINDS = {
    "alfred": ("observations",),
    "fredmd": ("vintage",),
    "treasury": ("par", "real"),
    "ecb": ("data",),
    "eurostat": ("data",),
    "bundesbank": ("data",),
    "ecb_rtd": ("history",),
    "philly_rtdsm": ("rtdsm",),
    "philly_spf": ("spf",),
    "eurostat_releases": ("press", "index", "release_page", "release_pdf"),
    "cleveland_nowcast": ("month", "quarter", "year"),
    "atlanta_gdpnow": ("workbook",),
}
# Forecasts (nowcasts, surveys): no initial_backfill (their first vintage is not history).
FORECAST_SOURCES = frozenset({"philly_spf", "cleveland_nowcast", "atlanta_gdpnow"})
DAILY_NOWCASTS = frozenset({"cleveland_nowcast", "atlanta_gdpnow"})
NEW_YORK = "America/New_York"
# ECB Real-Time Database vintages carry Economic Bulletin dates: known at the end of that day.
RTD_TZ = "Europe/Berlin"
DEFAULT_KINDS = ("observations",)
# Sources whose versions carry their own vintage day; one fetch per provider series.
VINTAGE_DATED = frozenset(
    {
        "alfred",
        "ecb_rtd",
        "philly_rtdsm",
        "philly_spf",
        "eurostat_releases",
        "cleveland_nowcast",
        "atlanta_gdpnow",
    }
)
# Sources whose fetches are independent dated documents (one release each), not full histories:
# no append-only horizon (a release archived late is still its own first print) and no dedup of
# an unchanged value (each release is its own row), so a late document only adds rows.
INDEPENDENT_DOCUMENTS = frozenset({"eurostat_releases"})
# Sources whose archive request key is the provider key (one fetch per provider series).
REQUEST_IS_KEY = frozenset({"alfred", "ecb_rtd"})
MATCH_WINDOW_DAYS = 10
# A curve point first captured more than this many days after its rule publication time was not
# observed when published (a capture gap or a backfill): tier C at the capture, not tier B.
MAX_CAPTURE_LAG_DAYS = 7
EURO_PROVIDERS = frozenset({"eurostat", "ecb", "bundesbank"})


@dataclass(frozen=True)
class Finding:
    code: str
    provider_key: str
    detail: str


@dataclass
class BuildResult:
    table: pa.Table
    findings: list[Finding] = field(default_factory=list)


@dataclass(frozen=True)
class _Version:
    """One provider value version of one period, before dedup and dating."""

    period: str
    period_start: date
    frequency: str
    value: float | None
    status: str
    order: tuple  # sort key within the period (vintage day, label, fetch time)
    fetch_id: str
    fetched_at: datetime
    vintage_day: date | None = None
    vintage_label: str | None = None
    curve_id: str | None = None
    tenor_months: float | None = None
    known: KnownAt | None = None  # set when the version's time is fixed by its source
    window_start: datetime | None = None  # previous capture of the provider series (tier B)
    observed_at: datetime | None = None  # when a market value was measured (curves)


def _groups(archive: RawArchive, source_code: str) -> list[tuple[str, list[FetchResult]]]:
    """Complete fetches, as (fetch_id, pages), ordered by first fetched_at."""
    kinds = VINTAGE_KINDS.get(source_code, DEFAULT_KINDS)
    groups: dict[tuple[str, str], list[tuple[str, FetchResult]]] = defaultdict(list)
    found = [x for kind in kinds for x in archive.iter(source_code, kind=kind)]
    for ref, r in found:
        gid = r.request.get("fetch_group", ref)
        groups[(r.request_key, gid)].append((ref, r))
    out = []
    for (_key, _gid), pages in groups.items():
        pages.sort(
            key=lambda p: (
                int(p[1].request.get("window", "0")),
                int(p[1].request.get("page", "0")),
                p[0],
            )
        )
        out.append((pages[0][0], [p[1] for p in pages], pages))
    out.sort(key=lambda g: (g[2][0][1].fetched_at, g[0]))
    return [(fid, rs) for fid, rs, _ in out]


def _window_start(page: FetchResult) -> date | None:
    if int(page.request.get("window", "0")) == 0:
        return None
    return date.fromisoformat(page.request["window_start"])


def stitch_windows(parts: list[tuple[date | None, pa.Table]]) -> pa.Table:
    """One ALFRED fetch served in real-time windows, as one request would have served it: a row
    starting at the start of window k > 0, for a period whose row in the earlier windows ends
    the day before with the same value and status, is that row cut by the window: the two
    merge. A different value at that day is a real revision and stays. (Rows are identical
    without this; the merge keeps a moved window boundary from looking like a new vintage.)"""
    kept: list[dict] = []
    open_rows: dict[tuple[str, str], dict] = {}
    for start, table in parts:
        for r in table.to_pylist():
            k = (r["provider_key"], r["period"])
            prev = open_rows.get(k)
            if (
                start is not None
                and r["vintage_day"] == start
                and prev is not None
                and prev["vintage_end"] == start - timedelta(days=1)
                and (prev["value"], prev["status"]) == (r["value"], r["status"])
            ):
                prev["vintage_end"] = r["vintage_end"]
                continue
            kept.append(r)
            if prev is None or r["vintage_day"] >= prev["vintage_day"]:
                open_rows[k] = r
    schema = parts[0][1].schema if parts else RAW_OBS_SCHEMA
    return pa.Table.from_pylist(kept, schema=schema)


def _complete(pages: list[FetchResult]) -> bool:
    """Every page of every real-time window (one window for fetches archived before windows)."""
    windows = int(pages[0].request.get("windows", "1"))
    by_window: dict[int, list[FetchResult]] = defaultdict(list)
    for p in pages:
        by_window[int(p.request.get("window", "0"))].append(p)
    if set(by_window) != set(range(windows)):
        return False
    for ps in by_window.values():
        if "pages" not in ps[0].request:  # one answer; its "page" may be a feed page number
            continue
        expected = int(ps[0].request["pages"])
        if {int(p.request.get("page", "0")) for p in ps} != set(range(expected)):
            return False
    return True


def _time_of(
    release_id: str | None,
    day: date,
    rules: Sequence[ReleaseRule],
    calendar_days: Mapping[str, list[date]],
    calendar: Mapping[tuple[str, date], datetime],
    tolerance_bdays: int,
    window: int,
    key: str,
    findings: list[Finding],
) -> KnownAt:
    if release_id is None:
        return release_known_at("alfred", "vintage", day, rules)
    provider, release = release_id.split(".", 1)
    days = calendar_days.get(release_id, [])
    near = [d for d in days if abs((d - day).days) <= window]
    if near:
        cal_day = min(near, key=lambda d: (abs((d - day).days), -d.toordinal()))
        bcal = "target" if provider in EURO_PROVIDERS else "us_federal"
        if not dates_agree(day, cal_day, tolerance_bdays, calendar=bcal):
            findings.append(
                Finding(
                    "vintage_date_mismatch",
                    key,
                    f"vintage {day} vs calendar {cal_day} for {release_id}: later day kept",
                )
            )
        if cal_day >= day:
            cal_time, cal_basis = calendar[(release_id, cal_day)]
            if cal_basis != "release_calendar":  # a date-only calendar: its day, the rule's time
                return release_known_at(provider, release, cal_day, rules)
            try:
                return release_known_at(provider, release, cal_day, rules, calendar_time=cal_time)
            except ValueError as exc:  # a date-only or inconsistent calendar entry
                findings.append(Finding("calendar_time_refused", key, str(exc)))
                return release_known_at(provider, release, max(day, cal_day), rules)
    return release_known_at(provider, release, day, rules)


def _alfred_versions(
    fid: str, pages: list[FetchResult], table: pa.Table, source_code: str
) -> dict[tuple[str, str], list[_Version]]:
    out: dict[tuple[str, str], list[_Version]] = defaultdict(list)
    fetched = pages[0].fetched_at
    by_period: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in table.to_pylist():
        by_period[(r["provider_key"], r["period"])].append(r)
    for (key, period), rows in by_period.items():
        rows.sort(key=lambda r: r["vintage_day"])
        for i, r in enumerate(rows):
            out[(key, period)].append(
                _Version(
                    period,
                    r["period_start"],
                    r["frequency"],
                    r["value"],
                    r["status"],
                    (r["vintage_day"],),
                    fid,
                    fetched,
                    vintage_day=r["vintage_day"],
                )
            )
            end = r["vintage_end"]
            nxt = rows[i + 1]["vintage_day"] if i + 1 < len(rows) else None
            if end is not None and (nxt is None or nxt > end + timedelta(days=1)):
                gone = end + timedelta(days=1)
                # a deletion is not a release: dated at the end of the day it took effect
                eod = release_known_at(source_code, "withdrawal", gone, ())
                out[(key, period)].append(
                    _Version(
                        period,
                        r["period_start"],
                        r["frequency"],
                        None,
                        "withdrawn",
                        (gone,),
                        fid,
                        fetched,
                        vintage_day=gone,
                        known=KnownAt(eod.at, "published", "date_end_of_day"),
                    )
                )
    return out


def _union_first_seen(
    per_fetch: list[dict[tuple[str, str], list[_Version]]],
    findings: list[Finding],
    append_only: bool = True,
) -> dict[tuple[str, str], list[_Version]]:
    """Merge the versions of every fetch, append-only: a version keeps the first fetch that saw
    it, and a later fetch only adds versions after the last vintage day already seen for the
    period (a provider rewriting past history is reported, never applied, so rows already
    published stay reproducible)."""
    merged: dict[tuple[str, str], dict[tuple, _Version]] = defaultdict(dict)
    for versions in per_fetch:
        horizon = {k: max(d) for k, d in merged.items() if d}
        for k, vs in versions.items():
            for v in vs:
                have = merged[k].get(v.order)
                if have is None:
                    if append_only and k in horizon and v.order <= horizon[k]:
                        findings.append(
                            Finding(
                                "provider_history_changed",
                                k[0],
                                f"{k[1]} vintage {v.order[0]} appeared after later vintages; "
                                "ignored",
                            )
                        )
                        continue
                    merged[k][v.order] = v
                elif (have.value, have.status) != (v.value, v.status):
                    findings.append(
                        Finding(
                            "provider_history_changed",
                            k[0],
                            f"{k[1]} vintage {v.order[0]}: {have.value} then {v.value}; "
                            "first seen kept",
                        )
                    )
    return {k: [d[o] for o in sorted(d)] for k, d in merged.items()}


def _month_end(label: str) -> date:
    y, m = (int(x) for x in label.split("-"))
    return (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)


def _is_revised_file(name: str) -> bool:
    return "rev" in re.split(r"[^a-z]+", name.lower())


def _snapshot_versions(
    groups: list[tuple[str, list[FetchResult], pa.Table]],
    source_code: str,
    findings: list[Finding],
    scope_of=lambda r: r.request_key,
) -> dict[tuple[str, str], list[_Version]]:
    """Full-vintage sources (FRED-MD/QD files, tier-B captures): diff successive snapshots.

    Snapshots are ordered by the time they became known: a regular FRED-MD file at the end of
    its vintage month; a revised file (``rev`` in its name), or a second file of its panel for a
    month already seen, at its fetch time; a capture at its fetch time. Vintage files of a panel
    must all be archived before its first publish: an older month archived later reorders history
    (``verify`` reports it).

    A revised or second file is left out when a newer month of its panel was known by the time it
    was fetched (finding ``revised_vintage_not_applied``): applied at its fetch time, it would
    outrank that newer month and take current reads back to an older one. "Known" is the newer
    file's own date, not its fetch order, which is arbitrary in a first load. The price: a revised
    file already published, then a newer month archived late (its month over before the revised
    fetch), leaves published rows this build no longer makes. They stay the latest until a vintage
    changes those cells, and ``verify`` reports them as an error.
    """
    out: dict[tuple[str, str], list[_Version]] = defaultdict(list)
    seen_labels: set[tuple[str, str]] = set()  # (panel, month)
    snaps = []
    dated: list[tuple[str, str, datetime]] = []  # (panel, month, known at) of every vintage file
    repeats: dict[int, tuple[str, str]] = {}  # snapshot index → (panel, month) of a revised file
    for fid, pages, table in groups:  # groups come in fetch order
        fetched = pages[0].fetched_at
        # FRED-MD and FRED-QD publish the same months: one snapshot per panel (``md:``, ``qd:``)
        by_month: dict[tuple[str, str | None], dict[str, dict[str, dict]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        for r in table.to_pylist():
            label = r["vintage_label"]
            panel = "" if label is None else r["provider_key"].partition(":")[0]
            slot = by_month[(panel, label)][r["provider_key"]]
            have = slot.get(r["period"])
            if have is not None and have["value"] != r["value"]:
                findings.append(
                    Finding("duplicate_vintage_member", r["provider_key"], f"{fid} {r['period']}")
                )
            slot[r["period"]] = r
        revised = _is_revised_file(pages[0].request_key)
        for month, keys in sorted(by_month.items(), key=lambda kv: (kv[0][1] or "", kv[0][0])):
            label = month[1]
            if label is None:
                known = None
                at = fetched
            elif not revised and month not in seen_labels:
                at = end_of_day(_month_end(label), FREDMD_TZ)
                known = KnownAt(at, "published", "vintage_month_end")
            else:
                at = fetched
                known = KnownAt(fetched, "collected", "fetch_time")
                repeats[len(snaps)] = month
            if label is not None:
                dated.append((*month, at))
                if not revised:
                    seen_labels.add(month)
            scope = scope_of(pages[0])
            snaps.append(((at, fetched, fid, label or ""), fid, fetched, label, keys, known, scope))
    left_out = set()
    for i, (panel, label) in repeats.items():
        (at, *_), fid, *_ = snaps[i]
        if any(p == panel and m > label and known_at <= at for p, m, known_at in dated):
            left_out.add(i)
            detail = f"{fid}: a newer vintage was already known at its fetch, {at}"
            findings.append(Finding("revised_vintage_not_applied", f"{panel}:{label}", detail))
        else:
            findings.append(Finding("revised_vintage_file", label, fid))
    snaps = [s for i, s in enumerate(snaps) if i not in left_out]
    snaps.sort(key=lambda s: s[0])
    # A snapshot is complete for its scope only (a FRED-MD panel; a Treasury year file): a period
    # missing from a later snapshot of the same scope is withdrawn, never one of another scope.
    previous: dict[tuple[str, str], dict[str, dict]] = {}
    last_capture: dict[tuple[str, str], datetime] = {}
    for order, fid, fetched, label, keys, known, scope in snaps:
        for key, periods in keys.items():
            window = last_capture.get((scope, key))
            common = dict(
                fetch_id=fid,
                fetched_at=fetched,
                order=order,
                vintage_label=label,
                known=known,
                window_start=window,
            )
            for period, r in periods.items():
                out[(key, period)].append(
                    _Version(
                        period=period,
                        period_start=r["period_start"],
                        frequency=r["frequency"],
                        value=r["value"],
                        status=r["status"],
                        curve_id=r["curve_id"],
                        tenor_months=r["tenor_months"],
                        observed_at=r["observed_at"],
                        **common,
                    )
                )
            for period, r in previous.get((scope, key), {}).items():
                if period not in periods:
                    out[(key, period)].append(
                        _Version(
                            period=period,
                            period_start=r["period_start"],
                            frequency=r["frequency"],
                            value=None,
                            status="withdrawn",
                            curve_id=r["curve_id"],
                            tenor_months=r["tenor_months"],
                            **common,
                        )
                    )
            previous[(scope, key)] = periods
            last_capture[(scope, key)] = fetched
    return out


def _initial_backfill(
    versions: Mapping[tuple[str, str], list[_Version]], source_code: str
) -> set[tuple[str, str, tuple]]:
    """(provider key, period, version order) of the rows that bring history already published
    elsewhere, never a first print (``initial_backfill``; spec §17 S2, strict rule, extended):

    - in a series' first vintage, every period but the latest was released (and possibly revised)
      before the source recorded it. No lag to tune, and a fast release (payrolls, claims) never
      passes a revised value off as a first print;
    - in a later vintage, so was every new period older than one already known: history the
      source added later (US payrolls 1939-1950 in the vintage of 1961-11-04) or a hole filled
      late. New periods after the latest known one are first prints, even several at once (the
      October and November 2025 payrolls);
    - a FRED-MD/QD series' first file is backfill as a whole, its latest period included: the
      file is a monthly snapshot of FRED, so that value may be a revision too.

    Forecasts have no history to backfill; captures are tier C instead.
    """
    whole_first = source_code == "fredmd"
    if source_code in FORECAST_SOURCES or not (whole_first or source_code in VINTAGE_DATED):
        return set()
    entered: dict[str, dict[tuple, list[tuple[date, str]]]] = defaultdict(lambda: defaultdict(list))
    listed: dict[tuple[str, tuple], date] = {}  # latest period of a vintage, "." cells included
    for (key, period), vs in versions.items():
        for v in vs:
            at = (key, v.order)
            listed[at] = max(listed.get(at, v.period_start), v.period_start)
        first = next((v for v in vs if v.status != "withdrawn"), None)
        if first is not None:
            entered[key][first.order].append((first.period_start, period))
    out = set()
    for key, vintages in entered.items():
        top: date | None = None  # latest period known before the vintage
        for order in sorted(vintages):
            new = vintages[order]
            newest = max(start for start, _ in new)  # with a value: a "." cell is not known yet
            if top is None:
                last = listed[(key, order)]
                old = [p for start, p in new if whole_first or start < last]
            else:
                old = [p for start, p in new if start < top]
            out |= {(key, p, order) for p in old}
            top = newest if top is None else max(top, newest)
    return out


def build_observations(
    archive: RawArchive,
    catalog: Catalog,
    rules: Sequence[ReleaseRule],
    adapters: Mapping[str, Adapter],
    *,
    source_code: str,
    rule_version: int,
    release_calendar: Mapping[tuple[str, date], datetime] | None = None,
    tolerance_bdays: int = 1,
    tier_b_since: Mapping[str, date] | None = None,
    now: datetime | None = None,
    match_window_days: int = MATCH_WINDOW_DAYS,
    max_capture_lag_days: int = MAX_CAPTURE_LAG_DAYS,
    corrections: Sequence[DateCorrection] | None = None,
) -> BuildResult:
    """Rows of ``macro_observations`` for one source, from everything archived for it.
    ``corrections`` defaults to the packaged date corrections."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    # values: a datetime (an official calendar time) or (time, basis) from calendar_times
    calendar = {
        k: v if isinstance(v, tuple) else (v, "release_calendar")
        for k, v in (release_calendar or {}).items()
    }
    calendar_days: dict[str, list[date]] = defaultdict(list)
    for rid, day in sorted(calendar):
        calendar_days[rid].append(day)
    tier_b_since = dict(tier_b_since or {})
    findings: list[Finding] = []
    adapter = adapters[source_code]
    # a source whose listing pages also carry values reads them through ``observations``
    values_of = getattr(adapter, "observations", adapter.parse)

    parsed: list[tuple[str, list[FetchResult], pa.Table]] = []
    unknown: set[str] = set()
    groups = _groups(archive, source_code)
    # A broken or incomplete answer is superseded by a later good, complete fetch of the same
    # request (the archive is immutable); the newest answer of a request failing to parse fails
    # the build: a format change never yields a partial table.
    good_after: dict[str, datetime] = {}
    attempts = []
    for fid, pages in groups:
        key = pages[0].request_key
        if source_code in REQUEST_IS_KEY and key not in catalog.keys_for(source_code):
            if key not in unknown:
                unknown.add(key)
                findings.append(Finding("unknown_series", key, f"{source_code}:{key}"))
            continue
        if not _complete(pages):
            attempts.append((fid, pages, None, "incomplete_fetch"))
            continue
        try:
            if source_code == "alfred" and int(pages[0].request.get("windows", "1")) > 1:
                table = stitch_windows([(_window_start(p), values_of(p)) for p in pages])
            else:
                table = pa.concat_tables([values_of(p) for p in pages])
            flags = getattr(adapter, "parse_flags", None)
            for p in pages if flags else ():
                for f in flags(p).to_pylist():
                    # a release corrected in place: its values are not emitted (original lost)
                    findings.append(Finding(f["flag"], f["release_code"], f["detail"] or ""))
        except ParseError as exc:
            attempts.append((fid, pages, None, exc))
            continue
        attempts.append((fid, pages, table, None))
        good_after[key] = max(good_after.get(key, pages[0].fetched_at), pages[0].fetched_at)
    for fid, pages, table, problem in attempts:
        key = pages[0].request_key
        if problem is None:
            parsed.append((fid, pages, table))
            continue
        superseded = key in good_after and good_after[key] > pages[0].fetched_at
        if problem == "incomplete_fetch":
            if not superseded:
                findings.append(Finding("incomplete_fetch", key, fid))
        elif superseded:
            findings.append(Finding("superseded_bad_payload", key, f"{fid}: {problem}"))
        elif source_code in INDEPENDENT_DOCUMENTS and any(
            g > pages[0].fetched_at for g in good_after.values()
        ):
            # one release document among many, chosen by a guessed type: report, do not block
            findings.append(Finding("unreadable_release", key, f"{fid}: {problem}"))
        else:
            raise problem

    if source_code in VINTAGE_DATED:
        versions = _union_first_seen(
            [_alfred_versions(fid, pages, t, source_code) for fid, pages, t in parsed],
            findings,
            append_only=source_code not in INDEPENDENT_DOCUMENTS,
        )
    else:
        scope_of = getattr(adapter, "snapshot_scope", lambda r: r.request_key)
        versions = _snapshot_versions(parsed, source_code, findings, scope_of)
    first_capture: dict[str, datetime] = {}
    for (key, _period), vs in versions.items():
        for v in vs:
            if v.vintage_day is None:
                first_capture[key] = min(first_capture.get(key, v.fetched_at), v.fetched_at)

    backfill = _initial_backfill(versions, source_code)
    corrected = index_corrections(
        load_corrections() if corrections is None else corrections, source_code
    )
    applied: set[tuple[str, date]] = set()  # corrections that changed at least one row
    rows = []
    for (key, period), vs in sorted(versions.items()):
        try:
            entry = catalog.provider_series(source_code, key)
        except KeyError:
            if key not in unknown:
                unknown.add(key)
                findings.append(Finding("unknown_series", key, f"{source_code}:{key}"))
            continue
        since = tier_b_since.get(key)
        last_known: datetime | None = None
        last_state = None
        for v in vs:
            state = (v.value, v.status)
            if state == last_state and source_code not in INDEPENDENT_DOCUMENTS:
                continue
            # a capture source (no vintages of its own) is tier B whatever the entry's other
            # segments are; vintage sources and FRED-MD files keep the entry's tier
            vintaged = source_code in VINTAGE_DATED or source_code == "fredmd"
            tier = entry.pit_tier if vintaged else "B"
            if v.known is not None:
                known = v.known
            elif v.vintage_day is not None and source_code == "ecb_rtd":
                known = KnownAt(end_of_day(v.vintage_day, RTD_TZ), "published", "bulletin_date")
            elif v.vintage_day is not None and source_code == "philly_rtdsm":
                eod = end_of_day(v.vintage_day, NEW_YORK)
                known = KnownAt(eod, "published", "vintage_month_end")
            elif v.vintage_day is not None and source_code in (
                "cleveland_nowcast",
                "atlanta_gdpnow",
            ):
                # a daily nowcast is known at the end of its day, New York (spec §7)
                eod = end_of_day(v.vintage_day, NEW_YORK)
                known = KnownAt(eod, "published", "date_end_of_day")
            elif v.vintage_day is not None and source_code == "philly_spf":
                # official News Release Date, no time stated: end of that day (spec §17 B2)
                eod = end_of_day(v.vintage_day, NEW_YORK)
                known = KnownAt(eod, "published", "release_calendar")
            elif v.vintage_day is not None:
                known = _time_of(
                    entry.release_id,
                    v.vintage_day,
                    rules,
                    calendar_days,
                    calendar,
                    tolerance_bdays,
                    match_window_days,
                    key,
                    findings,
                )
            elif (since is not None and v.period_start < since) or (
                since is None
                and tier == "B"
                and last_state is None
                and (
                    v.fetched_at == first_capture.get(key)
                    or _published_before(entry, v, rules, first_capture.get(key))
                    or _published_before(
                        entry, v, rules, v.fetched_at - timedelta(days=max_capture_lag_days)
                    )
                )
            ):
                # tier-C prefix (spec §6.2): history first seen in the provider series' first
                # capture (or dated before an explicit tier_b_since) is latest-only backfill
                tier = "C"
                known = KnownAt(v.fetched_at, "collected", "backfill_fetch")
            elif (
                last_state is None
                and entry.curve_id is not None
                and (rule_time := _observation_rule_time(entry.release_id, v, rules)) is not None
                and (v.window_start is None or rule_time.at > v.window_start)
            ):
                # a new curve point is known at its provider's publication rule for its
                # observation day (spec §17 B1), unless an earlier capture lacked it (late)
                known = rule_time
            else:
                # only a release between the previous capture of this provider series and this
                # one can explain the change; the first capture proves nothing earlier
                known = None
                if v.window_start is not None:
                    known = _capture_time(
                        entry.release_id, calendar, calendar_days, v.window_start, v.fetched_at
                    )
                if known is None:
                    known = KnownAt(v.fetched_at, "collected", "fetch_time")
                    if last_state is not None:
                        findings.append(
                            Finding("unscheduled_revision", key, f"{period} at {v.fetched_at}")
                        )
            fix = corrected.get((entry.series_id, v.vintage_day)) if corrected else None
            provider_time = None
            if fix is not None and fix.periods and period not in fix.periods:
                fix = None
            if fix is not None and known.at < fix.known_at:
                applied.add((entry.series_id, v.vintage_day))
                provider_time = known.at
                known = KnownAt(fix.known_at, "published", "corrected")
            if last_known is not None and known.at <= last_known:
                known = _later_than(v, entry.release_id, rules, source_code, last_known)
            last_state, last_known = state, known.at
            if known.at > now:
                findings.append(Finding("held_back_future", key, f"{period} at {known.at}"))
                break  # later versions of this period wait too
            rows.append(
                {
                    "valid_date": v.period_start,
                    "known_at": known.at,
                    "known_at_kind": known.kind,
                    "known_at_basis": known.basis,
                    "rule_version": rule_version,
                    "source_code": source_code,
                    "source_doc_id": None,
                    "provider_key": key,
                    "series_id": entry.series_id,
                    "period": period,
                    "frequency": v.frequency,
                    "value": v.value,
                    "status": v.status,
                    "pit_tier": tier,
                    "vintage_label": v.vintage_label,
                    "curve_id": v.curve_id if v.curve_id is not None else entry.curve_id,
                    "tenor_months": (
                        v.tenor_months if v.tenor_months is not None else entry.tenor_months
                    ),
                    "fetch_id": v.fetch_id,
                    "observed_at": v.observed_at,
                    "initial_backfill": (key, period, v.order) in backfill,
                    "known_at_provider": provider_time,
                    "date_correction_id": None if provider_time is None else fix.id,
                }
            )
    findings += _unmatched_corrections(corrected, applied, versions, catalog, source_code)
    rows.sort(key=lambda r: (r["provider_key"], r["valid_date"], r["known_at"]))
    table = pa.Table.from_pylist(rows, schema=MACRO_OBSERVATIONS.schema)
    if table.num_rows:
        table = conform(MACRO_OBSERVATIONS, table, now=now)
    return BuildResult(table, findings)


def _unmatched_corrections(
    corrected: Mapping[tuple[str, date], DateCorrection],
    applied: set[tuple[str, date]],
    versions: Mapping[tuple[str, str], list[_Version]],
    catalog: Catalog,
    source_code: str,
) -> list[Finding]:
    """Corrections that changed no row although the archive covers their day: the provider moved,
    dropped or emptied that vintage, or the entry is wrong. A series not archived, or not that
    far, is fine."""
    days: dict[str, set[date]] = defaultdict(set)
    for (key, _period), vs in versions.items():
        try:
            sid = catalog.provider_series(source_code, key).series_id
        except KeyError:
            continue
        days[sid] |= {v.vintage_day for v in vs if v.vintage_day is not None}
    return [
        Finding("date_correction_unmatched", sid, f"{c.id}: no row dated {day} to correct")
        for (sid, day), c in sorted(corrected.items())
        if (sid, day) not in applied and days[sid] and min(days[sid]) <= day <= max(days[sid])
    ]


def _published_before(
    entry: CatalogEntry, v: _Version, rules: Sequence[ReleaseRule], first: datetime | None
) -> bool:
    """A curve point published (by its rule) before the provider series' first capture is
    backfill even when it arrives in a later file (a multi-year Treasury backfill)."""
    if first is None or entry.curve_id is None or entry.release_id is None:
        return False
    provider, release = entry.release_id.split(".", 1)
    return release_known_at(provider, release, v.period_start, rules).at <= first


def _observation_rule_time(
    release_id: str | None, v: _Version, rules: Sequence[ReleaseRule]
) -> KnownAt | None:
    """Publication time of a market point under its release rule (keyed on the observation
    day), only when a rule exists and the time is not after the capture that saw the point."""
    if release_id is None:
        return None
    provider, release = release_id.split(".", 1)
    k = release_known_at(provider, release, v.period_start, rules)
    if k.basis != "release_rule" or k.at > v.fetched_at:
        return None
    return k


def _later_than(
    v: _Version,
    release_id: str | None,
    rules: Sequence[ReleaseRule],
    source_code: str,
    last_known: datetime,
) -> KnownAt:
    """A time for a version that would not come strictly after the previous one: its own
    vintage day's rule time, then that day's end, then its fetch time."""
    if v.vintage_day is not None:
        provider, release = (release_id or "none.none").split(".", 1)
        candidates = [
            release_known_at(provider, release, v.vintage_day, rules),
            release_known_at(source_code, "vintage", v.vintage_day, ()),
        ]
        # else the end of the day of the previous version, or of the following days
        zone = PROVIDER_TZ.get(source_code, DEFAULT_TZ)
        base = last_known.astimezone(ZoneInfo(zone)).date()
        candidates += [
            release_known_at(source_code, "vintage", base + timedelta(days=i), ()) for i in range(8)
        ]
        for k in candidates:
            if k.at > last_known:
                return k
    return KnownAt(
        max(v.fetched_at, last_known + timedelta(microseconds=1)), "collected", "fetch_time"
    )


def _capture_time(
    release_id: str | None,
    calendar: Mapping[tuple[str, date], datetime],
    calendar_days: Mapping[str, list[date]],
    after: datetime | None,
    upto: datetime,
) -> KnownAt | None:
    """Latest calendar release of ``release_id`` in (after, upto], or None."""
    if release_id is None:
        return None
    days = calendar_days.get(release_id, [])
    hi = bisect.bisect_right(days, upto.date())
    for day in reversed(days[:hi]):
        t, basis = calendar[(release_id, day)]
        if t <= upto and (after is None or t > after):
            return KnownAt(t, "published", basis)
        if after is not None and t <= after:
            break
    return None


def build_catalog_rows(
    catalog: Catalog,
    *,
    valid_from: date,
    known_at: datetime,
    rule_version: int,
    redistribution: Mapping[tuple[str, str], str] | None = None,
) -> pa.Table:
    """Rows of ``macro_series``: one per provider segment of every catalogue entry.

    ``redistribution`` per provider series comes from the provider's metadata (FRED notes); a
    series with none is ``open`` when its source declares redistribution, else ``restricted``.
    """
    redistribution = dict(redistribution or {})
    rows = []
    for e in catalog.entries.values():
        for s in e.segments:
            info = source_info(s.source_code)
            default = "open" if info.redistribution is True else "restricted"
            rows.append(
                {
                    "valid_date": valid_from,
                    "known_at": known_at,
                    "known_at_kind": "collected",
                    "known_at_basis": "fetch_time",
                    "rule_version": rule_version,
                    "source_code": s.source_code,
                    "source_doc_id": None,
                    "provider_key": s.provider_key,
                    "series_id": e.series_id,
                    "title": e.title,
                    "area": e.area,
                    "concept": e.concept,
                    "unit": e.unit,
                    "scale": e.scale,
                    "frequency": e.frequency,
                    "seasonal_adjustment": e.seasonal_adjustment,
                    "transform_code": e.transform_code,
                    "pit_tier": e.pit_tier,
                    "tier_b_since": e.tier_b_since,
                    "release_id": e.release_id,
                    "redistribution": redistribution.get((s.source_code, s.provider_key), default),
                    "terms_url": info.terms_url or None,
                    "segment_from": s.vintage_from,
                    "segment_to": s.vintage_to,
                    "headline_transform": e.headline_transform,
                    "surprise_methods": ",".join(e.surprise_methods) or None,
                    "revision_risk": e.revision_risk,
                    "history_source": e.history_source,
                    "first_release_source": e.first_release_source,
                }
            )
    rows.sort(key=lambda r: (r["source_code"], r["provider_key"]))
    return conform(MACRO_SERIES, pa.Table.from_pylist(rows, schema=MACRO_SERIES.schema))


CALENDAR_SOURCES = ("bls_calendar", "bea_calendar", "eurostat_calendar")
DATE_ONLY_CALENDARS = frozenset({"eurostat_calendar"})
UNSTATED_PERIOD = "unstated"


def build_releases(
    archive: RawArchive,
    rules: Sequence[ReleaseRule],
    adapters: Mapping[str, Adapter],
    *,
    source_code: str,
    rule_version: int,
    now: datetime | None = None,
    lenient: bool = False,
) -> BuildResult:
    """Rows of ``macro_releases`` from archived calendar captures (plan Task 16).

    An unreadable capture superseded by a later readable one of the same file is reported
    (``superseded_bad_payload``); the newest one failing fails the build. ``lenient=True`` skips
    every unreadable capture (used to date observations, so one bad capture never re-dates
    rows already built).

    One fact per scheduled event, keyed by ``(source_code, release_id, valid_date, round)`` with
    ``valid_date`` = the scheduled day (calendars often do not state the reference period; it is
    in ``reference_period`` when they do, else ``unstated``). The rows never depend on the
    catalogue: a series added to a release must not change what is published. A capture before the
    event gives a row known at the capture (``collected``, ``fetch_time``), ``released_at`` null
    and ``scheduled_at`` set: nobody reads a scheduled release as released. A capture after it
    gives the row with ``released_at`` (known at that time: ``release_calendar`` when the calendar
    states the time, else the release rule). A moved event is a new day, so a new row; a changed
    time is a new version of the same row. Only changes are emitted.
    """
    from macro_data.contracts import MACRO_RELEASES

    now = (now or datetime.now(UTC)).astimezone(UTC)
    adapter = adapters[source_code]
    findings: list[Finding] = []
    last_state: dict[tuple, tuple[datetime, bool]] = {}
    last_fetch: dict[tuple, datetime] = {}
    rows = []
    captures = sorted(
        archive.iter(source_code, kind="calendar"), key=lambda x: (x[1].fetched_at, x[0])
    )
    for _ref, r in captures:
        try:
            table = adapter.parse(r)
        except ParseError as exc:
            later_good = any(
                x[1].request_key == r.request_key
                and x[1].fetched_at > r.fetched_at
                and _parses(adapter, x[1])
                for x in captures
            )
            if lenient or later_good:
                findings.append(Finding("superseded_bad_payload", r.request_key, str(exc)))
                continue
            raise
        if table.num_rows == 0:
            # events but none of our releases: a title change would silently stop the calendar
            findings.append(
                Finding("calendar_no_mapped_event", r.request_key, r.fetched_at.isoformat())
            )
        for ev in table.to_pylist():
            provider, release = ev["release_id"].split(".", 1)
            if ev["scheduled_at"] is not None:
                when = KnownAt(ev["scheduled_at"], "published", "release_calendar")
            else:
                when = release_known_at(provider, release, ev["scheduled_day"], rules)
            key = (ev["release_id"], ev["scheduled_day"], ev["round"])
            released = when.at <= r.fetched_at
            state = (when.at, released)
            prev = last_state.get(key)
            prev_fetch = last_fetch.get(key)
            last_fetch[key] = r.fetched_at
            if prev == state:
                continue
            last_state[key] = state
            if released:
                known = when
                # a time stated after an earlier capture saw the event (rescheduled earlier):
                # never date it before that capture
                if prev_fetch is not None and known.at <= prev_fetch:
                    known = KnownAt(r.fetched_at, "collected", "fetch_time")
            else:
                known = KnownAt(r.fetched_at, "collected", "fetch_time")
            if known.at > now:
                continue
            rows.append(
                {
                    "valid_date": ev["scheduled_day"],
                    "known_at": known.at,
                    "known_at_kind": known.kind,
                    "known_at_basis": known.basis,
                    "rule_version": rule_version,
                    "source_code": source_code,
                    "source_doc_id": None,
                    "release_id": ev["release_id"],
                    "release_name": ev["release_name"],
                    "reference_period": ev["reference_period"] or UNSTATED_PERIOD,
                    "round": ev["round"],
                    "scheduled_at": when.at,
                    "released_at": when.at if released else None,
                }
            )
    rows.sort(key=lambda x: (x["release_id"], x["valid_date"], x["round"], x["known_at"]))
    table = pa.Table.from_pylist(rows, schema=MACRO_RELEASES.schema)
    if table.num_rows:
        table = conform(MACRO_RELEASES, table, now=now)
    return BuildResult(table, findings)


def _parses(adapter: Adapter, r: FetchResult) -> bool:
    try:
        adapter.parse(r)
    except ParseError:
        return False
    return True


def calendar_times(releases: pa.Table) -> dict[tuple[str, date], tuple[datetime, str]]:
    """``{(release_id, day): (time, basis)}`` for ``build_observations``, from **schedules
    captured before the event only** (the last such capture wins). A calendar captured after a
    release never changes how that release dates observations already built, so reruns stay
    identical whatever day calendars are captured. ``basis`` is ``release_calendar`` when the
    calendar states the time, ``release_rule`` for a date-only calendar (Eurostat)."""
    out: dict[tuple[str, date], tuple[datetime, str]] = {}
    rows = sorted(releases.to_pylist(), key=lambda r: r["known_at"])
    for r in rows:
        if r["released_at"] is None and r["scheduled_at"] is not None:
            if r["known_at"] < r["scheduled_at"]:
                basis = (
                    "release_rule"
                    if r["source_code"] in DATE_ONLY_CALENDARS
                    else ("release_calendar")
                )
                out[(r["release_id"], r["valid_date"])] = (r["scheduled_at"], basis)
    return out
