"""Find a macro series in ordinary words ("euro area inflation", "10y treasury"). Public surface:
see ``docs/PUBLIC_API.md``. Needs no store and no key: the packaged catalogue and the user file;
with a store, the catalogue it holds (the FRED-MD/QD panels included).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files

from macro_data.catalog import Catalog
from macro_data.contracts import MACRO_SERIES
from macro_data.standalone import PULL_SOURCES

__all__ = ["SeriesHit", "search_series", "stored_series"]

# forecasts and copies of a figure, listed after the figure itself
_AFTER = frozenset({"survey_forecast", "nowcast", "cross_check"})
_FILLER = frozenset(
    "a an and any are is was do have market data figure for give in latest me number of on or "
    "series show some that the to what which with".split()
)


@dataclass(frozen=True)
class SeriesHit:
    series_id: str
    title: str
    area: str
    concept: str
    unit: str
    frequency: str
    seasonal_adjustment: str | None
    pit_tier: str  # of its captured part: A every vintage kept, B since we capture it
    release_id: str | None
    headline_transform: str | None  # what a surprise is measured on (mom_pct, diff, yoy...)
    surprise_methods: tuple[str, ...]
    source_codes: tuple[str, ...]
    live: bool  # one of its sources can be read without a store (``macro_data.live``)


def _words(text: str) -> set[str]:
    text = re.sub(r"\bu\.\s?s\.(\s?a\.)?", "us", text.lower())
    text = text.replace("non-farm", "nonfarm").replace("non farm", "nonfarm")
    text = re.sub(r"\binflation[- ]linked\b", "linker", text)  # a bond, not a price index
    text = re.sub(r"\b(year[- ](over|on)[- ]year|y/y)\b", "yoy", text)
    out = set()
    for w in re.findall(r"[a-z0-9]+", text):
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    # "10 year", "10-year" -> "10y", as the ids and titles write tenors
    for n, unit in re.findall(r"\b(\d+)[\s-]*(years?|yr|months?)\b", text):
        out -= {n, "year", "yr", "month"}
        out.add(n + unit[0])
    return out


@lru_cache(maxsize=1)
def _rules() -> tuple[tuple[re.Pattern, str], ...]:
    text = files("macro_data.catalog").joinpath("search_words.toml").read_text(encoding="utf-8")
    return tuple((re.compile(r["id"]), r["words"]) for r in tomllib.loads(text)["rule"])


def _hits(catalog: Catalog) -> list[tuple[SeriesHit, str]]:
    return [
        (
            SeriesHit(
                e.series_id, e.title, e.area, e.concept, e.unit, e.frequency, e.seasonal_adjustment,
                e.pit_tier, e.release_id, e.headline_transform, e.surprise_methods,
                tuple(dict.fromkeys(s.source_code for s in e.segments)),
                any(s.source_code in PULL_SOURCES and s.source_code != e.first_release_source
                    for s in e.segments),
            ),
            " ".join(s.provider_key for s in e.segments),
        )
        for e in catalog.entries.values()
    ]  # fmt: skip


def _stored(store) -> list[tuple[SeriesHit, str]]:
    from macro_data import read

    if not store.is_published(MACRO_SERIES.table_name):
        return []
    rows = read.catalog(store).to_pylist()
    latest = max((r["valid_date"] for r in rows), default=None)
    by_id: dict[str, list[dict]] = {}
    for r in rows:
        if r["valid_date"] == latest:  # the segments of the latest catalogue sync, as the reads
            by_id.setdefault(r["series_id"], []).append(r)
    out = []
    for sid, segs in by_id.items():
        r = segs[0]
        hit = SeriesHit(
            sid, r["title"], r["area"], r["concept"], r["unit"], r["frequency"],
            r["seasonal_adjustment"],
            r["pit_tier"], r["release_id"], r["headline_transform"],
            tuple(m for m in (r["surprise_methods"] or "").split(",") if m),
            tuple(dict.fromkeys(s["source_code"] for s in segs)),
            any(s["source_code"] in PULL_SOURCES
                and s["source_code"] != r["first_release_source"] for s in segs),
        )  # fmt: skip
        out.append((hit, " ".join(s["provider_key"] for s in segs)))
    return out


def stored_series(store, code: str) -> SeriesHit | None:
    """The series of the store's catalogue that ``code`` names: a ``series_id``, or the FRED key of
    one (as ``standalone.resolve``). None: the store does not know it."""
    raw = code.strip()
    if not store.is_published(MACRO_SERIES.table_name):
        return None
    hits = _stored(store)
    named = next((h for h, _ in hits if h.series_id == raw), None)
    return named or next(
        (h for h, keys in hits if "alfred" in h.source_codes and raw.upper() in keys.split()), None
    )


def search_series(query: str | None = None, *, store=None) -> list[SeriesHit]:
    """The series ``query`` describes; every one without it.

    Every word must be a whole word of the series' id, title, provider key or synonyms
    (``catalog/search_words.toml``); case, plural and punctuation are ignored. Published figures
    come before forecasts, then those matched by title, id or provider key alone. No match: an
    empty list, never the nearest one (any FRED code can still be read by its code).
    ``ValueError``: a query without a word."""
    if store is not None:
        found = _stored(store)
    else:
        from macro_data.pipeline import full_catalog

        found = _hits(full_catalog(None))
    if query is None:
        return [h for h, _ in found]
    wanted = _words(query) - _words(" ".join(_FILLER))
    if not wanted:
        raise ValueError("the query has no word to search: say what the series measures")
    first, then = [], []
    for hit, keys in found:
        own = _words(f"{hit.series_id.replace('_', ' ')} {hit.title} {keys}")
        more = " ".join(words for pattern, words in _rules() if pattern.search(hit.series_id))
        if wanted <= own:
            first.append(hit)
        elif wanted <= own | _words(more):
            then.append(hit)
    return sorted(first + then, key=lambda h: h.concept in _AFTER)  # stable
