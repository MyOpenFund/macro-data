"""User catalogue: ad-hoc FRED series a standalone user pulled (spec TASK-131 §5.3).

A TOML file in the packaged format (``[[series]]`` blocks), named by ``MACRO_DATA_USER_CATALOG``
and loaded next to the packaged catalogue. ``macro-data pull CODE --write`` appends one entry per
FRED code; nothing else writes it. The production daily job never sets the variable.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from macro_data.catalog import CatalogEntry, Segment, _entry
from macro_data.vocab import FREQUENCIES

__all__ = [
    "ADHOC_AREA",
    "ADHOC_CONCEPT",
    "ADHOC_PREFIX",
    "USER_CATALOG_ENV",
    "UserCatalogError",
    "adhoc_entry",
    "adhoc_series_id",
    "append_user",
    "check_shadowed",
    "load_user",
]

USER_CATALOG_ENV = "MACRO_DATA_USER_CATALOG"
# The area of an arbitrary FRED series is unknown; `xx` never collides with a curated id.
ADHOC_PREFIX = "xx_fred_"
ADHOC_AREA = "xx"
ADHOC_CONCEPT = "fred"
UNSTATED_UNIT = "unstated"


class UserCatalogError(ValueError):
    """A user catalogue entry is unusable; the message names the file and the entry."""


def adhoc_series_id(code: str) -> str:
    return ADHOC_PREFIX + re.sub(r"[^a-z0-9]", "_", code.strip().lower())


def adhoc_entry(meta: dict) -> CatalogEntry:
    """A tier-A ALFRED entry from a parsed FRED meta row (no release time: end of day)."""
    code = str(meta["provider_key"]).strip().upper()
    freq = meta.get("frequency")
    if freq not in FREQUENCIES:
        raise UserCatalogError(
            f"FRED series {code}: frequency {freq!r} is not one of {FREQUENCIES}"
        )
    try:
        return CatalogEntry(
            series_id=adhoc_series_id(code),
            title=meta.get("title") or code,
            area=ADHOC_AREA,
            concept=ADHOC_CONCEPT,
            unit=meta.get("unit") or UNSTATED_UNIT,
            frequency=freq,
            segments=(Segment("alfred", code, None, None),),
            pit_tier="A",
            seasonal_adjustment=meta.get("seasonal_adjustment"),
        )
    except ValueError as exc:
        raise UserCatalogError(f"FRED series {code}: {exc}") from exc


def load_user(path: Path) -> list[CatalogEntry]:
    path = Path(path)
    if not path.exists():
        return []
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise UserCatalogError(f"{path}: not valid TOML ({exc})") from exc
    out = []
    for raw in doc.get("series", []):
        try:
            out.append(_entry(raw))
        except (KeyError, TypeError, ValueError) as exc:
            sid = raw.get("series_id", "?") if isinstance(raw, dict) else "?"
            raise UserCatalogError(f"{path}: entry {sid}: {exc}") from exc
    return out


def _toml_str(value: str) -> str:
    # a JSON string literal is a valid TOML basic string (same escapes)
    return json.dumps(value, ensure_ascii=False)


def _block(entry: CatalogEntry, *, added: date, fred_title: str) -> str:
    title = " ".join(fred_title.split())
    lines = [
        "",
        f"# added {added.isoformat()} from FRED: {title}",
        "[[series]]",
        f"series_id = {_toml_str(entry.series_id)}",
        f"title = {_toml_str(entry.title)}",
        f"area = {_toml_str(entry.area)}",
        f"concept = {_toml_str(entry.concept)}",
        f"unit = {_toml_str(entry.unit)}",
        f"frequency = {_toml_str(entry.frequency)}",
    ]
    if entry.seasonal_adjustment is not None:
        lines.append(f"seasonal_adjustment = {_toml_str(entry.seasonal_adjustment)}")
    lines.append(f"pit_tier = {_toml_str(entry.pit_tier)}")
    for s in entry.segments:
        lines += [
            "[[series.segment]]",
            f"source_code = {_toml_str(s.source_code)}",
            f"provider_key = {_toml_str(s.provider_key)}",
        ]
    return "\n".join(lines) + "\n"


def append_user(path: Path, entry: CatalogEntry, *, added: date, fred_title: str) -> bool:
    """Append ``entry`` unless its series_id is already there; earlier bytes are untouched."""
    path = Path(path)
    if any(e.series_id == entry.series_id for e in load_user(path)):
        return False
    text = _block(entry, added=added, fred_title=fred_title)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n"):
        text = "\n" + text
    with path.open("a", encoding="utf-8") as f:
        f.write(text)
    if load_user(path)[-1] != entry:  # the written block reads back as the entry
        raise UserCatalogError(f"{path}: entry {entry.series_id} did not read back")
    return True


def check_shadowed(
    base: Sequence[CatalogEntry], user: Sequence[CatalogEntry], *, source: Path | None
) -> None:
    """A user entry a packaged or generated entry now covers is an error, with the fix: the
    observations key has no series_id, so the same provider series under two ids breaks the
    store (spec §5.3)."""
    ids = {e.series_id for e in base}
    owner = {(s.source_code, s.provider_key): e.series_id for e in base for s in e.segments}
    where = str(source) if source else USER_CATALOG_ENV
    for e in user:
        curated = e.series_id if e.series_id in ids else None
        for s in e.segments:
            curated = curated or owner.get((s.source_code, s.provider_key))
        if curated:
            raise UserCatalogError(
                f"user_entry_shadowed: {e.series_id} in {where} is now in the packaged "
                f"catalogue as {curated}; remove it from {where} and start a fresh local home "
                "(macro-data init --local DIR)"
            )
