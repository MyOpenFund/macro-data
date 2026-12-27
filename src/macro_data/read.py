"""Point-in-time read helpers (spec §6.1–6.2, §10, §17; plan Task 11). Public surface: see
``docs/PUBLIC_API.md``.

Every read of values goes through open-data-store's ``Store.read_asof`` with ``as_of`` (bound
parameters, never SQL built from caller input), so no helper returns an observation, release or
surprise whose ``known_at`` is after ``as_of``. Macro rules on top of it:

- **Metadata is system knowledge, read latest (spec §17 B3).** The catalogue (``macro_series``)
  and the current ``rule_version`` per provider series are read as currently known, also for
  reads of the past: catalogue rows carry their sync time, and a later rule version corrects how
  ``known_at`` was derived without revealing any value. Every result says so in its schema
  metadata (``metadata_basis = latest``).
- **Rule version.** Only rows of the highest ``rule_version`` the catalogue lists for a provider
  series are read. When none of them is published yet (a rule bump between ``catalog sync`` and
  ``publish``), the provider series reads as empty with a ``RuleVersionNotPublished`` warning:
  never an older rule's rows.
- **Segments.** A series is served by dated provider segments (by vintage date, the latest
  catalogue sync's segments): ``series_asof`` reads the provider whose segment covers the
  ``as_of`` date; ``first_release`` and ``vintage_matrix`` keep each version from the provider whose
  segment covers that version's date. Vintage dates are ``known_at`` in the provider's zone.
  Providers are never merged; where a neighbouring provider has values for the same periods,
  they are compared and a ``SegmentDivergence`` warning is raised beyond the tolerance.
- **First releases (spec §17 S2, S5).** ``first_release`` prefers the entry's
  ``first_release_source`` (e.g. Eurostat news releases for flashes) when it has the period, and
  excludes ``initial_backfill`` rows (history carried by a series' first vintage, added by a later
  one, or in its first FRED-MD/QD file: ``build._initial_backfill``).
- **Tiers.** Tier-C rows are excluded unless ``allow_tier_c=True``; then, for periods with no row
  known at ``as_of``, the earliest captured value is returned, labelled ``C``, with a
  ``TierCWarning``. Never for confirmatory backtests. A result that lacks periods held only as
  tier C says how many with a ``TierCWithheldWarning``.
- **Corrected dates.** A vintage its provider dated before publication carries the corrected
  ``known_at``; the row names the correction and a ``DateCorrectedWarning`` counts such rows.
- **Withdrawn values.** A period whose latest version at ``as_of`` is withdrawn is absent from
  ``series_asof``.
"""

from __future__ import annotations

import warnings
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from statistics import median
from zoneinfo import ZoneInfo

import pyarrow as pa

from macro_data.contracts import (
    MACRO_OBSERVATIONS,
    MACRO_RELEASES,
    MACRO_SERIES,
    MACRO_SURPRISES,
)
from macro_data.corrections import load_corrections
from macro_data.timing import DEFAULT_TZ, PROVIDER_TZ
from macro_data.vocab import ESTIMATED_BASES, KNOWN_AT_BASES

__all__ = [
    "DateCorrectedWarning",
    "FirstReleaseSourceMissingWarning",
    "FirstReleaseWithheldWarning",
    "ReadFinding",
    "RuleVersionNotPublished",
    "SegmentDivergence",
    "TierCWarning",
    "TierCWithheldWarning",
    "calendar_coverage",
    "catalog",
    "collect_findings",
    "date_corrections",
    "first_release",
    "holds",
    "known_at_kind_effective",
    "releases",
    "series_asof",
    "surprises",
    "vintage_matrix",
]

DIVERGENCE_TOLERANCE = 0.005  # median relative difference over common periods
METADATA_BASIS = {b"metadata_basis": b"latest"}

