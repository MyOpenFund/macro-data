"""Series catalogue (spec §6.1, §7; plan Task 6).

A ``series_id`` is ours, stable and readable; providers serve it through dated segments by vintage
date, one provider per vintage range, never a union. One provider series ``(source_code,
provider_key)`` belongs to one catalogue entry only, so its rows never collide in the store.
Curated entries live in the packaged ``*.toml`` files; whole panels (FRED-MD/QD) are added as
generated entries.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from importlib.resources import files
from pathlib import Path
from types import MappingProxyType

from macro_data.vocab import (
    FREQUENCIES,
    PIT_TIERS,
    REVISION_RISKS,
    SOURCE_CODES,
    SURPRISE_METHODS,
)

__all__ = ["SERIES_ID_RE", "Catalog", "CatalogEntry", "Segment", "load_catalog"]

SERIES_ID_RE = r"^[a-z]{2}_[a-z0-9_]{2,60}$"
HEADLINE_TRANSFORMS = ("level", "diff", "mom_pct", "qoq_pct", "qoq_saar", "yoy")
PACKAGED = ("us_core.toml", "ea_core.toml", "curves.toml", "surveys.toml", "nowcasts.toml")


@dataclass(frozen=True)
class Segment:
    source_code: str
    provider_key: str
    vintage_from: date | None
    vintage_to: date | None

    def covers(self, day: date) -> bool:
        return (self.vintage_from is None or self.vintage_from <= day) and (
            self.vintage_to is None or day <= self.vintage_to
        )


@dataclass(frozen=True)
class ReleaseCheckExemption:
    """The daily job does not expect a first print of the series on its release days before
    ``until``: its source publishes later. ``reason`` is shown in the daily report."""

    until: date
    reason: str


@dataclass(frozen=True)
class CatalogEntry:
    series_id: str
    title: str
    area: str
    concept: str
    unit: str
    frequency: str
    segments: tuple[Segment, ...]
    pit_tier: str
    tier_b_since: date | None = None
    seasonal_adjustment: str | None = None
    transform_code: int | None = None
    release_id: str | None = None
    headline_transform: str | None = None
    surprise_methods: tuple[str, ...] = ()
    curve_id: str | None = None
    tenor_months: float | None = None
    revision_risk: str | None = None
    history_source: str | None = None
    scale: str | None = None
    # Spec §17 S5: a source serving first releases (flashes) beside the revision source, e.g.
    # eurostat_releases next to the Eurostat capture; its segments are the one allowed overlap.
    first_release_source: str | None = None
    release_check_exemption: ReleaseCheckExemption | None = None

    def __post_init__(self) -> None:
        sid = self.series_id
        if not re.fullmatch(SERIES_ID_RE, sid):
            raise ValueError(f"series_id {sid!r} must match {SERIES_ID_RE}")
        for name, allowed in (
            ("frequency", FREQUENCIES),
            ("pit_tier", PIT_TIERS),
        ):
            if getattr(self, name) not in allowed:
                raise ValueError(f"{sid}: {name} must be one of {allowed}")
        if self.revision_risk is not None and self.revision_risk not in REVISION_RISKS:
            raise ValueError(f"{sid}: revision_risk must be one of {REVISION_RISKS}")
        if self.headline_transform not in (None, *HEADLINE_TRANSFORMS):
            raise ValueError(f"{sid}: headline_transform must be one of {HEADLINE_TRANSFORMS}")
        bad = set(self.surprise_methods) - set(SURPRISE_METHODS)
        if bad:
            raise ValueError(f"{sid}: unknown surprise methods {sorted(bad)}")
        if self.release_id is not None and not re.fullmatch(
            r"[a-z_]+\.[a-z0-9_]+", self.release_id
        ):
            raise ValueError(f"{sid}: release_id must read <provider>.<release>")
        if not self.segments:
            raise ValueError(f"{sid}: needs at least one provider segment")
        for s in self.segments:
            if s.source_code not in SOURCE_CODES:
                raise ValueError(f"{sid}: unknown source_code {s.source_code!r}")
            if not s.provider_key:
                raise ValueError(f"{sid}: empty provider_key")
            if s.vintage_from and s.vintage_to and s.vintage_from > s.vintage_to:
                raise ValueError(f"{sid}: segment {s.provider_key} ends before it starts")
        frs = self.first_release_source
        if frs is not None and not any(s.source_code == frs for s in self.segments):
            raise ValueError(f"{sid}: first_release_source {frs!r} has no segment")
        revision = [s for s in self.segments if s.source_code != frs]
        if not revision:
            raise ValueError(f"{sid}: needs a revision segment beside the first-release source")
        ordered = sorted(revision, key=lambda s: s.vintage_from or date.min)
        for a, b in zip(ordered, ordered[1:], strict=False):
            a_end = a.vintage_to or date.max
            b_start = b.vintage_from or date.min
            if b_start <= a_end:
                raise ValueError(f"{sid}: segments {a.provider_key} and {b.provider_key} overlap")
        first = [s for s in self.segments if s.source_code == frs]
        object.__setattr__(self, "segments", tuple(ordered + first))


class Catalog:
    def __init__(self, entries: Sequence[CatalogEntry]) -> None:
        by_id: dict[str, CatalogEntry] = {}
        owner: dict[tuple[str, str], str] = {}
        for e in entries:
            if e.series_id in by_id:
                raise ValueError(f"duplicate series_id {e.series_id}")
            by_id[e.series_id] = e
            for s in e.segments:
                key = (s.source_code, s.provider_key)
                if key in owner:
                    raise ValueError(f"provider series {key} is in {owner[key]} and {e.series_id}")
                owner[key] = e.series_id
        self.entries: Mapping[str, CatalogEntry] = MappingProxyType(by_id)
        self._owner = owner

    def segment_for(self, series_id: str, vintage_day: date) -> Segment:
        """The provider segment serving ``series_id`` for vintages of ``vintage_day``."""
        e = self.entries[series_id]
        for s in e.segments:
            if s.source_code != e.first_release_source and s.covers(vintage_day):
                return s
        raise KeyError(f"{series_id}: no provider segment covers vintage {vintage_day}")

    def provider_series(self, source_code: str, provider_key: str) -> CatalogEntry:
        """The catalogue entry a provider series belongs to (KeyError when none)."""
        return self.entries[self._owner[(source_code, provider_key)]]

    def series_of_release(self, release_id: str) -> list[str]:
        """Sorted series of one release. Read here, never from published release rows: those must
        not change when a series is added."""
        return sorted(sid for sid, e in self.entries.items() if e.release_id == release_id)

    def keys_for(self, source_code: str) -> list[str]:
        """Sorted provider keys of one source across the catalogue."""
        return sorted(k for c, k in self._owner if c == source_code)


_ENTRY_FIELDS = {f.name for f in fields(CatalogEntry)} - {"segments"}
_SEGMENT_FIELDS = {"source_code", "provider_key", "vintage_from", "vintage_to"}


def _date(value: object, what: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{what} must be a TOML date, got {value!r}")
    return value


def _exemption(raw: object, sid: str) -> ReleaseCheckExemption:
    what = f"{sid}.release_check_exemption"
    if not isinstance(raw, dict) or set(raw) != {"until", "reason"}:
        raise ValueError(f"{what} needs exactly the keys until and reason")
    if not isinstance(raw["reason"], str) or not raw["reason"].strip():
        raise ValueError(f"{what}.reason must say why")
    return ReleaseCheckExemption(_date(raw["until"], f"{what}.until"), raw["reason"].strip())


def _entry(raw: dict) -> CatalogEntry:
    sid = raw.get("series_id", "?")
    unknown = set(raw) - _ENTRY_FIELDS - {"segment"}
    if unknown:
        raise ValueError(f"{sid}: unknown keys {sorted(unknown)}")
    segs = []
    for s in raw.get("segment", []):
        if set(s) - _SEGMENT_FIELDS:
            raise ValueError(f"{sid}: unknown segment keys {sorted(set(s) - _SEGMENT_FIELDS)}")
        segs.append(
            Segment(
                s["source_code"],
                s["provider_key"],
                _date(s.get("vintage_from"), f"{sid}.vintage_from"),
                _date(s.get("vintage_to"), f"{sid}.vintage_to"),
            )
        )
    kw = {k: v for k, v in raw.items() if k != "segment"}
    kw["surprise_methods"] = tuple(kw.get("surprise_methods", ()))
    if "tier_b_since" in kw:
        kw["tier_b_since"] = _date(kw["tier_b_since"], f"{sid}.tier_b_since")
    if "release_check_exemption" in kw:
        kw["release_check_exemption"] = _exemption(kw["release_check_exemption"], sid)
    return CatalogEntry(segments=tuple(segs), **kw)


def load_catalog(
    paths: Sequence[Path] | None = None, *, generated: Sequence[CatalogEntry] = ()
) -> Catalog:
    """Load catalogue files (default: the packaged ones) plus generated entries."""
    texts = []
    if paths is None:
        pkg = files("macro_data.catalog")
        texts = [pkg.joinpath(name).read_text(encoding="utf-8") for name in PACKAGED]
    else:
        texts = [Path(p).read_text(encoding="utf-8") for p in paths]
    entries = [_entry(raw) for text in texts for raw in tomllib.loads(text).get("series", [])]
    return Catalog([*entries, *generated])
