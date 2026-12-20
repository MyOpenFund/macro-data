"""Philadelphia Fed: Real-Time Data Set (RTDSM) and Survey of Professional Forecasters (SPF)
(spec §7, §17 B2; plan Task 15).

- ``rtdsm``: one workbook per variable (e.g. ``routputqvqd``), one column per vintage
  (``ROUTPUT65Q4``), one row per period (``1947:Q1``), ``#N/A`` where a period did not exist yet.
  RTDSM vintages reflect the data as of the middle of the vintage quarter; ``vintage_day`` is the
  last day of the quarter's middle month (conservative: later than the documented mid-month
  date), known at its end of day, New York (basis ``vintage_month_end``).
- ``spf``: one workbook per statistic (``medianlevel``), one sheet per variable, columns
  ``<VAR>1``…``<VAR>6`` (1 = the quarter before the survey, 2 = the survey quarter, then the next
  quarters). ``provider_key`` = ``spf:<VAR>:<h>``, ``period`` = the target quarter. Per spec §17 B2
  a round is known at its official **News Release Date** (end of day New York, basis
  ``release_calendar``), never at its deadline; rounds before 1990 Q2 have no stated date and are
  left out.
- ``release_dates``: the official table ``spf-release-dates.txt`` (survey, true deadline, news
  release date; asterisks mark notes).
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = ["PhillyAdapter", "parse_release_dates", "rtdsm_vintage_day"]

RTDSM_URL = (
    "https://www.philadelphiafed.org/-/media/frbp/assets/surveys-and-data/real-time-data/"
    "data-files/xlsx/{key}.xlsx"
)
SPF_URL = (
    "https://www.philadelphiafed.org/-/media/frbp/assets/surveys-and-data/"
    "survey-of-professional-forecasters/historical-data/{key}.xlsx"
)
DATES_URL = (
    "https://www.philadelphiafed.org/-/media/FRBP/Assets/Surveys-And-Data/"
    "survey-of-professional-forecasters/spf-release-dates.txt"
)
RATE_PER_MIN = 10
# Catalogued SPF variables (catalog/surveys.toml) and horizons (h = 1 is the jump-off history).
SPF_VARIABLES = ("RGDP", "CPI", "UNEMP", "CORECPI")
SPF_HORIZONS = (1, 2, 3, 4, 5, 6)  # 1 = the jump-off quarter, used for survey growth
_VINTAGE = re.compile(r"^[A-Z_]+?(\d{2})(?:Q([1-4])|M(\d{1,2}))$")
_PERIOD = re.compile(r"^(\d{4}):(?:Q([1-4])|(\d{2}))$")
_DATE_ROW = re.compile(
    r"^\s*(\d{4})?\s*Q([1-4])\s+(\d{1,2}/\d{1,2}/\d{2})\**\s+(\d{1,2}/\d{1,2}/\d{2})\**\s*$"
)


def _year(two: str) -> int:
    y = int(two)
    return 1900 + y if y >= 60 else 2000 + y


def rtdsm_vintage_day(label: str) -> date:
    """``ROUTPUT65Q4`` → 1965-11-30 (last day of the quarter's middle month)."""
    m = _VINTAGE.match(label)
    if not m:
        raise ParseError(f"unknown RTDSM vintage column {label!r}")
    y = _year(m.group(1))
    month = 3 * int(m.group(2)) - 1 if m.group(2) else int(m.group(3))
    nxt = date(y + (month == 12), month % 12 + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def _rtdsm_period(label: str) -> tuple[date, str, str]:
    m = _PERIOD.match(str(label).strip())
    if not m:
        raise ParseError(f"unknown RTDSM period {label!r}")
    y = int(m.group(1))
    if m.group(2):
        q = int(m.group(2))
        return date(y, 3 * q - 2, 1), f"{y}Q{q}", "Q"
    mo = int(m.group(3))
    return date(y, mo, 1), f"{y}-{mo:02d}", "M"


def parse_release_dates(payload: bytes) -> dict[str, date]:
    """``{"1990Q2": 1990-08-31, …}``: News Release Date per survey round."""
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ParseError("SPF release dates: not UTF-8 text") from exc
    if "News Release Date" not in text:
        raise ParseError("SPF release dates: header 'News Release Date' not found")
    out: dict[str, date] = {}
    year = None
    for line in text.splitlines():
        m = _DATE_ROW.match(line)
        if not m:
            continue
        if m.group(1):
            year = int(m.group(1))
        if year is None:
            raise ParseError(f"SPF release dates: quarter before any year: {line!r}")
        out[f"{year}Q{m.group(2)}"] = datetime.strptime(m.group(4), "%m/%d/%y").date()
    if not out:
        raise ParseError("SPF release dates: no row read: layout changed?")
    return out


def _workbook(payload: bytes, what: str):
    import openpyxl

    try:
        return openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - any unreadable workbook is a layout change
        raise ParseError(f"{what}: not a readable xlsx workbook") from exc


def _num(v, what: str) -> float | None:
    if v is None or (isinstance(v, str) and v.strip() in ("#N/A", "", "NA")):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    raise ParseError(f"{what}: cell {v!r} is not a number")


def _row(source: str, key: str, start: date, label: str, freq: str, value: float, **kw) -> dict:
    row = {
        "source_code": source,
        "provider_key": key,
        "period_start": start,
        "period": label,
        "frequency": freq,
        "value": value,
        "status": "ok",
        "vintage_day": None,
        "vintage_end": None,
        "vintage_label": None,
        "curve_id": None,
        "tenor_months": None,
        "observed_at": None,
    }
    row.update(kw)
    return row


class PhillyAdapter:
    """Kinds ``rtdsm`` (source ``philly_rtdsm``), ``spf`` and ``release_dates`` (``philly_spf``).

    ``release_dates`` (``{"1990Q2": date}``) must be given to parse ``spf`` workbooks: the caller
    reads them from the archived official table.
    """

    def __init__(
        self,
        source_code: str = "philly_rtdsm",
        client: RateLimitedClient | None = None,
        *,
        release_dates: Mapping[str, date] | None = None,
        variables: tuple[str, ...] = SPF_VARIABLES,
        horizons: tuple[int, ...] = SPF_HORIZONS,
    ) -> None:
        if source_code not in ("philly_rtdsm", "philly_spf"):
            raise ValueError(f"unknown Philadelphia Fed source {source_code!r}")
        self.source_code = source_code
        self._client = client
        self.release_dates = dict(release_dates or {})
        self.variables = variables
        self.horizons = horizons

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(self.source_code, rate_per_min=RATE_PER_MIN)
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind == "release_dates":
            urls = [("spf-release-dates", DATES_URL)]
        elif request.kind == "rtdsm":
            urls = [(k, RTDSM_URL.format(key=k)) for k in request.keys]
        elif request.kind == "spf":
            urls = [(k, SPF_URL.format(key=k)) for k in request.keys]
        else:
            raise ValueError(f"unknown Philadelphia Fed kind {request.kind!r}")
        for key, url in urls:
            resp = self._http().get(url)
            yield FetchResult(
                source_code=self.source_code,
                request_key=key,
                kind=request.kind,
                payload=resp.content,
                content_type=resp.headers.get("content-type", ""),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request={"url": url},
            )

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind == "rtdsm":
            return self._rtdsm(result)
        if result.kind == "spf":
            return self._spf(result)
        if result.kind == "release_dates":
            dates = parse_release_dates(result.payload)
            # a fetch run reads the dates table before the workbooks: keep the newest table
            self.release_dates = dict(dates)
            return pa.table(
                {"round": list(dates), "release_day": pa.array(list(dates.values()), pa.date32())}
            )
        raise ParseError(f"unknown Philadelphia Fed kind {result.kind!r}")

    def _rtdsm(self, result: FetchResult) -> pa.Table:
        wb = _workbook(result.payload, result.request_key)
        ws = wb[wb.sheetnames[0]]
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header or str(header[0]).strip().upper() != "DATE":
            raise ParseError(f"{result.request_key}: first header cell is not DATE")
        if any(h is None for h in header[1:]):
            raise ParseError(f"{result.request_key}: blank vintage column header")
        vintages = [(str(h), rtdsm_vintage_day(str(h))) for h in header[1:]]
        var = re.sub(r"\d{2}(?:Q[1-4]|M\d{1,2})$", "", vintages[0][0]) if vintages else ""
        out = []
        for r in rows:
            if r[0] is None:
                continue
            start, label, freq = _rtdsm_period(r[0])
            for (name, vday), cell in zip(vintages, r[1:], strict=False):
                value = _num(cell, f"{result.request_key} {label} {name}")
                if value is None:
                    continue
                out.append(
                    _row(
                        "philly_rtdsm",
                        var,
                        start,
                        label,
                        freq,
                        value,
                        vintage_day=vday,
                        vintage_label=name,
                    )
                )
        if not out:
            raise ParseError(f"{result.request_key}: no observation")
        return pa.Table.from_pylist(out, schema=RAW_OBS_SCHEMA)

    def _spf(self, result: FetchResult) -> pa.Table:
        if not self.release_dates:
            raise ParseError("SPF workbooks need the official release dates (none archived)")
        wb = _workbook(result.payload, result.request_key)
        out = []
        missing = [v for v in self.variables if v not in wb.sheetnames]
        if missing:
            raise ParseError(f"{result.request_key}: sheets {missing} not found: layout changed?")
        for sheet in self.variables:  # other sheets have other layouts and are not catalogued
            ws = wb[sheet]
            rows = ws.iter_rows(values_only=True)
            header = [str(h) if h is not None else "" for h in (next(rows, None) or ())]
            if header[:2] != ["YEAR", "QUARTER"]:
                raise ParseError(f"{result.request_key}/{sheet}: header is not YEAR, QUARTER")
            horizons = [
                (i, int(h[len(sheet) :]))
                for i, h in enumerate(header)
                if h.startswith(sheet)
                and h[len(sheet) :].isdigit()
                and int(h[len(sheet) :]) in self.horizons
            ]
            if len(horizons) != len(self.horizons):
                raise ParseError(f"{result.request_key}/{sheet}: no {sheet}1..{sheet}6 column")
            for r in rows:
                if r[0] is None:
                    continue
                year, quarter = int(r[0]), int(r[1])
                released = self.release_dates.get(f"{year}Q{quarter}")
                if released is None:
                    continue  # no official release date (before 1990 Q2): left out (spec §17 B2)
                for i, h in horizons:
                    value = _num(r[i], f"{result.request_key}/{sheet} {year}Q{quarter}")
                    if value is None:
                        continue
                    idx = year * 4 + (quarter - 1) + (h - 2)
                    ty, tq = divmod(idx, 4)
                    out.append(
                        _row(
                            "philly_spf",
                            f"spf:{sheet}:{h}",
                            date(ty, 3 * (tq + 1) - 2, 1),
                            f"{ty}Q{tq + 1}",
                            "Q",
                            value,
                            vintage_day=released,
                            vintage_label=f"{year}Q{quarter}",
                        )
                    )
        if not out:
            raise ParseError(f"{result.request_key}: no observation")
        return pa.Table.from_pylist(out, schema=RAW_OBS_SCHEMA)