_SCHEMA = pa.schema(
    [
        ("period", pa.string()),
        ("period_start", pa.date32()),
        ("value", pa.float64()),
        ("status", pa.string()),
        ("known_at", pa.timestamp("us", tz="UTC")),
        ("known_at_basis", pa.string()),
        ("pit_tier", pa.string()),
        ("source_code", pa.string()),
        ("initial_backfill", pa.bool_()),
        ("observed_at", pa.timestamp("us", tz="UTC")),
        ("known_at_provider", pa.timestamp("us", tz="UTC")),
        ("date_correction_id", pa.string()),
    ],
    metadata=METADATA_BASIS,
)


_CORRECTIONS_SCHEMA = pa.schema(
    [
        ("series_id", pa.string()),
        ("source_code", pa.string()),
        ("vintage_day", pa.date32()),
        ("periods", pa.string()),  # comma-separated labels; null: every period of the vintage
        ("known_at", pa.timestamp("us", tz="UTC")),
        ("certainty", pa.string()),
        ("reason", pa.string()),
        ("evidence_url", pa.string()),
        ("date_correction_id", pa.string()),
    ]
)


class SegmentDivergence(UserWarning):
    """Two providers of one series disagree on common periods (units, scale, rounding)."""


class RuleVersionNotPublished(UserWarning):
    """The catalogue's rule version has no published rows yet for a provider series."""


class TierCWarning(UserWarning):
    """The result holds tier-C values: latest-only history, not point-in-time."""


class TierCWithheldWarning(UserWarning):
    """The result lacks periods the store holds only as tier C (latest-only history)."""


class DateCorrectedWarning(UserWarning):
    """The result holds rows whose provider date was too early and was corrected."""


class FirstReleaseWithheldWarning(UserWarning):
    """The result lacks first releases of periods that a provider first showed before its own
    segment starts: its later values are revisions, and the true first print is not used."""


class FirstReleaseSourceMissingWarning(UserWarning):
    """The store has no value of the source that gives the series' first releases: those returned
    are the first ones of its revision source."""


@dataclass(frozen=True)
class ReadFinding:
    """Something a read wants said with its result (one of the warnings above)."""

    code: str
    detail: str


FINDING_CODES: dict[type[Warning], str] = {
    TierCWarning: "tier_c",
    TierCWithheldWarning: "tier_c_withheld",
    DateCorrectedWarning: "date_corrected",
    FirstReleaseWithheldWarning: "first_release_withheld",
    FirstReleaseSourceMissingWarning: "first_release_source_missing",
    SegmentDivergence: "segment_divergence",
    RuleVersionNotPublished: "rule_version_not_published",
}
_collector: ContextVar[list[ReadFinding] | None] = ContextVar("macro_data_findings", default=None)


@contextmanager
def collect_findings() -> Iterator[list[ReadFinding]]:
    """Inside, the reads of this thread (or task) append what they have to say to the yielded list
    instead of warning. Safe with threads, where ``warnings.catch_warnings`` is not: it swaps a
    process-wide filter, so a withheld period could go unsaid."""
    found: list[ReadFinding] = []
    token = _collector.set(found)
    try:
        yield found
    finally:
        _collector.reset(token)


def _say(message: str, category: type[Warning], stacklevel: int) -> None:
    found = _collector.get()
    if found is None:
        warnings.warn(message, category, stacklevel=stacklevel + 1)
    else:
        found.append(ReadFinding(FINDING_CODES[category], message))


def known_at_kind_effective(basis: str) -> str:
    """The spec's three-way kind for a ``known_at_basis``: ``published`` (official time),
    ``estimated`` (rule-based time) or ``collected`` (our capture time) (spec §17 S7)."""
    if basis not in KNOWN_AT_BASES:
        raise ValueError(f"unknown known_at_basis {basis!r}")
    if basis in ESTIMATED_BASES:
        return "estimated"
    if basis in ("fetch_time", "backfill_fetch"):
        return "collected"
    return "published"


def _aware(t: datetime | None, what: str) -> datetime:
    if t is None:
        return datetime.now(UTC)
    if t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware")
    return t.astimezone(UTC)


