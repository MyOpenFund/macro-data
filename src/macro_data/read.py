"""Point-in-time read helpers (spec §6.1–6.2, §10; plan Task 11). Public surface: see
``docs/PUBLIC_API.md``.

Every read goes through open-data-store's ``Store.read_asof`` (bound parameters, never SQL built
from caller input), so no read sees a row whose ``known_at`` is after ``as_of``. Macro rules on
top of it:

- **Segments.** A ``series_id`` is served by dated provider segments (``macro_series``
  ``segment_from``/``segment_to``, by vintage date): ``series_asof`` reads the provider whose
  segment covers the ``as_of`` date; ``first_release`` and ``vintage_matrix`` keep each version
  from the provider whose segment covers that version's ``known_at`` date. Two providers are
  never merged: where a neighbouring provider also has values for the same periods, they are
  compared and a ``SegmentDivergence`` warning is raised beyond ``divergence_tolerance``.
- **Rule version.** Per provider series only rows of the latest ``rule_version`` listed in
  ``macro_series`` are read. The catalogue is metadata, read as currently known (``catalog_as_of``,
  default now): a later rule version corrects how ``known_at`` was derived, it reveals no value.
- **Tiers.** Tier-C rows are excluded unless ``allow_tier_c=True``; then, for periods with no row
  known at ``as_of``, the earliest captured value is returned, labelled ``C``, with a
  ``TierCWarning``. Never for confirmatory backtests.
- **Withdrawn values.** A period whose latest version at ``as_of`` is withdrawn is absent from
  ``series_asof``.
"""

from __future__ import annotations

import warnings
from collections import defaultdict
from datetime import UTC, date, datetime
from statistics import median
from zoneinfo import ZoneInfo

import pyarrow as pa

from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_RELEASES, MACRO_SERIES
from macro_data.timing import DEFAULT_TZ, PROVIDER_TZ

__all__ = [
    "RuleVersionFallback",
    "SegmentDivergence",
    "TierCWarning",
    "catalog",
    "first_release",
    "releases",
    "series_asof",
    "surprises",
    "vintage_matrix",
]

DIVERGENCE_TOLERANCE = 0.005  # median relative difference over common periods

SERIES_COLUMNS = (
    "period",
    "period_start",
    "value",
    "status",
    "known_at",
    "known_at_basis",
    "pit_tier",
    "source_code",
)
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
    ]
)


class SegmentDivergence(UserWarning):
    """Two providers of one series disagree on common periods (units, scale, rounding)."""


class RuleVersionFallback(UserWarning):
    """The catalogue's rule version has no published rows yet: an older one is read."""


class TierCWarning(UserWarning):
    """The result holds tier-C values: latest-only history, not point-in-time."""


def _aware(t: datetime | None, what: str) -> datetime:
    if t is None:
        return datetime.now(UTC)
    if t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware")
    return t.astimezone(UTC)


def _segments(store, series_id: str, catalog_as_of: datetime | None) -> list[dict]:
    rows = store.read_asof(
        MACRO_SERIES.table_name,
        _aware(catalog_as_of, "catalog_as_of"),
        filters={"series_id": series_id},
    ).to_pylist()
    if not rows:
        raise KeyError(f"unknown series_id {series_id!r} (not in macro_series)")
    # Each catalogue sync is a new valid_date: the latest sync lists the current segments; the
    # highest rule_version ever listed for a provider series is the one to read (rules only move
    # forward), whatever day it was synced.
    latest_sync = max(r["valid_date"] for r in rows)
    top_rule: dict[tuple[str, str], int] = {}
    for r in rows:
        k = (r["source_code"], r["provider_key"])
        top_rule[k] = max(top_rule.get(k, 0), r["rule_version"])
    current = [dict(r) for r in rows if r["valid_date"] == latest_sync]
    for r in current:
        r["rule_version"] = top_rule[(r["source_code"], r["provider_key"])]
    current.sort(key=lambda r: r["segment_from"] or date.min)
    return current


def _covers(seg: dict, day: date) -> bool:
    return (seg["segment_from"] is None or seg["segment_from"] <= day) and (
        seg["segment_to"] is None or day <= seg["segment_to"]
    )


def _rule_version(store, seg: dict) -> int:
    """The catalogue's rule version when its rows are published, else the highest published one
    (a rule bump between ``catalog sync`` and ``publish``), with a warning. Read as currently
    known: a rule version is metadata, not a value."""
    filters = {"source_code": seg["source_code"], "provider_key": seg["provider_key"]}
    present = store.read_asof(
        MACRO_OBSERVATIONS.table_name,
        datetime.now(UTC),
        filters=filters,
        columns=["rule_version"],
    )["rule_version"].to_pylist()
    have = sorted(set(present))
    if not have or seg["rule_version"] in have:
        return seg["rule_version"]
    usable = [v for v in have if v <= seg["rule_version"]] or have
    warnings.warn(
        f"{seg['source_code']}:{seg['provider_key']}: rule_version {seg['rule_version']} not "
        f"published yet; reading {usable[-1]}",
        RuleVersionFallback,
        stacklevel=4,
    )
    return usable[-1]


def _versions(store, seg: dict, as_of: datetime) -> list[dict]:
    """Every version of one provider series known at as_of, latest rule version only."""
    return store.read_asof(
        MACRO_OBSERVATIONS.table_name,
        as_of,
        filters={
            "source_code": seg["source_code"],
            "provider_key": seg["provider_key"],
            "rule_version": _rule_version(store, seg),
        },
        vintages=True,
    ).to_pylist()


