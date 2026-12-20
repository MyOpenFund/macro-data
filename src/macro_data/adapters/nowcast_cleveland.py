"""Cleveland Fed inflation nowcasts (spec §7, §9; plan Task 17).

The official chart files ``nowcast_month.json``, ``nowcast_quarter.json`` and ``nowcast_year.json``
hold, per target period, the daily path of nowcasts until the release (since 2013). Each file is
a list of charts; ``chart.subcaption`` is the target period (``2026-12`` or ``2026:Q4``),
``categories`` the day labels (``12/02``, no year) with release markers between them
(``CPI Nov``: a ``vline`` category, no data point), and ``dataset`` one series per measure:
``CPI Inflation``, ``Core CPI Inflation``, ``PCE Inflation``, ``Core PCE Inflation`` and their
``Actual …`` counterparts.

Rows: ``provider_key`` = ``cleveland:<measure>:<freq>`` (measures ``cpi``, ``core_cpi``, ``pce``,
``core_pce``; freq ``mom``, ``qoq_saar``, ``yoy``), ``period`` = the target period,
``vintage_day`` = the label's date. A day label carries no year: it is the target year, rolled
forward when the labels pass from December to January. A nowcast is known at the end of its
day, New York (``date_end_of_day``, conservative: the nowcast is posted about 10:00), so the
expectation for an 08:30 release is the previous business day's value. ``Actual …`` series are
kept as ``cleveland_actual:…`` for cross-checks only (never a surprise's ``actual``). Empty
strings are absent values. Licence CC BY 4.0, citation in the README.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = ["FILES", "ClevelandNowcastAdapter", "MEASURES"]

SOURCE = "cleveland_nowcast"
BASE = "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting"
FILES = {
    "month": "nowcast_month.json",
    "quarter": "nowcast_quarter.json",
    "year": "nowcast_year.json",
}
FREQ_KEY = {"month": "mom", "quarter": "qoq_saar", "year": "yoy"}
MEASURES = {
    "CPI Inflation": "cpi",
    "Core CPI Inflation": "core_cpi",
    "PCE Inflation": "pce",
    "Core PCE Inflation": "core_pce",
}
RATE_PER_MIN = 6
_DAY = re.compile(r"^(\d{2})/(\d{2})$")
_MONTH_TARGET = re.compile(r"^(\d{4})-(\d{1,2})$")
_QUARTER_TARGET = re.compile(r"^(\d{4}):Q([1-4])$")


def _target(sub: str, kind: str) -> tuple[date, str, str]:
    if kind == "quarter":
        m = _QUARTER_TARGET.match(sub)
        if not m:
            raise ParseError(f"Cleveland quarter target {sub!r}")
        y, q = int(m.group(1)), int(m.group(2))
        return date(y, 3 * q - 2, 1), f"{y}Q{q}", "Q"
    m = _MONTH_TARGET.match(sub)
    if not m:
        raise ParseError(f"Cleveland {kind} target {sub!r}")
    y, mo = int(m.group(1)), int(m.group(2))
    if not 1 <= mo <= 12:
        raise ParseError(f"Cleveland target month {sub!r}")
    return date(y, mo, 1), f"{y}-{mo:02d}", "M"


def _days(labels: list[str], start: date) -> list[date]:
    """Day labels to dates: the target year, rolled forward at each December → January turn.
    The path starts in (or just after) the target period; the dates must increase."""
    out: list[date] = []
    year = start.year
    prev_month = None
    for label in labels:
        m = _DAY.match(label)
        if not m:
            raise ParseError(f"Cleveland day label {label!r}")
        month, day = int(m.group(1)), int(m.group(2))
        if prev_month is None and month < start.month:
            year += 1  # a December target whose path starts in January
        elif prev_month is not None and month < prev_month:
            year += 1
        prev_month = month
        try:
            d = date(year, month, day)
        except ValueError as exc:
            raise ParseError(f"Cleveland day label {label!r} in {year}") from exc
        if out and d <= out[-1]:
            raise ParseError(f"Cleveland day labels do not increase at {label!r}")
        out.append(d)
    if out and not (0 <= (out[0] - start).days <= 200):
        raise ParseError(f"Cleveland path starting {out[0]} for target {start}")
    return out


class ClevelandNowcastAdapter:
    source_code = SOURCE

    def __init__(self, client: RateLimitedClient | None = None, base_url: str = BASE):
        self._client = client
        self.base_url = base_url

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=RATE_PER_MIN)
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind not in FILES:
            raise ValueError(f"unknown Cleveland kind {request.kind!r}")
        url = f"{self.base_url}/{FILES[request.kind]}"
        resp = self._http().get(url, params={"sc_lang": "en"})
        yield FetchResult(
            source_code=SOURCE,
            request_key=request.kind,
            kind=request.kind,
            payload=resp.content,
            content_type=resp.headers.get("content-type", "application/json"),
            fetched_at=datetime.now(UTC),
            status="ok" if resp.content else "empty",
            request={"url": url},
        )

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind not in FILES:
            raise ParseError(f"unknown Cleveland kind {result.kind!r}")
        try:
            charts = json.loads(result.payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ParseError(f"{result.kind}: not JSON") from exc
        if not isinstance(charts, list) or not charts:
            raise ParseError(f"{result.kind}: not a list of charts")
        freq_key = FREQ_KEY[result.kind]
        rows = []
        for chart in charts:
            try:
                sub = chart["chart"]["subcaption"]
                cats = chart["categories"][0]["category"]
                datasets = chart["dataset"]
            except (KeyError, IndexError, TypeError) as exc:
                raise ParseError(
                    f"{result.kind}: chart without subcaption/categories/dataset"
                ) from exc
            start, period, freq = _target(str(sub), result.kind)
            labels = [c["label"] for c in cats if not c.get("vline")]
            days = _days(labels, start)
            names = {d.get("seriesname") for d in datasets}
            if not set(MEASURES) <= names:
                raise ParseError(f"{result.kind} {sub}: measures missing: {set(MEASURES) - names}")
            for ds in datasets:
                name = ds["seriesname"]
                actual = name.startswith("Actual ")
                measure = MEASURES.get(name[len("Actual ") :] if actual else name)
                if measure is None:
                    raise ParseError(f"{result.kind} {sub}: unknown series {name!r}")
                data = ds.get("data", [])
                if len(data) != len(days):
                    raise ParseError(
                        f"{result.kind} {sub} {name}: {len(data)} points, {len(days)} days"
                    )
                prefix = "cleveland_actual" if actual else "cleveland"
                for d, point in zip(days, data, strict=True):
                    raw = str(point.get("value", "")).strip()
                    if raw == "":
                        continue
                    try:
                        value = float(raw)
                    except ValueError as exc:
                        raise ParseError(f"{result.kind} {sub} {name}: {raw!r}") from exc
                    rows.append(
                        {
                            "source_code": SOURCE,
                            "provider_key": f"{prefix}:{measure}:{freq_key}",
                            "period_start": start,
                            "period": period,
                            "frequency": freq,
                            "value": value,
                            "status": "ok",
                            "vintage_day": d,
                            "vintage_end": None,
                            "vintage_label": None,
                            "curve_id": None,
                            "tenor_months": None,
                            "observed_at": None,
                        }
                    )
        if not rows:
            raise ParseError(f"{result.kind}: no nowcast value")
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)
