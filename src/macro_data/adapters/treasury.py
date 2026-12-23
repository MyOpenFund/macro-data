"""US Treasury daily par and real yield curves (spec §7, §17 B1; plan Task 14).

The official XML feed, one file per year: ``daily_treasury_yield_curve`` (par, from 1990) and
``daily_treasury_real_yield_curve`` (real, from 2003). One row per observation day and tenor;
``provider_key`` = ``par:<tenor>`` / ``real:<tenor>`` (one provider series per tenor), ``curve_id``
= ``us_ust_par`` / ``us_ust_real``. A tenor absent on a day is absent (never zero). Quotes are taken
at or near 15:30 New York: ``observed_at``. The publication time (18:00 New York the same day) is
the build's release rule ``treasury.yield_curve``; the point is tier B from our first capture, and
the backfilled history seen in that first capture is tier C (low revision risk).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = ["BASE_URL", "DATASETS", "TreasuryAdapter", "tenor_label"]

BASE_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
SOURCE = "treasury"
RATE_PER_MIN = 20
DATASETS = {
    "par": ("daily_treasury_yield_curve", "BC_", "us_ust_par"),
    "real": ("daily_treasury_real_yield_curve", "TC_", "us_ust_real"),
}
# First year the site serves each curve (an earlier one is a 404; checked live, 2026-12-23).
FIRST_YEAR = {"par": 1990, "real": 2003}
OBSERVED_TIME = time(15, 30)
NY = ZoneInfo("America/New_York")
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata",
    "d": "http://schemas.microsoft.com/ado/2007/08/dataservices",
}
_TENOR = re.compile(r"^(\d+)(?:_(\d+))?(MONTH|YEAR)$")
# Fields the feed carries that are not tenors.
_IGNORED = {"Id", "DailyTreasuryRealYieldCurveRateDataId", "NEW_DATE", "BC_30YEARDISPLAY"}


def tenor_months(field: str, prefix: str) -> float:
    """``BC_1_5MONTH`` → 1.5, ``BC_10YEAR`` → 120.0; ParseError for an unknown field."""
    m = _TENOR.match(field[len(prefix) :]) if field.startswith(prefix) else None
    if m is None:
        raise ParseError(f"unknown Treasury field {field!r}: layout changed?")
    n = float(m.group(1)) + (float("0." + m.group(2)) if m.group(2) else 0.0)
    return n * 12 if m.group(3) == "YEAR" else n


def tenor_label(months: float) -> str:
    """120 → ``10y``, 1.5 → ``1_5m``, 3 → ``3m``."""
    if months >= 12 and months % 12 == 0:
        return f"{int(months // 12)}y"
    return f"{months:g}".replace(".", "_") + "m"


class TreasuryAdapter:
    source_code = SOURCE

    def __init__(self, client: RateLimitedClient | None = None, base_url: str = BASE_URL):
        self._client = client
        self.base_url = base_url

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=RATE_PER_MIN)
        return self._client

    def snapshot_scope(self, result: FetchResult) -> str:
        """A year file is a full snapshot of its own year only."""
        return result.request_key

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind not in DATASETS:
            raise ValueError(f"unknown Treasury kind {request.kind!r}")
        dataset = DATASETS[request.kind][0]
        for year in request.keys:
            if not re.fullmatch(r"\d{4}", year):
                raise ValueError(f"Treasury keys are years, got {year!r}")
            if int(year) < FIRST_YEAR[request.kind]:
                continue  # a load asks both curves for the same years
            params = {"data": dataset, "field_tdr_date_value": year}
            resp = self._http().get(self.base_url, params=params)
            yield FetchResult(
                source_code=SOURCE,
                request_key=f"{request.kind}:{year}",
                kind=request.kind,
                payload=resp.content,
                content_type=resp.headers.get("content-type", "application/xml"),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request=params,
            )

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind not in DATASETS:
            raise ParseError(f"unknown Treasury kind {result.kind!r}")
        _dataset, prefix, curve_id = DATASETS[result.kind]
        try:
            root = ET.fromstring(result.payload)
        except ET.ParseError as exc:
            raise ParseError(f"{result.request_key}: not XML") from exc
        if root.tag != f"{{{_NS['a']}}}feed":
            raise ParseError(f"{result.request_key}: not an Atom feed")
        rows = []
        for props in root.iterfind("a:entry/a:content/m:properties", _NS):
            fields = {el.tag.split("}", 1)[1]: el for el in props}
            day_el = fields.get("NEW_DATE")
            if day_el is None or not day_el.text:
                raise ParseError(f"{result.request_key}: entry without NEW_DATE")
            try:
                day = date.fromisoformat(day_el.text[:10])
            except ValueError as exc:
                raise ParseError(f"{result.request_key}: bad date {day_el.text!r}") from exc
            observed = datetime.combine(day, OBSERVED_TIME, tzinfo=NY).astimezone(UTC)
            for name, el in fields.items():
                if name in _IGNORED:
                    continue
                months = tenor_months(name, prefix)
                if el.get(f"{{{_NS['m']}}}null") == "true" or not (el.text or "").strip():
                    continue  # a tenor missing that day is absent, never zero
                try:
                    value = float(el.text)
                except ValueError as exc:
                    raise ParseError(f"{result.request_key}: {name} {el.text!r}") from exc
                rows.append(
                    {
                        "source_code": SOURCE,
                        "provider_key": f"{result.kind}:{tenor_label(months)}",
                        "period_start": day,
                        "period": day.isoformat(),
                        "frequency": "D",
                        "value": value,
                        "status": "ok",
                        "vintage_day": None,
                        "vintage_end": None,
                        "vintage_label": None,
                        "curve_id": curve_id,
                        "tenor_months": months,
                        "observed_at": observed,
                    }
                )
        if not rows and root.find("a:entry", _NS) is not None:
            raise ParseError(f"{result.request_key}: entries but no value: layout changed?")
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)
