"""FRED/ALFRED adapter (spec §7, plan Task 7).

Kinds:
- ``observations``: ``fred/series/observations`` over the whole real-time range
  (``realtime_start=1776-07-04``, ``realtime_end=9999-12-31``, ``output_type=1``): one row per value
  version with its real-time period; ``realtime_start`` becomes ``vintage_day``. Pages of
  ``PAGE_LIMIT`` rows; each page is one archived result carrying ``fetch_group``, ``page`` and
  ``pages`` so the build only uses complete fetches. FRED answers at most
  ``MAX_VINTAGES_PER_REQUEST`` vintage dates per request: each fetch first reads
  ``fred/series/vintagedates`` (archived, kind ``vintagedates``), then requests real-time windows of
  at most that many vintage dates; window *k* ends the day before window *k+1*'s first vintage
  date, so a value alive at a boundary keeps its true ``realtime_end``. Every page carries
  ``window``, ``windows`` and ``window_start``; the build stitches versions cut by a window.
- ``meta``: ``fred/series``; a series whose notes contain the word "Copyright" (case-sensitive) is
  ``restricted`` (third-party copyright, personal use only).
- ``release_dates``: ``fred/release/dates`` (dates only; times come from rules or calendars).

The key comes from ``FRED_API_KEY`` and is redacted before anything is archived.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa

from macro_data.adapters.base import (
    RAW_META_SCHEMA,
    RAW_OBS_SCHEMA,
    RAW_RELEASE_DATES_SCHEMA,
    FetchRequest,
    MissingKeyError,
    ParseError,
)
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = [
    "BASE_URL",
    "FredAdapter",
    "KEY_ENV",
    "MAX_VINTAGES_PER_REQUEST",
    "VINTAGES_PER_WINDOW",
    "RATE_PER_MIN",
    "vintage_windows",
]

KEY_ENV = "FRED_API_KEY"
BASE_URL = "https://api.stlouisfed.org/fred"
RATE_PER_MIN = int(os.environ.get("MACRO_DATA_FRED_RATE_PER_MIN", "60"))
PAGE_LIMIT = 100_000
# FRED's maximum vintage dates per observations request (stated in its 400 answer, 2026-12-21)
MAX_VINTAGES_PER_REQUEST = 2000
# Windows hold fewer: FRED counted 2,001 vintage dates in a window its own vintagedates list
# sized at 2,000 (DGS10, live 2026-12-21)
VINTAGES_PER_WINDOW = 1900
VINTAGEDATES_LIMIT = 10_000
REALTIME_START = "1776-07-04"
REALTIME_END = "9999-12-31"
_OPEN_END = date(9999, 12, 31)
_COPYRIGHT = re.compile(r"\bCopyright\b")
_FREQ = {"D": "D", "W": "W", "M": "M", "Q": "Q", "A": "A", "SA": "S"}
SOURCE = "alfred"


def _period_label(day: date, frequency: str) -> str:
    if frequency == "M":
        return f"{day.year}-{day.month:02d}"
    if frequency == "Q":
        return f"{day.year}Q{(day.month - 1) // 3 + 1}"
    if frequency == "A":
        return str(day.year)
    if frequency == "S":
        return f"{day.year}S{1 if day.month <= 6 else 2}"
    return day.isoformat()


def vintage_windows(dates: list[date], max_per: int) -> list[tuple[str, str]]:
    """Real-time windows of at most ``max_per`` vintage dates: window k runs from its first
    vintage date (the first window from ``REALTIME_START``) to the day before window k+1's
    first one; the last window is open-ended."""
    dates = sorted(set(dates))
    starts = [dates[i] for i in range(max_per, len(dates), max_per)]
    bounds = [REALTIME_START, *(d.isoformat() for d in starts)]
    ends = [(d - timedelta(days=1)).isoformat() for d in starts] + [REALTIME_END]
    return list(zip(bounds, ends, strict=True))


def _json(result: FetchResult) -> dict:
    try:
        doc = json.loads(result.payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParseError(f"{result.request_key}: payload is not JSON") from exc
    if not isinstance(doc, dict):
        raise ParseError(f"{result.request_key}: top level is not an object")
    return doc


def _day(value: object, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ParseError(f"{what}: not an ISO date: {value!r}") from exc


class FredAdapter:
    source_code = SOURCE

    def __init__(
        self,
        api_key: str | None = None,
        client: RateLimitedClient | None = None,
        *,
        frequency: dict[str, str] | None = None,
    ) -> None:
        self._key = api_key
        self._client = client
        # provider_key -> frequency, used to label periods (default: from the catalogue caller)
        self.frequency = dict(frequency or {})

    def _api_key(self) -> str:
        key = self._key or os.environ.get(KEY_ENV)
        if not key:
            raise MissingKeyError(
                f"{KEY_ENV} is not set: get a free key at "
                "https://fred.stlouisfed.org/docs/api/api_key.html"
            )
        return key

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=RATE_PER_MIN)
        return self._client

    def _get(self, path: str, request_key: str, kind: str, params: dict) -> FetchResult:
        full = {**params, "api_key": self._api_key(), "file_type": "json"}
        resp = self._http().get(f"{BASE_URL}/{path}", params=full)
        return FetchResult(
            source_code=SOURCE,
            request_key=request_key,
            kind=kind,
            payload=resp.content,
            content_type=resp.headers.get("content-type", "application/json"),
            fetched_at=datetime.now(UTC),
            status="ok",
            request={"path": path, **full},
        )

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        for key in request.keys:
            if request.kind == "observations":
                yield from self._observations(key)
            elif request.kind == "meta":
                yield self._get("series", key, "meta", {"series_id": key})
            elif request.kind == "release_dates":
                params = {"release_id": key, "include_release_dates_with_no_data": "true"}
                yield self._get("release/dates", key, "release_dates", params)
            else:
                raise ValueError(f"unknown FRED kind {request.kind!r}")

    def _vintage_dates(self, key: str, group: str) -> tuple[list[FetchResult], list[date]]:
        results, dates, offset, count = [], [], 0, None
        while count is None or offset < count:
            params = {"series_id": key, "limit": str(VINTAGEDATES_LIMIT), "offset": str(offset)}
            r = self._get("series/vintagedates", key, "vintagedates", params)
            doc = _json(r)
            count, got = doc.get("count"), doc.get("vintage_dates")
            if not isinstance(count, int) or not isinstance(got, list):
                raise ParseError(f"{key}: vintagedates answer without count/vintage_dates")
            dates += [_day(d, f"{key}.vintage_dates") for d in got]
            results.append(
                FetchResult(
                    source_code=r.source_code,
                    request_key=r.request_key,
                    kind=r.kind,
                    payload=r.payload,
                    content_type=r.content_type,
                    fetched_at=r.fetched_at,
                    status="ok",
                    request={**r.request, "fetch_group": group},
                )
            )
            if not got:
                break
            offset += len(got)
        return results, dates

    def observations_unless(self, key: str, known: Iterable[date]) -> Iterator[FetchResult]:
        """The observations of a series, or nothing when FRED lists no vintage date beside the
        ``known`` ones: one small request instead of the whole history."""
        yield from self._observations(key, frozenset(known))

    def _observations(
        self, key: str, known: frozenset[date] | None = None
    ) -> Iterator[FetchResult]:
        group = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        vd_results, dates = self._vintage_dates(key, group)
        if known is not None and known == set(dates):
            return
        yield from vd_results
        windows = vintage_windows(dates, VINTAGES_PER_WINDOW)
        for w, (start, end) in enumerate(windows):
            yield from self._window(key, group, w, len(windows), start, end)

    def _window(
        self, key: str, group: str, window: int, windows: int, start: str, end: str
    ) -> Iterator[FetchResult]:
        offset, page, pages = 0, 0, 1
        while page < pages:
            params = {
                "series_id": key,
                "realtime_start": start,
                "realtime_end": end,
                "output_type": "1",
                "limit": str(PAGE_LIMIT),
                "offset": str(offset),
                "sort_order": "asc",
            }
            r = self._get("series/observations", key, "observations", params)
            count = _json(r).get("count")
            if not isinstance(count, int):
                raise ParseError(f"{key}: observations answer has no integer count")
            pages = max(1, -(-count // PAGE_LIMIT))
            extra = {
                "fetch_group": group,
                "page": str(page),
                "pages": str(pages),
                "window": str(window),
                "windows": str(windows),
                "window_start": start,
            }
            yield FetchResult(
                source_code=r.source_code,
                request_key=r.request_key,
                kind=r.kind,
                payload=r.payload,
                content_type=r.content_type,
                fetched_at=r.fetched_at,
                status="ok" if count else "empty",
                request={**r.request, **extra},
            )
            page += 1
            offset += PAGE_LIMIT

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind == "vintagedates":
            doc = _json(result)
            if not isinstance(doc.get("vintage_dates"), list):
                raise ParseError(f"{result.request_key}: no 'vintage_dates' list")
            days = [_day(d, "vintage_dates") for d in doc["vintage_dates"]]
            return pa.table({"vintage_day": pa.array(days, pa.date32())})
        if result.kind == "observations":
            return self._parse_observations(result)
        if result.kind == "meta":
            return self._parse_meta(result)
        if result.kind == "release_dates":
            return self._parse_release_dates(result)
        raise ParseError(f"unknown FRED kind {result.kind!r}")

    def _parse_observations(self, result: FetchResult) -> pa.Table:
        doc = _json(result)
        obs = doc.get("observations")
        if not isinstance(obs, list):
            raise ParseError(f"{result.request_key}: no 'observations' list")
        key = result.request_key
        freq = self.frequency.get(key)
        if freq is None:
            raise ParseError(f"{key}: frequency unknown (not in the catalogue)")
        rows = []
        for o in obs:
            if not isinstance(o, dict) or not {"date", "value", "realtime_start"} <= set(o):
                raise ParseError(f"{key}: observation without date/value/realtime_start: {o!r}")
            period_start = _day(o["date"], f"{key}.date")
            end = _day(o.get("realtime_end", REALTIME_END), f"{key}.realtime_end")
            raw = o["value"]
            if raw == "." or str(raw).strip().lower() == "nan":
                value, status = None, "withdrawn"
            else:
                try:
                    value, status = float(raw), "ok"
                except (TypeError, ValueError) as exc:
                    raise ParseError(f"{key}: value {raw!r} is not a number") from exc
            rows.append(
                {
                    "source_code": SOURCE,
                    "provider_key": key,
                    "period_start": period_start,
                    "period": _period_label(period_start, freq),
                    "frequency": freq,
                    "value": value,
                    "status": status,
                    "vintage_day": _day(o["realtime_start"], f"{key}.realtime_start"),
                    "vintage_end": None if end == _OPEN_END else end,
                    "vintage_label": None,
                    "curve_id": None,
                    "tenor_months": None,
                }
            )
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)

    def _parse_meta(self, result: FetchResult) -> pa.Table:
        doc = _json(result)
        series = doc.get("seriess")
        if not isinstance(series, list) or not series or not isinstance(series[0], dict):
            raise ParseError(f"{result.request_key}: no 'seriess' list")
        s = series[-1]  # latest real-time version of the metadata
        if "id" not in s or "title" not in s:
            raise ParseError(f"{result.request_key}: series metadata without id/title")
        notes = s.get("notes") or ""
        row = {
            "source_code": SOURCE,
            "provider_key": s["id"],
            "title": s["title"],
            "unit": s.get("units"),
            "frequency": _FREQ.get(s.get("frequency_short", ""), s.get("frequency_short")),
            "seasonal_adjustment": s.get("seasonal_adjustment_short"),
            "redistribution": "restricted" if _COPYRIGHT.search(notes) else "open",
        }
        return pa.Table.from_pylist([row], schema=RAW_META_SCHEMA)

    def _parse_release_dates(self, result: FetchResult) -> pa.Table:
        doc = _json(result)
        items = doc.get("release_dates")
        if not isinstance(items, list):
            raise ParseError(f"{result.request_key}: no 'release_dates' list")
        rows = []
        for it in items:
            if not isinstance(it, dict) or "date" not in it:
                raise ParseError(f"{result.request_key}: release date without date: {it!r}")
            rows.append(
                {
                    "source_code": SOURCE,
                    "provider_release_id": str(it.get("release_id", result.request_key)),
                    "release_day": _day(it["date"], "release_dates.date"),
                }
            )
        return pa.Table.from_pylist(rows, schema=RAW_RELEASE_DATES_SCHEMA)