def _day(r: dict) -> date:
    """A version's vintage date: its known_at in the provider's zone (an end-of-day time in
    Chicago or New York falls on the next UTC day)."""
    zone = PROVIDER_TZ.get(r["source_code"], DEFAULT_TZ)
    return r["known_at"].astimezone(ZoneInfo(zone)).date()


def _latest(rows: list[dict]) -> dict[date, dict]:
    out: dict[date, dict] = {}
    for r in sorted(rows, key=lambda r: r["known_at"]):
        out[r["valid_date"]] = r
    return out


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
        warnings.warn(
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
    catalog_as_of: datetime | None = None,
    divergence_tolerance: float = DIVERGENCE_TOLERANCE,
) -> pa.Table:
    """The series as it was known at ``as_of``: one row per period, latest version then."""
    as_of = _aware(as_of, "as_of")
    segs = _segments(store, series_id, catalog_as_of)
    zone = PROVIDER_TZ.get(segs[0]["source_code"], DEFAULT_TZ)
    covering = [s for s in segs if _covers(s, as_of.astimezone(ZoneInfo(zone)).date())]
    if not covering:
        return _table([])
    seg = covering[0]
    versions = _versions(store, seg, as_of)
    known = [r for r in versions if r["pit_tier"] != "C"]
    latest = {d: r for d, r in _latest(known).items()}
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
        now = datetime.now(UTC)
        later_c = [r for r in _versions(store, seg, now) if r["pit_tier"] == "C"]
        first_c: dict[date, dict] = {}
        for r in sorted(later_c, key=lambda r: r["known_at"]):
            first_c.setdefault(r["valid_date"], r)
        extra = [r for d, r in first_c.items() if d not in latest and r["status"] != "withdrawn"]
        if extra:
            warnings.warn(
                f"{series_id}: {len(extra)} tier-C values (latest-only history, earliest capture) "
                "returned because allow_tier_c=True; not point-in-time",
                TierCWarning,
                stacklevel=2,
            )
            rows += extra
    return _table(rows)


def _by_segment(store, series_id: str, as_of: datetime, catalog_as_of) -> list[dict]:
    """Versions known at as_of, each kept only from the provider whose segment covers it."""
    out = []
    for seg in _segments(store, series_id, catalog_as_of):
        for r in _versions(store, seg, as_of):
            if r["pit_tier"] != "C" and _covers(seg, _day(r)):
                out.append(r)
    return out


def first_release(
    store, series_id: str, *, as_of: datetime | None = None, catalog_as_of: datetime | None = None
) -> pa.Table:
    """The first published value of every period (flash when there is one), known at as_of."""
    as_of = _aware(as_of, "as_of")
    first: dict[date, dict] = {}
    for r in sorted(
        _by_segment(store, series_id, as_of, catalog_as_of), key=lambda r: r["known_at"]
    ):
        if r["status"] != "withdrawn":
            first.setdefault(r["valid_date"], r)
    return _table(list(first.values()))


def vintage_matrix(
    store,
    series_id: str,
    start: date,
    end: date,
    *,
    as_of: datetime | None = None,
    catalog_as_of: datetime | None = None,
) -> pa.Table:
    """Periods × vintages: column ``period``, then one column per vintage date in [start, end]
    (ISO date), holding each period's value as known at the end of that vintage's last change
    that day. A null cell: not published (or withdrawn) in that vintage."""
    as_of = _aware(as_of, "as_of")
    rows = _by_segment(store, series_id, as_of, catalog_as_of)
    stamps: dict[date, datetime] = {}
    for r in rows:
        d = _day(r)
        if start <= d <= end:
            stamps[d] = max(stamps.get(d, r["known_at"]), r["known_at"])
    per_period: dict[date, list[dict]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: r["known_at"]):
        per_period[r["valid_date"]].append(r)
    periods = sorted(per_period)
    cols: dict[str, list] = {
        "period": [per_period[p][0]["period"] for p in periods],
    }
    for d in sorted(stamps):
        t = stamps[d]
        col = []
        for p in periods:
            seen = [r for r in per_period[p] if r["known_at"] <= t]
            last = seen[-1] if seen else None
            col.append(None if last is None or last["status"] == "withdrawn" else last["value"])
        cols[d.isoformat()] = col
    schema = pa.schema(
        [("period", pa.string())] + [(k, pa.float64()) for k in cols if k != "period"]
    )
    return pa.table(cols, schema=schema)


def releases(
    store,
    start: date,
    end: date,
    *,
    source_code: str | None = None,
    as_of: datetime | None = None,
) -> pa.Table:
    """Release events with a reference period starting in [start, end], as known at as_of."""
    as_of = _aware(as_of, "as_of")
    if not store.is_published(MACRO_RELEASES.table_name):
        return MACRO_RELEASES.schema.empty_table()
    filters = {"source_code": source_code} if source_code else None
    t = store.read_asof(MACRO_RELEASES.table_name, as_of, filters=filters)
    rows = [r for r in t.to_pylist() if start <= r["valid_date"] <= end]
    rows.sort(key=lambda r: (r["valid_date"], r["release_id"], r["round"]))
    return pa.Table.from_pylist(rows, schema=t.schema)


def catalog(store, *, as_of: datetime | None = None, **filters) -> pa.Table:
    """``macro_series`` rows as known at as_of; ``filters`` = column=value (bound parameters)."""
    return store.read_asof(MACRO_SERIES.table_name, _aware(as_of, "as_of"), filters=filters or None)


def surprises(
    store,
    *,
    series_id: str | None = None,
    release_id: str | None = None,
    method: str,
    as_of: datetime,
) -> pa.Table:
    """Macro surprises known at as_of (implemented with the surprise models, plan Task 18)."""
    raise NotImplementedError("macro surprises arrive with chantier 1 PR 3")
