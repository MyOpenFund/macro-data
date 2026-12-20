"""Official release calendars: BLS, BEA, Eurostat (spec §7; plan Task 16).

Each calendar is an iCalendar file (stdlib parsing of VEVENT ``DTSTART``/``SUMMARY``). Only the
releases mapped in ``MAPPINGS`` are kept; the others are counted, not stored. A mapped event
gives ``release_id`` (``<provider>.<release>``, as in the catalogue and ``calendar/rules.toml``),
the release ``round``, the scheduled day and time (UTC; null when the calendar gives a date only)
and the reference period when the title states it (BEA).

BLS refuses scripted clients that do not identify themselves by a contact e-mail: the BLS
calendar is fetched with the User-Agent set to ``MACRO_DATA_CONTACT_EMAIL`` (the operator's
choice, never in the repo); without it the fetch is refused here with a clear message, and BLS
release dates come from FRED (``fred/release/dates``) with the 08:30 rule.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

import pyarrow as pa

from macro_data.adapters.base import FetchRequest, MissingKeyError, ParseError
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = [
    "CONTACT_ENV",
    "CalendarAdapter",
    "MAPPINGS",
    "RAW_CALENDAR_SCHEMA",
    "URLS",
    "parse_ics",
]

CONTACT_ENV = "MACRO_DATA_CONTACT_EMAIL"
RATE_PER_MIN = 10
URLS = {
    "bls": ("bls_calendar", ["https://www.bls.gov/schedule/news_release/bls.ics"]),
    "bea": (
        "bea_calendar",
        ["https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"],
    ),
    "eurostat": (
        "eurostat_calendar",
        [
            f"https://ec.europa.eu/eurostat/o/calendars/eventsIcal?theme={t}&category=1&lang=en"
            for t in (2, 3, 4)  # economy and finance; population (unemployment); industry
        ],
    ),
}
# (calendar, title pattern) -> (release_id, round). First match wins.
MAPPINGS: dict[str, list[tuple[re.Pattern, str, str]]] = {
    "bls": [
        (re.compile(r"^Consumer Price Index$"), "bls.cpi", "single"),
        (re.compile(r"^Employment Situation$"), "bls.employment_situation", "single"),
    ],
    "bea": [
        (re.compile(r"^GDP \(Advance Estimate\)"), "bea.gdp", "advance"),
        (re.compile(r"^GDP \(Second Estimate\)"), "bea.gdp", "second"),
        (re.compile(r"^GDP \(Third Estimate\)"), "bea.gdp", "third"),
        (re.compile(r"^Personal Income and Outlays"), "bea.personal_income", "single"),
    ],
    "eurostat": [
        (re.compile(r"^Flash estimate inflation euro area$"), "eurostat.hicp", "flash"),
        (re.compile(r"^Inflation \(HICP\)$"), "eurostat.hicp", "final"),
        (
            re.compile(r"^Preliminary flash estimate GDP - EU and euro area$"),
            "eurostat.gdp",
            "preliminary_flash",
        ),
        (
            re.compile(r"^Flash estimate GDP and employment - EU and euro area$"),
            "eurostat.gdp",
            "flash",
        ),
        (re.compile(r"^Unemployment$"), "eurostat.unemployment", "single"),
        (re.compile(r"^Industrial production$"), "eurostat.industrial_production", "single"),
        (re.compile(r"^Retail trade$"), "eurostat.retail_trade", "single"),
    ],
}
# Calendar time-zone ids that are not IANA names.
_TZ_ALIASES = {"US-Eastern": "America/New_York"}

RAW_CALENDAR_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("release_id", pa.string(), nullable=False),
        pa.field("release_name", pa.string(), nullable=False),
        pa.field("round", pa.string(), nullable=False),
        pa.field("scheduled_day", pa.date32(), nullable=False),
        pa.field("scheduled_at", pa.timestamp("us", tz="UTC")),
        pa.field("reference_period", pa.string()),
    ]
)

_ORDINAL_Q = {"1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "January February March April May June July August September October November "
        "December".split()
    )
}


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape(value: str) -> str:
    return (
        value.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";")
    ).replace("\\\\", "\\")


def _dtstart(prop: str, value: str, what: str) -> tuple[date, datetime | None]:
    params = dict(p.split("=", 1) for p in prop.split(";")[1:] if "=" in p)
    try:
        if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value, "%Y%m%d").date(), None
        if value.endswith("Z"):
            at = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        else:
            tzid = params.get("TZID")
            if not tzid:
                raise ParseError(f"{what}: floating DTSTART {value!r} without TZID")
            zone = ZoneInfo(_TZ_ALIASES.get(tzid, tzid))
            at = datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=zone)
    except (ValueError, KeyError) as exc:
        raise ParseError(f"{what}: bad DTSTART {prop}:{value}") from exc
    local_day = at.date()
    return local_day, at.astimezone(UTC)


def _reference_period(title: str) -> str | None:
    """``…, 1st Quarter 2026`` → ``2026Q1``; ``…, November 2025`` → ``2025-11``; else None."""
    m = re.search(r"(1st|2nd|3rd|4th) Quarter(?: and Year)? (\d{4})", title)
    if m:
        return f"{m.group(2)}Q{_ORDINAL_Q[m.group(1)]}"
    m = re.search(r"\b(" + "|".join(_MONTHS) + r") (\d{4})\b", title)
    if m:
        return f"{m.group(2)}-{_MONTHS[m.group(1)]:02d}"
    return None


def parse_ics(payload: bytes, calendar: str, source_code: str, what: str) -> pa.Table:
    """Mapped release events of one iCalendar payload (ParseError on an unknown layout)."""
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"{what}: not UTF-8") from exc
    lines = _unfold(text)
    if not lines or lines[0].strip() != "BEGIN:VCALENDAR":
        raise ParseError(f"{what}: not an iCalendar file")
    rows, event, n_events = [], None, 0
    for line in lines:
        line = line.strip()
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT":
            n_events += 1
            if "DTSTART" not in event or "SUMMARY" not in event:
                raise ParseError(f"{what}: event without DTSTART or SUMMARY")
            title = _unescape(event["SUMMARY"][1]).strip()
            for pattern, release_id, rnd in MAPPINGS[calendar]:
                if pattern.search(title):
                    day, at = _dtstart(*event["DTSTART"], what)
                    rows.append(
                        {
                            "source_code": source_code,
                            "release_id": release_id,
                            "release_name": title,
                            "round": rnd,
                            "scheduled_day": day,
                            "scheduled_at": at,
                            "reference_period": _reference_period(title),
                        }
                    )
                    break
            event = None
        elif event is not None and ":" in line:
            prop, value = line.split(":", 1)
            event[prop.split(";", 1)[0]] = (prop, value)
    if n_events == 0:
        raise ParseError(f"{what}: calendar without events: layout changed?")
    return pa.Table.from_pylist(rows, schema=RAW_CALENDAR_SCHEMA)


class CalendarAdapter:
    def __init__(
        self,
        kind: Literal["bls", "bea", "eurostat"],
        client: RateLimitedClient | None = None,
        *,
        contact: str | None = None,
    ) -> None:
        if kind not in URLS:
            raise ValueError(f"unknown calendar {kind!r}")
        self.kind = kind
        self.source_code = URLS[kind][0]
        self._client = client
        self._contact = contact

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            agent = None
            if self.kind == "bls":
                agent = self._contact or os.environ.get(CONTACT_ENV)
                if not agent:
                    raise MissingKeyError(
                        f"{CONTACT_ENV} is not set: BLS serves its calendar only to clients that "
                        "identify themselves by a contact e-mail; BLS dates then come from FRED"
                    )
            self._client = client(self.source_code, rate_per_min=RATE_PER_MIN, user_agent=agent)
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        for i, url in enumerate(URLS[self.kind][1]):
            resp = self._http().get(url)
            yield FetchResult(
                source_code=self.source_code,
                request_key=f"{self.kind}:{i}",
                kind="calendar",
                payload=resp.content,
                content_type=resp.headers.get("content-type", "text/calendar"),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request={"url": url},
            )

    def parse(self, result: FetchResult) -> pa.Table:
        return parse_ics(result.payload, self.kind, self.source_code, result.request_key)
