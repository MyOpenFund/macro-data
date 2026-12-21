"""SDMX-REST adapters over plain HTTP + SDMX-CSV (spec §7; plan Task 12).

The PR 2 spike chose SDMX-CSV over ``httpx`` instead of ``pysdmx`` (ledger, 2026-12-20): one light
dependency, no workaround per service. Services and their CSV request:

- ECB Data Portal ``https://data-api.ecb.europa.eu/service``: ``format=csvdata``;
- Eurostat ``https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1``: ``format=SDMX-CSV``;
- Bundesbank ``https://api.statistiken.bundesbank.de/rest``: ``Accept:
  application/vnd.sdmx.data+csv;version=1.0.0`` and ``Accept-Language: en``.

A key is ``<dataflow>/<series key>`` and is the ``provider_key``. The frequency and the period
label come from ``TIME_PERIOD`` itself (``2026-11`` monthly, ``2026-Q3`` quarterly, ``2026-12-18``
daily...). A missing value (empty, ``NaN``) is absent. These services keep no vintages: every
fetch is a tier-B capture. ``EcbRtdAdapter`` reads the ECB Real-Time Database with
``includeHistory=true``: each vintage is a set of changed rows with its ``VALID_FROM`` (Economic
Bulletin vintage date) and ``ACTION`` (``Replace`` or ``Delete``). A ``Delete`` with an empty
``VALID_FROM`` is dated by its ``VALID_TO`` (the deletion time; read from live answers, no ECB
document found), unless a ``Replace`` of the same period follows it later the same day (a
reload, no withdrawal); any other row without ``VALID_FROM`` is a ``ParseError``.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Literal

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = ["BASES", "EcbRtdAdapter", "SdmxAdapter", "period_of"]

BASES = {
    "ecb": "https://data-api.ecb.europa.eu/service",
    "eurostat": "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1",
    "bundesbank": "https://api.statistiken.bundesbank.de/rest",
}
RATE_PER_MIN = {"ecb": 30, "eurostat": 10, "bundesbank": 20, "ecb_rtd": 10}
_CSV_ACCEPT = "application/vnd.sdmx.data+csv;version=1.0.0"
_PERIOD = [
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"), "D"),
    (re.compile(r"^(\d{4})-(\d{2})$"), "M"),
    (re.compile(r"^(\d{4})-Q([1-4])$"), "Q"),
    (re.compile(r"^(\d{4})-S([12])$"), "S"),
    (re.compile(r"^(\d{4})-W(\d{2})$"), "W"),
    (re.compile(r"^(\d{4})$"), "A"),
]


def period_of(label: str) -> tuple[date, str, str]:
    """SDMX ``TIME_PERIOD`` → (period start, our label, frequency); ParseError if unknown."""
    label = label.strip()
    for rx, freq in _PERIOD:
        m = rx.match(label)
        if not m:
            continue
        y = int(m.group(1))
        if freq == "D":
            d = date(y, int(m.group(2)), int(m.group(3)))
            return d, d.isoformat(), "D"
        if freq == "M":
            return date(y, int(m.group(2)), 1), f"{y}-{int(m.group(2)):02d}", "M"
        if freq == "Q":
            q = int(m.group(2))
            return date(y, 3 * q - 2, 1), f"{y}Q{q}", "Q"
        if freq == "S":
            s = int(m.group(2))
            return date(y, 6 * s - 5, 1), f"{y}S{s}", "S"
        if freq == "W":
            d = date.fromisocalendar(y, int(m.group(2)), 1)
            return d, d.isoformat(), "W"
        return date(y, 1, 1), str(y), "A"
    raise ParseError(f"unknown SDMX period {label!r}")


def _rows(payload: bytes, what: str) -> list[dict[str, str]]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"{what}: not UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    if "TIME_PERIOD" not in fields or "OBS_VALUE" not in fields:
        raise ParseError(f"{what}: not SDMX-CSV (no TIME_PERIOD/OBS_VALUE column)")
    return list(reader)


def _value(raw: str | None, what: str) -> float | None:
    raw = (raw or "").strip()
    if raw in ("", "NaN", "nan", "."):
        return None
    try:
        v = float(raw)
    except ValueError as exc:
        raise ParseError(f"{what}: value {raw!r} is not a number") from exc
    return None if math.isnan(v) else v


def _obs_row(source: str, key: str, period: str, value: float | None, **extra) -> dict:
    start, label, freq = period_of(period)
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
    row.update(extra)
    return row


class SdmxAdapter:
    """Current values of SDMX series (tier-B captures)."""

    def __init__(
        self,
        provider: Literal["ecb", "eurostat", "bundesbank"],
        client: RateLimitedClient | None = None,
        base_url: str | None = None,
    ) -> None:
        if provider not in BASES:
            raise ValueError(f"unknown SDMX provider {provider!r}")
        self.provider = provider
        self.source_code = provider
        self.base_url = base_url or BASES[provider]
        self._client = client

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(self.provider, rate_per_min=RATE_PER_MIN[self.provider])
        return self._client

    def _request(self, flow: str, key: str) -> tuple[str, dict, dict]:
        url = f"{self.base_url}/data/{flow}/{key}"
        if self.provider == "ecb":
            return url, {"format": "csvdata"}, {}
        if self.provider == "eurostat":
            return url, {"format": "SDMX-CSV"}, {}
        return url, {}, {"Accept": _CSV_ACCEPT, "Accept-Language": "en"}

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind != "data":
            raise ValueError(f"unknown SDMX kind {request.kind!r}")
        for full in request.keys:
            flow, _, key = full.partition("/")
            if not flow or not key:
                raise ValueError(f"SDMX keys are <dataflow>/<series key>, got {full!r}")
            url, params, headers = self._request(flow, key)
            resp = self._http().get(url, params=params, headers=headers)
            yield FetchResult(
                source_code=self.source_code,
                request_key=full,
                kind="data",
                payload=resp.content,
                content_type=resp.headers.get("content-type", "text/csv"),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request={"url": url, **params},
            )

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind != "data":
            raise ParseError(f"unknown SDMX kind {result.kind!r}")
        out = []
        for r in _rows(result.payload, result.request_key):
            value = _value(r.get("OBS_VALUE"), result.request_key)
            if value is None:
                continue
            out.append(_obs_row(self.source_code, result.request_key, r["TIME_PERIOD"], value))
        if not out:
            raise ParseError(f"{result.request_key}: no observation")
        return pa.Table.from_pylist(out, schema=RAW_OBS_SCHEMA)


class EcbRtdAdapter:
    """ECB Real-Time Database: vintages through ``includeHistory=true`` (tier A)."""

    source_code = "ecb_rtd"

    def __init__(self, client: RateLimitedClient | None = None, base_url: str = BASES["ecb"]):
        self.base_url = base_url
        self._client = client

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client("ecb_rtd", rate_per_min=RATE_PER_MIN["ecb_rtd"])
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind != "history":
            raise ValueError(f"unknown RTD kind {request.kind!r}")
        for key in request.keys:
            url = f"{self.base_url}/data/RTD/{key}"
            params = {"format": "csvdata", "includeHistory": "true"}
            resp = self._http().get(url, params=params)
            yield FetchResult(
                source_code="ecb_rtd",
                request_key=key,
                kind="history",
                payload=resp.content,
                content_type=resp.headers.get("content-type", "text/csv"),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request={"url": url, **params},
            )

    def parse(self, result: FetchResult) -> pa.Table:
        rows = _rows(result.payload, result.request_key)
        if rows and not {"ACTION", "VALID_FROM"} <= set(rows[0]):
            raise ParseError(f"{result.request_key}: no ACTION/VALID_FROM: not a history answer")
        # A Delete reloaded later the same day (the ECB deletes and re-adds a period one second
        # apart, live 2026-12-21) is no withdrawal at day granularity: the day ends with the
        # Replace. A Delete with no same-day reload stays a withdrawal.
        reloaded = {
            (r["TIME_PERIOD"], r["VALID_FROM"][:10])
            for r in rows
            if (r.get("ACTION") or "").strip() != "Delete" and r.get("VALID_FROM")
        }
        out = []
        for r in rows:
            action = (r.get("ACTION") or "").strip()
            deleted_at = (r.get("VALID_TO") or "").strip()
            if (
                action == "Delete"
                and not r["VALID_FROM"]
                and deleted_at
                and (r["TIME_PERIOD"], deleted_at[:10]) in reloaded
                and any(
                    x["TIME_PERIOD"] == r["TIME_PERIOD"]
                    and (x.get("VALID_FROM") or "")[:10] == deleted_at[:10]
                    and x["VALID_FROM"] > deleted_at
                    for x in rows
                    if (x.get("ACTION") or "").strip() != "Delete"
                )
            ):
                continue
            stamp = r["VALID_FROM"]
            if not stamp and action == "Delete" and (r.get("VALID_TO") or "").strip():
                # a deletion carries its date in VALID_TO (live answers, 2026-12-21)
                stamp = r["VALID_TO"].strip()
            try:
                vday = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
            except ValueError as exc:
                raise ParseError(f"{result.request_key}: VALID_FROM {r['VALID_FROM']!r}") from exc
            if action == "Delete":
                value, status = None, "withdrawn"
            elif action in ("Replace", "Information", ""):
                value = _value(r.get("OBS_VALUE"), result.request_key)
                status = "ok" if value is not None else "withdrawn"
            else:
                raise ParseError(f"{result.request_key}: unknown ACTION {action!r}")
            out.append(
                _obs_row(
                    "ecb_rtd",
                    result.request_key,
                    r["TIME_PERIOD"],
                    value,
                    status=status,
                    vintage_day=vday,
                    vintage_label=stamp,
                )
            )
        if not out:
            raise ParseError(f"{result.request_key}: no observation")
        return pa.Table.from_pylist(out, schema=RAW_OBS_SCHEMA)