def _segments(store, series_id: str) -> list[dict]:
    """Segments of the latest catalogue sync, each with the highest rule_version ever listed."""
    rows = store.read_asof(
        MACRO_SERIES.table_name, datetime.now(UTC), filters={"series_id": series_id}
    ).to_pylist()
    if not rows:
        raise KeyError(f"unknown series_id {series_id!r} (not in macro_series)")
    latest_sync = max(r["valid_date"] for r in rows)
    top_rule: dict[tuple[str, str], int] = {}
    for r in rows:
        k = (r["source_code"], r["provider_key"])
        top_rule[k] = max(top_rule.get(k, 0), r["rule_version"])
    current = [dict(r) for r in rows if r["valid_date"] == latest_sync]
    for r in current:
        r["rule_version"] = top_rule[(r["source_code"], r["provider_key"])]
        r["first_release_only"] = r["source_code"] == r.get("first_release_source")
    current.sort(key=lambda r: r["segment_from"] or date.min)
    return current


def _covers(seg: dict, day: date) -> bool:
    return (seg["segment_from"] is None or seg["segment_from"] <= day) and (
        seg["segment_to"] is None or day <= seg["segment_to"]
    )


def _local_day(source_code: str, t: datetime) -> date:
    return t.astimezone(ZoneInfo(PROVIDER_TZ.get(source_code, DEFAULT_TZ))).date()


def _day(r: dict) -> date:
    """A version's vintage date: its known_at in the provider's zone (an end-of-day time in
    Chicago or New York falls on the next UTC day)."""
    return _local_day(r["source_code"], r["known_at"])


def _versions(store, seg: dict, as_of: datetime) -> list[dict]:
    """Every version of one provider series known at as_of, catalogue rule version only."""
    filters = {
        "source_code": seg["source_code"],
        "provider_key": seg["provider_key"],
        "rule_version": seg["rule_version"],
    }
    rows = store.read_asof(
        MACRO_OBSERVATIONS.table_name, as_of, filters=filters, vintages=True
    ).to_pylist()
    if not rows:
        any_rule = {k: v for k, v in filters.items() if k != "rule_version"}
        current = store.read_asof(
            MACRO_OBSERVATIONS.table_name, datetime.now(UTC), filters=filters, limit=1
        )
        older = store.read_asof(
            MACRO_OBSERVATIONS.table_name, datetime.now(UTC), filters=any_rule, limit=1
        )
        # warn only when older rule versions exist but the catalogue's has no row yet (a
        # provider series never fetched is simply empty)
        if current.num_rows == 0 and older.num_rows > 0:
            _say(
                f"{seg['source_code']}:{seg['provider_key']}: rule_version {seg['rule_version']}"
                " has no published rows; nothing read",
                RuleVersionNotPublished,
                stacklevel=4,
            )
    return rows


def _latest(rows: list[dict]) -> dict[date, dict]:
    out: dict[date, dict] = {}
    for r in sorted(rows, key=lambda r: r["known_at"]):
        out[r["valid_date"]] = r
    return out


def _warn_withheld(
    series_id: str, periods: set[date], why: str, category: type[Warning] = TierCWithheldWarning
) -> None:
    """Say how many periods a read left out (by default: because only tier-C rows hold them)."""
    if periods:
        n = len(periods)
        _say(
            f"{series_id}: {n} period{'s' if n > 1 else ''} withheld, {why}",
            category,
            stacklevel=3,
        )


def _warn_corrected(series_id: str, rows: list[dict]) -> None:
    n = sum(r["date_correction_id"] is not None for r in rows)
    if n:
        _say(
            f"{series_id}: {n} value{'s' if n > 1 else ''} with a corrected date (the provider's "
            "was too early); see date_correction_id, read.date_corrections() and "
            "docs/DATA_ISSUES.md",
            DateCorrectedWarning,
            stacklevel=3,
        )


def date_corrections(series_id: str | None = None) -> pa.Table:
    """The documented date corrections, of one series or of all: one row per entry and series,
    with the provider's vintage day, the corrected time, the reason and the evidence."""
    rows = [
        {
            "series_id": sid,
            "source_code": c.source_code,
            "vintage_day": c.vintage_day,
            "periods": ",".join(c.periods) or None,
            "known_at": c.known_at,
            "certainty": c.certainty,
            "reason": c.reason,
            "evidence_url": c.evidence_url,
            "date_correction_id": c.id,
        }
        for c in load_corrections()
        for sid in c.series_ids
        if series_id is None or sid == series_id
    ]
    rows.sort(key=lambda r: (r["series_id"], r["vintage_day"]))
    return pa.Table.from_pylist(rows, schema=_CORRECTIONS_SCHEMA)


