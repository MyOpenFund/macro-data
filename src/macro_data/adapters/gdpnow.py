"""Atlanta Fed GDPNow archive workbook (spec §17 S8; plan Task 17).

GDPNow is in ALFRED (``GDPNOW``) from 2016-05-17 only. The Atlanta Fed workbook
``GDPTrackingModelDataAndForecasts.xlsx`` keeps, in sheet ``TrackingArchives``, the real-time
nowcasts since 2014 Q2 (columns ``Forecast Date``, ``Quarter being forecasted`` and
``GDP Nowcast``). ``TrackingDeepArchives`` (2011 Q3 – 2014 Q1) holds backcasts, not real-time
values, and is never read. Rows: ``provider_key`` = ``gdpnow:gdp``, ``period`` = the target
quarter, ``vintage_day`` = the forecast date; known at the end of that day, New York.
The catalogue serves the series from this workbook only for vintages before ALFRED's.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = ["GdpNowArchiveAdapter", "URL"]

SOURCE = "atlanta_gdpnow"
URL = (
    "https://www.atlantafed.org/-/media/Project/Atlanta/FRBA/Documents/research-and-data/data/"
    "gdpnow/GDPTrackingModelDataAndForecasts.xlsx"
)
SHEET = "TrackingArchives"
RATE_PER_MIN = 2


def _day(v, what: str) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    raise ParseError(f"GDPNow {what}: {v!r} is not a date")


class GdpNowArchiveAdapter:
    source_code = SOURCE

    def __init__(self, client: RateLimitedClient | None = None, url: str = URL):
        self._client = client
        self.url = url

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=RATE_PER_MIN)
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind != "workbook":
            raise ValueError(f"unknown GDPNow kind {request.kind!r}")
        resp = self._http().get(self.url)
        yield FetchResult(
            source_code=SOURCE,
            request_key="workbook",
            kind="workbook",
            payload=resp.content,
            content_type=resp.headers.get("content-type", ""),
            fetched_at=datetime.now(UTC),
            status="ok" if resp.content else "empty",
            request={"url": self.url},
        )

    def parse(self, result: FetchResult) -> pa.Table:
        import openpyxl

        try:
            wb = openpyxl.load_workbook(io.BytesIO(result.payload), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001 - any unreadable workbook is a layout change
            raise ParseError("GDPNow: not a readable xlsx workbook") from exc
        if SHEET not in wb.sheetnames:
            raise ParseError(f"GDPNow: sheet {SHEET} not found")
        rows_iter = wb[SHEET].iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(rows_iter, ())]
        try:
            i_day = header.index("Forecast Date")
            i_q = header.index("Quarter being forecasted")
            i_v = header.index("GDP Nowcast")
        except ValueError as exc:
            raise ParseError(f"GDPNow: {SHEET} columns changed: {exc}") from exc
        out = []
        for r in rows_iter:
            if r[i_day] is None:
                continue
            day = _day(r[i_day], "Forecast Date")
            qend = _day(r[i_q], "Quarter being forecasted")
            if qend.month not in (3, 6, 9, 12):
                raise ParseError(f"GDPNow: quarter end {qend} is not a quarter end")
            q = qend.month // 3
            value = r[i_v]
            if value is None:
                continue
            if not isinstance(value, (int, float)):
                raise ParseError(f"GDPNow: GDP Nowcast {value!r} is not a number")
            out.append(
                {
                    "source_code": SOURCE,
                    "provider_key": "gdpnow:gdp",
                    "period_start": date(qend.year, 3 * q - 2, 1),
                    "period": f"{qend.year}Q{q}",
                    "frequency": "Q",
                    "value": float(value),
                    "status": "ok",
                    "vintage_day": day,
                    "vintage_end": None,
                    "vintage_label": None,
                    "curve_id": None,
                    "tenor_months": None,
                    "observed_at": None,
                }
            )
        if not out:
            raise ParseError("GDPNow: no nowcast row")
        return pa.Table.from_pylist(out, schema=RAW_OBS_SCHEMA)
