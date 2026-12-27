"""Live reads for a caller that must not mislead (the MCP): no store, the official sources as they
answer now, and a refusal with its reason wherever a live read would say something false. Public
surface: see ``docs/PUBLIC_API.md``.

``standalone.pull`` shows what a source gives and lists what it left out; these functions refuse
instead (``LiveUnsupported``): a past ``as_of`` on a source that serves only today's values, a first
release whose own source (the Eurostat flash) is not read live, a series no live source serves.
Release times come from the rules: a store with captured calendars can date a release later (an hour
or a day), never earlier.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pyarrow as pa

from macro_data import read
from macro_data.adapters.base import MissingKeyError
from macro_data.adapters.fred import KEY_ENV
from macro_data.build import Finding, build_releases
from macro_data.catalog import Catalog, CatalogEntry
from macro_data.catalog.user import USER_CATALOG_ENV
from macro_data.standalone import (
    CAPTURE_SOURCES,
    PULL_SOURCES,
    VINTAGE_SOURCES,
    PullResult,
    _run_no_store,
    _served,
    resolve_with_meta,
)

__all__ = [
    "LiveCalendar",
    "LiveUnsupported",
    "live_calendar",
    "live_series",
    "live_surprises",
]


class LiveUnsupported(ValueError):
    """A live read would be impossible or misleading; the message says why."""


@dataclass(frozen=True)
class LiveCalendar:
    table: pa.Table  # the columns of ``read.releases``
    coverage: pa.Table  # the columns of ``read.calendar_coverage``
    missing: dict[
        str, str
    ]  # calendar not read -> no_contact, unreachable, unreadable, no_known_event


def _check(entry: CatalogEntry, view: str, as_of: datetime | None, now: datetime) -> None:
    sid = entry.series_id
    segments = [s for s in entry.segments if s.source_code != entry.first_release_source]
    if not any(s.source_code in PULL_SOURCES for s in segments):
        names = ", ".join(sorted({s.source_code for s in segments}))
        raise LiveUnsupported(f"{sid}: its source ({names}) is read through a store only")
    at = as_of or now
    seg = next((s for s in segments if s.covers(read._local_day(s.source_code, at))), None)
    if seg is None or seg.source_code not in PULL_SOURCES:
        name = seg.source_code if seg else "no source"
        raise LiveUnsupported(
            f"{sid}: on {at.date().isoformat()} it comes from {name}, read through a store only"
        )
    if as_of is not None and seg.source_code in CAPTURE_SOURCES:
        raise LiveUnsupported(
            f"{sid}: {seg.source_code} serves only today's values, so what was known on "
            f"{at.date().isoformat()} cannot be read live; a store that captured it can"
        )
    if view != "asof":
        if entry.first_release_source is not None:
            raise LiveUnsupported(
                f"{sid}: its first published values come from {entry.first_release_source}, read "
                f"through a store only; the first value of {seg.source_code} is not the first one "
                "published"
            )
        if seg.source_code not in VINTAGE_SOURCES:
            raise LiveUnsupported(
                f"{sid}: {seg.source_code} serves only today's values: its first published values "
                "are not known live"
            )


def _live(code, view, as_of, allow_tier_c, transport) -> PullResult:
    from macro_data.pipeline import full_catalog, worst

    now = datetime.now(UTC)
    if as_of is not None:
        as_of = read._aware(as_of, "as_of")
        as_of = None if as_of >= now else as_of  # a later instant knows nothing more than now
    env = os.environ.get(USER_CATALOG_ENV)
    user_paths = [Path(env)] if env else []
    base = full_catalog(None, user_paths=user_paths)
    entry, _, meta_result = resolve_with_meta(code, catalog=base, transport=transport)
    _check(entry, view, as_of, now)
    if view == "surprises" and "naive" not in entry.surprise_methods:
        raise LiveUnsupported(f"{entry.series_id}: no naive surprise is defined for it")
    served, skipped = _served(entry)
    if any(s.source_code == "alfred" for s in served) and not os.environ.get(KEY_ENV, "").strip():
        raise MissingKeyError(f"{KEY_ENV} is not set: {entry.series_id} is read from FRED")
    table, steps = _run_no_store(
        entry,
        meta_result,
        view=view,
        as_of=as_of,
        vintages=None,
        allow_tier_c=allow_tier_c,
        transport=transport,
        skipped=skipped,
        user_paths=user_paths,
    )
    return PullResult(table, entry.series_id, entry, steps, worst(steps))


def live_series(
    code: str,
    *,
    view: str = "asof",
    as_of: datetime | None = None,
    allow_tier_c: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> PullResult:
    """One series (a ``series_id`` or any FRED code) from its official source, ``view`` ``asof`` or
    ``first_release``: ``pull`` without a store, and ``LiveUnsupported`` where it would mislead. A
    future ``as_of`` reads as now. ``MissingKeyError``: no ``FRED_API_KEY``. A failed fetch:
    ``status`` is ``error``, the table is empty."""
    if view not in ("asof", "first_release"):
        raise ValueError(f"view must be asof or first_release, got {view!r}")
    if allow_tier_c and view == "first_release":
        raise ValueError("allow_tier_c has no meaning for first_release: such rows never are one")
    return _live(code, view, as_of, allow_tier_c, transport)


def _naive_surprises(store, entry, as_of) -> tuple[pa.Table, list[Finding]]:
    from macro_data.surprises import NAIVE_V2, compute_surprises

    res = compute_surprises(
        store, Catalog([entry]), series_ids=[entry.series_id], methods=(NAIVE_V2,)
    )
    at = as_of or datetime.now(UTC)
    keep = [t <= at for t in res.table["known_at"].to_pylist()]
    return res.table.filter(pa.array(keep, pa.bool_())), res.findings


def live_surprises(
    code: str, *, as_of: datetime | None = None, transport: httpx.BaseTransport | None = None
) -> PullResult:
    """The ``naive`` surprises of a series known at ``as_of`` (the columns of ``read.surprises``),
    computed as the store's are, from the vintages its source serves. The other methods need sources
    read through a store only."""
    return _live(code, "surprises", as_of, False, transport)


def live_calendar(
    start: date,
    end: date,
    *,
    release_id: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> LiveCalendar:
    """The BLS, BEA and Eurostat release calendars as they stand now, events of ``[start, end]``.
    A calendar that cannot be read is named in ``missing``, never silently absent (BLS answers only
    with ``MACRO_DATA_CONTACT_EMAIL`` set)."""
    from macro_data import RULE_VERSION
    from macro_data.adapters.base import FetchRequest, ParseError
    from macro_data.adapters.calendars import CONTACT_ENV
    from macro_data.adapters.registry import CALENDARS, make_adapter
    from macro_data.archive import RawArchive
    from macro_data.contracts import MACRO_RELEASES
    from macro_data.http import HttpError
    from macro_data.timing import load_rules

    if start > end:
        raise ValueError("start is after end")
    rows: list[dict] = []
    captured: dict[str, datetime] = {}
    missing: dict[str, str] = {}
    rules, none = load_rules(), Catalog([])
    with tempfile.TemporaryDirectory(prefix="macro-data-calendar-") as tmp:
        archive = RawArchive(Path(tmp))
        for code, kind in CALENDARS.items():
            if kind == "bls" and not os.environ.get(CONTACT_ENV):
                missing[code] = "no_contact"
                continue
            adapter = make_adapter(code, none, archive, transport=transport)
            try:
                for result in adapter.fetch(FetchRequest("calendar", ())):
                    archive.put(result)
                    captured[code] = result.fetched_at
                built = build_releases(
                    archive, rules, {code: adapter}, source_code=code, rule_version=RULE_VERSION
                )
            except MissingKeyError:
                missing[code] = "no_contact"
            except (HttpError, httpx.HTTPError):
                missing[code] = "unreachable"
            except ParseError:
                missing[code] = "unreadable"
            else:
                rows += built.table.to_pylist()
                if any(f.code == "calendar_no_mapped_event" for f in built.findings):
                    missing[code] = "no_known_event"  # its titles changed: said, not silent
    now = datetime.now(UTC)
    wanted = [
        r for r in rows if start <= r["valid_date"] <= end and release_id in (None, r["release_id"])
    ]
    wanted.sort(key=lambda r: (r["valid_date"], r["release_id"], r["round"]))
    table = pa.Table.from_pylist(wanted, schema=MACRO_RELEASES.schema)
    return LiveCalendar(read._event_columns(table, now), read._coverage(rows, captured), missing)