def _tier_c_periods(store, seg: dict, until: date) -> set[date]:
    """Periods started by ``until`` that a provider series holds as tier C, whenever captured (a
    capture is made after the history it carries), a withdrawn capture excepted; no value is
    read."""
    t = store.read_asof(
        MACRO_OBSERVATIONS.table_name,
        datetime.now(UTC),
        filters={
            "source_code": seg["source_code"],
            "provider_key": seg["provider_key"],
            "rule_version": seg["rule_version"],
            "pit_tier": "C",
        },
        columns=["valid_date", "known_at", "status"],
        vintages=True,
    )
    return {d for d, r in _first_captures(t.to_pylist()).items() if d <= until}


def _first_captures(rows: list[dict]) -> dict[date, dict]:
    """The earliest tier-C capture of each period; none for one captured as withdrawn."""
    first: dict[date, dict] = {}
    for r in sorted(rows, key=lambda r: r["known_at"]):
        first.setdefault(r["valid_date"], r)
    return {d: r for d, r in first.items() if r["status"] != "withdrawn"}


def _table(rows: list[dict]) -> pa.Table:
    rows = sorted(rows, key=lambda r: r["valid_date"])
    return pa.Table.from_pylist(
        [
            {
                "period": r["period"],
                "period_start": r["valid_date"],
                "value": r["value"],
                "status": r["status"],
                "known_at": r["known_at"],
                "known_at_basis": r["known_at_basis"],
                "pit_tier": r["pit_tier"],
                "source_code": r["source_code"],
                "initial_backfill": r["initial_backfill"],
                "observed_at": r["observed_at"],
                "known_at_provider": r["known_at_provider"],
                "date_correction_id": r["date_correction_id"],
            }
            for r in rows
        ],
        schema=_SCHEMA,
    )


def _check_divergence(
    chosen: dict[date, dict], other: dict[date, dict], names: tuple[str, str], tolerance: float
) -> None:
    diffs = []
    for d, a in chosen.items():
        b = other.get(d)
        if b is None or a["value"] is None or b["value"] is None:
            continue
        scale = max(abs(a["value"]), abs(b["value"]), 1e-12)
        diffs.append(abs(a["value"] - b["value"]) / scale)
    if diffs and median(diffs) > tolerance:
        _say(
            f"segment_divergence: {names[0]} vs {names[1]} differ on {len(diffs)} common periods "
            f"(median relative difference {median(diffs):.4f}); providers are never merged",
            SegmentDivergence,
            stacklevel=3,
        )


def series_asof(
    store,
    series_id: str,
    as_of: datetime,
    *,
    allow_tier_c: bool = False,
    divergence_tolerance: float = DIVERGENCE_TOLERANCE,
) -> pa.Table:
    """The series as it was known at ``as_of``: one row per period, latest version then."""
    as_of = _aware(as_of, "as_of")
    segs = [s for s in _segments(store, series_id) if not s["first_release_only"]]
    covering = [s for s in segs if _covers(s, _local_day(s["source_code"], as_of))]
    if not covering:
        return _table([])
    seg = covering[0]
    versions = _versions(store, seg, as_of)
    latest = _latest([r for r in versions if r["pit_tier"] != "C"])
    for other in segs:
        if other is seg:
            continue
        theirs = _latest([r for r in _versions(store, other, as_of) if r["pit_tier"] != "C"])
        names = (
            f"{seg['source_code']}:{seg['provider_key']}",
            f"{other['source_code']}:{other['provider_key']}",
        )
        _check_divergence(latest, theirs, names, divergence_tolerance)
    rows = [r for r in latest.values() if r["status"] != "withdrawn"]
    if allow_tier_c:
        later_c = [r for r in _versions(store, seg, datetime.now(UTC)) if r["pit_tier"] == "C"]
        extra = [r for d, r in _first_captures(later_c).items() if d not in latest]
        if extra:
            _say(
                f"{series_id}: {len(extra)} tier-C values (latest-only history, earliest capture) "
                "returned because allow_tier_c=True; not point-in-time",
                TierCWarning,
                stacklevel=2,
            )
            rows += extra
    else:
        held = _tier_c_periods(store, seg, _local_day(seg["source_code"], as_of))
        _warn_withheld(
            series_id,
            held - set(latest),
            f"held only as tier C (latest-only history) by {seg['source_code']}:"
            f"{seg['provider_key']}; allow_tier_c=True returns them, not point-in-time",
        )
    _warn_corrected(series_id, rows)
    return _table(rows)


def _by_segment(
    store, series_id: str, as_of: datetime, *, captures: bool = False, outside: bool = False
) -> tuple[list[dict], list[dict]]:
    """(revision versions, first-release-source versions) known at as_of; a revision version is
    kept only from the provider whose segment covers its vintage date. Tier-C rows are left out;
    ``captures=True`` keeps them, also those captured outside the segment. ``outside=True`` also
    keeps the revision versions dated before their segment starts, marked ``_outside`` (they only
    tell ``_first_per_period`` that the provider showed the period before); a version dated after
    its segment ends stays out."""
    revision, first_source = [], []
    for seg in _segments(store, series_id):
        for r in _versions(store, seg, as_of):
            if r["pit_tier"] == "C":
                if captures:
                    (first_source if seg["first_release_only"] else revision).append(r)
                continue
            if seg["first_release_only"]:
                first_source.append(r)
            elif _covers(seg, _day(r)):
                revision.append(r)
            elif outside and seg["segment_from"] is not None and _day(r) < seg["segment_from"]:
                revision.append({**r, "_outside": True})
    return revision, first_source


def _first_per_period(rows: list[dict]) -> dict[date, dict]:
    """The earliest published version of each period. A period whose earliest version is
    ``initial_backfill``, or that its provider series first showed in a tier-C capture or in a
    version dated before its segment starts (``_outside``, rule 6 of 2026-12-23), has no first
    release from this source: its later versions are revisions, never a first print."""
    first: dict[date, dict] = {}
    seen: set[date] = set()
    captured: set[tuple[str, str, date]] = set()
    for r in sorted(rows, key=lambda r: r["known_at"]):
        d = r["valid_date"]
        series_period = (r["source_code"], r["provider_key"], d)
        if d in seen or r["status"] == "withdrawn":
            continue
        if r["pit_tier"] == "C" or r.get("_outside"):
            captured.add(series_period)
            continue
        seen.add(d)
        if not r["initial_backfill"] and series_period not in captured:
            first[d] = r
    return first


def first_release(store, series_id: str, *, as_of: datetime | None = None) -> pa.Table:
    """The first published value of every period (flash when there is one), known at as_of.

    The entry's first-release source wins where it has the period, unless the revision source
    printed it earlier; a period first seen as ``initial_backfill``, in a tier-C capture or in a
    version its provider dated before its own segment starts has no first release from that source
    (``TierCWithheldWarning`` counts the captures, ``FirstReleaseWithheldWarning`` the last)."""
    first, withheld, outside, backfilled = _first_releases_withheld(store, series_id, as_of)
    own = [s for s in _segments(store, series_id) if s["first_release_only"]]
    if own and not any(_holds_segment(store, s) for s in own):
        _say(
            f"{series_id}: the store has nothing from {own[0]['source_code']}, which gives its "
            "first published values; these are the first ones of its revision source",
            FirstReleaseSourceMissingWarning,
            2,
        )
    said = _collector.get()
    if backfilled and said is not None:  # most series have some: told to who asks, never warned
        n = len(backfilled)
        said.append(
            ReadFinding(
                "first_release_unknown",
                f"{series_id}: {n} older period{'s' if n > 1 else ''} left out, already in the "
                "first version the source gives: their first published value is unknown",
            )
        )
    _warn_withheld(
        series_id,
        withheld,
        "first seen in a tier-C capture (latest-only history): their first release is unknown",
    )
    _warn_withheld(
        series_id,
        outside,
        "first shown by a provider before its segment starts: its later values are revisions, "
        "not counted as a first release",
        FirstReleaseWithheldWarning,
    )
    _warn_corrected(series_id, list(first.values()))
    return _table(list(first.values()))


def _first_releases(
    store, series_id: str, as_of: datetime | None = None
) -> tuple[dict[date, dict], set[date]]:
    """(first release per period, periods without one because of a tier-C capture), known at
    as_of. A period also carried as ``initial_backfill`` has none whatever the captures."""
    first, captured, *_ = _first_releases_withheld(store, series_id, as_of)
    return first, captured


def _first_releases_withheld(
    store, series_id: str, as_of: datetime | None = None
) -> tuple[dict[date, dict], set[date], set[date], set[date]]:
    """``_first_releases``, the periods without one because their revision provider showed them
    before its segment starts (none of these is also counted as captured), and those without one
    because they were already in a first vintage (``initial_backfill``)."""
    as_of = _aware(as_of, "as_of")
    revision, first_source = _by_segment(store, series_id, as_of, captures=True, outside=True)
    first = _first_per_period(revision)
    for d, r in _first_per_period(first_source).items():
        # the first-release source wins unless the revision source printed the period earlier
        if d not in first or r["known_at"] <= first[d]["known_at"]:
            first[d] = r
    rows = [*revision, *first_source]
    captured = set(_first_captures([r for r in rows if r["pit_tier"] == "C"]))
    backfilled = {r["valid_date"] for r in rows if r["initial_backfill"]}
    captured -= set(first) | backfilled
    outside = {
        r["valid_date"] for r in revision if r.get("_outside") and r["status"] != "withdrawn"
    }
    return first, captured, outside - set(first) - backfilled - captured, backfilled - set(first)


def holds(store, series_id: str, view: str = "asof", *, method: str | None = None) -> bool:
    """Whether the store can answer for ``view`` of a series, whenever known: then an empty read is
    an answer; without it (a series only listed in the catalogue, or partly loaded) it is not.

    ``asof``: any value, of any tier. ``first_release``: also a value of its first-release source
    when it has one (without the Eurostat flash, the ECB's first value would pass for the first
    one published). ``surprises``: a surprise (of ``method`` when given)."""
    now = datetime.now(UTC)
    if view == "surprises":
        if not store.is_published(MACRO_SURPRISES.table_name):
            return False
        filters = {"series_id": series_id} | ({"method": method} if method else {})
        return (
            store.read_asof(MACRO_SURPRISES.table_name, now, filters=filters, limit=1).num_rows > 0
        )
    if view not in ("asof", "first_release"):
        raise ValueError(f"view must be asof, first_release or surprises, got {view!r}")
    if not store.is_published(MACRO_OBSERVATIONS.table_name):
        return False
    segments = _segments(store, series_id)
    if view == "first_release":
        own = [s for s in segments if s["first_release_only"]]
        segments = own or segments
    return any(_holds_segment(store, s) for s in segments)


def _holds_segment(store, seg: dict) -> bool:
    filters = {k: seg[k] for k in ("source_code", "provider_key")}
    return (
        store.read_asof(
            MACRO_OBSERVATIONS.table_name, datetime.now(UTC), filters=filters, limit=1
        ).num_rows
        > 0
    )


def vintage_matrix(
    store, series_id: str, start: date, end: date, *, as_of: datetime | None = None
) -> pa.Table:
    """Periods × vintages: column ``period``, then one column per vintage date in [start, end]
    (ISO date, provider zone), holding each period's value as known after that day's last
    change. A null cell: not published (or withdrawn) in that vintage."""
    as_of = _aware(as_of, "as_of")
    everything, _ = _by_segment(store, series_id, as_of, captures=True)
    rows = [r for r in everything if r["pit_tier"] != "C"]
    _warn_withheld(
        series_id,
        set(_first_captures([r for r in everything if r["pit_tier"] == "C"]))
        - {r["valid_date"] for r in rows},
        "held only as tier C (latest-only history): no vintage of them is known",
    )
    _warn_corrected(series_id, [r for r in rows if start <= _day(r) <= end])
    stamps: dict[date, datetime] = {}
    for r in rows:
        d = _day(r)
        if start <= d <= end:
            stamps[d] = max(stamps.get(d, r["known_at"]), r["known_at"])
    per_period: dict[date, list[dict]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: r["known_at"]):
        per_period[r["valid_date"]].append(r)
    periods = sorted(per_period)
    cols: dict[str, list] = {"period": [per_period[p][0]["period"] for p in periods]}
    for d in sorted(stamps):
        t = stamps[d]
        col = []
        for p in periods:
            seen = [r for r in per_period[p] if r["known_at"] <= t]
            last = seen[-1] if seen else None
            col.append(None if last is None or last["status"] == "withdrawn" else last["value"])
        cols[d.isoformat()] = col
    fields = [("period", pa.string())] + [(k, pa.float64()) for k in cols if k != "period"]
    return pa.table(cols, schema=pa.schema(fields, metadata=METADATA_BASIS))


def _event_columns(t: pa.Table, as_of: datetime) -> pa.Table:
    """``t`` (``macro_releases`` rows) plus ``event_status`` and ``time_basis``."""
    from macro_data.build import DATE_ONLY_CALENDARS

    status, basis = [], []
    for r in t.to_pylist():
        if r["released_at"] is not None:
            status.append("released")
        elif r["scheduled_at"] is not None and r["scheduled_at"] > as_of:
            status.append("scheduled")
        else:  # its time has passed and no capture saw it released: moved, or not read since
            status.append("unconfirmed")
        basis.append("rule" if r["source_code"] in DATE_ONLY_CALENDARS else "calendar")
    return t.append_column("event_status", pa.array(status, pa.string())).append_column(
        "time_basis", pa.array(basis, pa.string())
    )


def releases(
    store,
    start: date,
    end: date,
    *,
    source_code: str | None = None,
    release_id: str | None = None,
    as_of: datetime | None = None,
) -> pa.Table:
    """Release events scheduled on a day of ``[start, end]`` (``valid_date``), as known at as_of,
    of the highest rule version published. Added to the ``macro_releases`` columns:
    ``event_status`` (``released``; ``scheduled``; ``unconfirmed``: its time has passed and no
    later capture saw it released) and ``time_basis`` (``calendar``, or ``rule`` when the calendar
    gives a day only). A release moved to another day keeps a row on its first day: the store
    records what a calendar said, not that it stopped saying it."""
    as_of = _aware(as_of, "as_of")
    empty = MACRO_RELEASES.schema.empty_table().replace_schema_metadata(METADATA_BASIS)
    if not store.is_published(MACRO_RELEASES.table_name):
        return _event_columns(empty, as_of)
    filters = {}
    if source_code:
        filters["source_code"] = source_code
    if release_id:
        filters["release_id"] = release_id
    t = store.read_asof(MACRO_RELEASES.table_name, as_of, filters=filters or None)
    rules = store.read_asof(
        MACRO_RELEASES.table_name,
        datetime.now(UTC),
        filters=filters or None,
        columns=["source_code", "rule_version"],
    )
    top: dict[str, int] = {}
    for r in rules.to_pylist():
        top[r["source_code"]] = max(top.get(r["source_code"], 0), r["rule_version"])
    rows = [
        r
        for r in t.to_pylist()
        if start <= r["valid_date"] <= end and r["rule_version"] == top[r["source_code"]]
    ]
    rows.sort(key=lambda r: (r["valid_date"], r["release_id"], r["round"]))
    out = pa.Table.from_pylist(rows, schema=t.schema)
    out = out.replace_schema_metadata({**(t.schema.metadata or {}), **METADATA_BASIS})
    return _event_columns(out, as_of)


_COVERAGE_SCHEMA = pa.schema(
    [
        ("source_code", pa.string()),
        ("release_ids", pa.list_(pa.string())),
        ("first_day", pa.date32()),
        ("last_day", pa.date32()),
        ("captured_at", pa.timestamp("us", tz="UTC")),
    ]
)


def _coverage(rows: list[dict], captured: dict[str, datetime]) -> pa.Table:
    out = []
    for code in sorted({r["source_code"] for r in rows}):
        mine = [r for r in rows if r["source_code"] == code]
        days = [r["valid_date"] for r in mine]
        out.append(
            {
                "source_code": code,
                "release_ids": sorted({r["release_id"] for r in mine}),
                "first_day": min(days),
                "last_day": max(days),
                "captured_at": captured.get(code),
            }
        )
    return pa.Table.from_pylist(out, schema=_COVERAGE_SCHEMA)


def calendar_coverage(store, *, as_of: datetime | None = None) -> pa.Table:
    """What the release calendars of the store cover at as_of, one row per calendar: its releases,
    the first and last day it lists, and when it was last read. A release that is not listed here
    is unknown, not absent."""
    from macro_data.contracts import MACRO_FETCH_LOG

    as_of = _aware(as_of, "as_of")
    if not store.is_published(MACRO_RELEASES.table_name):
        return _coverage([], {})
    rows = store.read_asof(
        MACRO_RELEASES.table_name, as_of, columns=["source_code", "release_id", "valid_date"]
    ).to_pylist()
    captured: dict[str, datetime] = {}
    codes = sorted({r["source_code"] for r in rows})
    if codes and store.is_published(MACRO_FETCH_LOG.table_name):
        log = store.read_asof(
            MACRO_FETCH_LOG.table_name,
            as_of,
            filters={"source_code": codes},
            columns=["source_code", "known_at", "status"],
        )
        for r in log.to_pylist():
            if r["status"] == "ok":
                have = captured.get(r["source_code"])
                captured[r["source_code"]] = max(have or r["known_at"], r["known_at"])
    return _coverage(rows, captured)


def catalog(store, *, as_of: datetime | None = None, **filters) -> pa.Table:
    """``macro_series`` rows as known at as_of (default now: the catalogue is system knowledge,
    read latest by the other helpers); ``filters`` = column=value."""
    t = store.read_asof(MACRO_SERIES.table_name, _aware(as_of, "as_of"), filters=filters or None)
    return t.replace_schema_metadata({**(t.schema.metadata or {}), **METADATA_BASIS})


def surprises(
    store,
    *,
    series_id: str | None = None,
    release_id: str | None = None,
    method: str,
    as_of: datetime,
    latest_method_version: bool = False,
) -> pa.Table:
    """Macro surprises known at as_of: one row per series, reference period, method and
    version, of the highest rule version published (metadata read latest, like the catalogue).
    ``latest_method_version``: only the rows of the newest version of the method in the store.
    ``series_id`` / ``release_id`` narrow the result (bound parameters)."""
    as_of = _aware(as_of, "as_of")
    if not store.is_published(MACRO_SURPRISES.table_name):
        return MACRO_SURPRISES.schema.empty_table().replace_schema_metadata(METADATA_BASIS)
    filters: dict = {"method": method}
    if series_id is not None:
        filters["series_id"] = series_id
    if release_id is not None:
        filters["release_id"] = release_id
    versions = store.read_asof(
        MACRO_SURPRISES.table_name,
        datetime.now(UTC),
        filters=filters,
        columns=["rule_version", "method_version"],
    ).to_pylist()
    if not versions:
        return MACRO_SURPRISES.schema.empty_table().replace_schema_metadata(METADATA_BASIS)
    filters["rule_version"] = top = max(v["rule_version"] for v in versions)
    if latest_method_version:
        filters["method_version"] = max(
            v["method_version"] for v in versions if v["rule_version"] == top
        )
    t = store.read_asof(MACRO_SURPRISES.table_name, as_of, filters=filters)
    rows = sorted(t.to_pylist(), key=lambda r: (r["series_id"], r["valid_date"]))
    out = pa.Table.from_pylist(rows, schema=t.schema)
    return out.replace_schema_metadata({**(t.schema.metadata or {}), **METADATA_BASIS})
