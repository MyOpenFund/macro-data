"""Eurostat euro-indicators news releases: first published flash values (plan Task 13).

The flash estimates are revised in the datasets, so the value first published lives only in the
news release. This adapter reads, from 2015 on:

- the **HICP flash estimate** (euro area annual rate): ``hicp_flash:headline`` (all items) and
  ``hicp_flash:core`` (excluding energy, food, alcohol & tobacco), monthly;
- the **GDP preliminary flash (t+30, from 2016) and flash (t+45)**: ``gdp_flash:qoq`` (euro
  area, % change on the previous quarter) and ``gdp_flash:yoy`` (on the same quarter of the
  previous year, when the table states it), quarterly. Both rounds use the same provider keys:
  each release is a vintage (``vintage_label`` = release code), the earliest one is the first
  release.

From the lead of every release (``eurostat_leads``), as far back as 2001: ``unemployment:rate``,
``industrial_production:mom`` and ``retail_trade:mom`` (first published changes on the previous
month), and, before 2015, ``hicp_flash:headline`` and ``gdp_flash:qoq`` (then also the first
estimates that preceded the flash). The feed keeps that lead since 2005; older releases come from
the Commission's press corner, listed in ``eurostat_press.txt``.

Kinds:

- ``index``: one page of the euro-indicators Atom feed (key = page number). ``parse`` returns
  ``INDEX_SCHEMA``: release code, title, ``published`` (the official release time, 11:00
  Luxembourg time from 2015 on) and a ``release_type`` guessed from the title and summary
  (``classify``) to choose the releases to fetch; a lead that cannot be read gives its topic, so
  that the whole release is fetched. ``observations`` returns the values of the leads.
- ``press`` (key = reference, e.g. ``STAT/03/24``): one release of 2001-2004.
- ``release`` (key = release code, e.g. ``2-01122026-ap``): fetches the landing page. From March
  2024 the release is the HTML page itself: one ``release_page`` result. Before, the page only
  links the PDF: the English PDF is fetched and archived as one ``release_pdf`` result (the
  landing page URL is kept in ``request``). A page with neither is archived as ``release_page``
  and fails at parse.

``parse`` on a release returns ``RAW_OBS_SCHEMA`` rows with ``vintage_day`` = release day (the
document's own date, checked against the code; ``UNDATED_PDFS`` print none) and
``vintage_label`` = release code. Values are read from the release's table and checked against
the lead sentence and the reference period; any other layout raises ``ParseError``. In a table
with several euro-area rows (EA18/EA19 in 2015, "Euro area 19/20" in January 2023) the row of
the composition in force in the reference period is taken (``ea_composition``), as Eurostat's
moving-composition series do.

**Releases revised in place.** Eurostat overwrites a release it corrects (e.g. 2-30012015-BP,
"This News Release has been revised following an inversion of the data ..."). The value first
published is then lost, and the corrected one was published at an unknown later time: dating it
at the release day would be look-ahead. Such a release is still parsed (a layout change still
raises) but ``parse`` emits no row; ``parse_flags`` returns it in ``RELEASE_FLAGS_SCHEMA`` with
the notice, for the build to report.

PDF text extraction needs ``pypdf`` (imported only when a PDF is parsed).
"""

from __future__ import annotations

import html
import io
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from importlib import resources
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.adapters.eurostat_leads import read_lead, topic_of
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient, client

__all__ = [
    "INDEX_SCHEMA",
    "RELEASE_FLAGS_SCHEMA",
    "EurostatReleasesAdapter",
    "Release",
    "classify",
    "ea_composition",
    "pdf_text",
    "press_codes",
    "read_release",
    "reference_period",
]

SOURCE = "eurostat_releases"
# Eurostat answers HTTP 429 after 15-20 requests at one every 1-2 s (spike, 2026-12-20).
RATE_PER_MIN = 6
PAGE_SIZE = 500
SITE = "https://ec.europa.eu"
FEED_URL = f"{SITE}/eurostat/news/euro-indicators"
PRODUCT_URL = f"{SITE}/eurostat/product"
_PORTLET = "estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK"
_P = f"_{_PORTLET}_"
PRESS_URL = f"{SITE}/commission/presscorner/api/documents"
PRESS_RATE_PER_MIN = 60
FEED_PARAMS = {
    "p_p_id": _PORTLET,
    "p_p_lifecycle": "2",
    "p_p_state": "normal",
    "p_p_mode": "view",
    "p_p_resource_id": "atom",
    "p_p_cacheability": "cacheLevelPage",
    f"{_P}sort": "lastUpdateDate",
    f"{_P}collection": "CAT_PREREL",
}
LUXEMBOURG = ZoneInfo("Europe/Luxembourg")
# PDFs checked by hand to print no release date: dated by their release code (the feed's published
# day agrees). Any other PDF whose date is not read is refused.
UNDATED_PDFS = frozenset({"2-31032021-ap"})
# Series read in the lead of a release, and the releases read there: from 2015 the tables of the
# HICP and GDP flashes are read instead (they also give the core rate).
LEAD_KEYS = {
    "unemployment": ("unemployment:rate", "M"),
    "industrial_production": ("industrial_production:mom", "M"),
    "retail_trade": ("retail_trade:mom", "M"),
    "hicp_flash": ("hicp_flash:headline", "M"),
    "gdp": ("gdp_flash:qoq", "Q"),
}
LEADS_FROM = date(2005, 1, 1)  # the feed keeps no text before
TABLES_FROM = date(2015, 1, 1)
TABLE_TOPICS = frozenset({"hicp_flash", "gdp"})
RELEASE_TIME = time(11, 0)  # Luxembourg
_CORRIGENDUM = re.compile(r"\bcorrigendum\b|\berratum\b", re.I)
# The reference quarter is looked for in the lead only (notes further down name other quarters).
LEAD_CHARS = 2000

INDEX_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("release_code", pa.string(), nullable=False),
        pa.field("title", pa.string()),
        pa.field("published", pa.timestamp("us", tz="UTC"), nullable=False),
        # hicp_flash | gdp_preliminary_flash | gdp_flash | the topic of a lead that cannot be
        # read | null (nothing to fetch)
        pa.field("release_type", pa.string()),
    ]
)

RELEASE_FLAGS_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("release_code", pa.string(), nullable=False),
        pa.field("release_day", pa.date32(), nullable=False),
        pa.field("flag", pa.string(), nullable=False),  # revised_in_place
        pa.field("detail", pa.string()),
    ]
)

_CODE = re.compile(r"^(\d{1,2})-(\d{2})(\d{2})(\d{4})-([a-z]{2})$")
# A few feed codes are irregular (``4-020102015-ap``, ``2-04122008-ap_0``): kept, not dated.
_PRESS_CODE = re.compile(r"^STAT/\d{2}/\d{1,3}$")
_SAFE_CODE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]*$")
_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_MONTH_RX = "|".join(_MONTHS)
_SHORT = {m[:3]: i + 1 for i, m in enumerate(_MONTHS)}
_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
# "Euro area1 annual inflation2 is expected to be -0.6% in January 2015" (2015: footnote digits)
# The month follows the value, except in 2020 ("In May 2020, a month still marked with COVID-19
# containment measures, euro area annual inflation is expected to be 0.1%, down from ...").
_HICP_SENTENCE = re.compile(
    r"annual\s+inflation\d*\s+is\s+expected\s+to\s+be\s+(-?\d+(?:\.\d+)?)\s*%"
    rf"(?:\s+in\s+({_MONTH_RX})\s+(\d{{4}}))?",
    re.I,
)
_HICP_MONTH = [
    re.compile(rf"\bFlash estimate\s*[-\u2013]\s*({_MONTH_RX})\s+(\d{{4}})\b", re.I),
    re.compile(rf"\bIn\s+({_MONTH_RX})\s+(\d{{4}}),", re.I),
]
_QUARTER = re.compile(r"\b(first|second|third|fourth)\s+quarter\s+(?:of\s+)?(\d{4})\b", re.I)
_GDP_FLASH = re.compile(
    r"according\s+to\s+(?:an?\s+)?(preliminary\s+)?flash\s+estimates?\d*\b", re.I
)
_GDP_MOVE = re.compile(
    r"\bGDP\s+(rose|increased|grew|fell|decreased|declined|contracted)\s+by\s+(\d+(?:\.\d+)?)\s*%"
    r"\s+(?:both\s+)?in\s+(?:both\s+)?the\s+euro\s+area",
    re.I,
)
_GDP_STABLE = re.compile(
    r"\bGDP\s+(?:remained\s+stable|was\s+stable|stable)\s+(?:both\s+)?in\s+(?:both\s+)?"
    r"the\s+euro\s+area",
    re.I,
)
_REVISION = re.compile(
    r"(?:this|the)\s+(?:news\s+)?release\s+(?:has|was)\s+(?:been\s+)?"
    r"(?:revised|corrected|amended|updated|replaced|modified)\b[^.]*\.?"
    r"|\b(?:corrigendum|erratum)\b[^.]*\.?",
    re.I,
)
NOTICE_WINDOW = 300  # characters searched around a correction notice for a weights-only statement
_WEIGHTS_ONLY = re.compile(
    r"[^.]*\bweights?\b[^.]*\bcorrect\w*[^.]*\.|[^.]*\bcorrect\w*[^.]*\bweights?\b[^.]*\.",
    re.I,
)
_DOC_DAY = re.compile(rf"^\d+/\d{{4}}\s*[-\u2013]\s*(\d{{1,2}})\s+({_MONTH_RX})\s+(\d{{4}})", re.I)
_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
_MONTH_LABEL = re.compile(rf"({_MON})\.?\s+(\d{{4}}|\d{{2}})\b")
_HICP_HEADER = re.compile(
    rf"(?:Weights?\s*\(\u2030\)\s*)?\d{{4}}((?:\s+{_MON}\.?\s+(?:\d{{4}}|\d{{2}}))+)"
)
# "Fe b": PDF text extraction can cut a month name in two.
_CUT_MONTH = re.compile(r"\b([A-Z][a-z]) ([a-z])\b")
_TOKEN = r"(?:-?\d+(?:\.\d+)?[a-z]*|:)"
_TOKENS = rf"{_TOKEN}(?:\s+{_TOKEN})*"
_HICP_ROWS = {
    "hicp_flash:headline": re.compile(rf"All-items HICP\s+({_TOKENS})"),
    "hicp_flash:core": re.compile(
        rf"(?:>\s*)?(?:All-items excluding:\s*)?energy, food, alcohol (?:&|and) tobacco"
        rf"\s+({_TOKENS})"
    ),
}
_GDP_ANCHOR = re.compile(r"growth rates of GDP in volume", re.I)
_GDP_VALUE = r"(?:-?\d+\.\d+|:)"
_EA_ROW = re.compile(
    rf"(Euro area(?:\s*\(EA(\d{{2}})\)|\s+(\d{{2}}))?|EA(\d{{2}})?)\s*\**\s+"
    rf"({_GDP_VALUE}(?:\s+{_GDP_VALUE})*)"
)
_EU_ROW = re.compile(r"EU\d*\b")
# Euro-area composition by reference period (moving composition).
_EA = [
    (date(2026, 1, 1), 21),
    (date(2023, 1, 1), 20),
    (date(2015, 1, 1), 19),
    (date(2014, 1, 1), 18),
]


# --- helpers ------------------------------------------------------------------------------


def _flat(text: str) -> str:
    return " ".join(text.split())


def press_codes() -> tuple[str, ...]:
    """References of the 2001-2004 releases to fetch from the press corner."""
    raw = (resources.files("macro_data") / "adapters" / "eurostat_press.txt").read_text()
    return tuple(ln for ln in raw.split("\n") if ln and not ln.startswith("#"))


def _lead_row(topic: str, start: date, value: float, day: date, code: str) -> dict:
    key, freq = LEAD_KEYS[topic]
    label = (
        f"{start.year}-{start.month:02d}" if freq == "M" else f"{start.year}Q{start.month // 3 + 1}"
    )
    return {
        "source_code": SOURCE,
        "provider_key": key,
        "period_start": start,
        "period": label,
        "frequency": freq,
        "value": value,
        "status": "ok",
        "vintage_day": day,
        "vintage_end": None,
        "vintage_label": code,
        "curve_id": None,
        "tenor_months": None,
        "observed_at": None,
    }


def _feed_day(published: datetime) -> date:
    """Day a feed entry counts from: the next one when it appeared after the release time (a
    release put back online later that day), so it is never dated before."""
    at = published.astimezone(LUXEMBOURG)
    return at.date() + timedelta(days=at.time() > RELEASE_TIME)


def _code_day(code: str) -> date | None:
    """Release day in a regular code; None for an irregular one (the document's date rules)."""
    if not _SAFE_CODE.match(code):
        raise ParseError(f"unknown release code {code!r}")
    m = _CODE.match(code)
    if m is None:
        return None
    try:
        return date(int(m.group(4)), int(m.group(3)), int(m.group(2)))
    except ValueError as exc:
        raise ParseError(f"release code {code!r} has no valid date") from exc


def reference_period(text: str) -> tuple[date, str, str]:
    """Reference period stated in a release: (period start, label, frequency).

    The month of the HICP flash sentence ("is expected to be 2.6% in February 2024"; else the
    "Flash estimate - May 2020" heading or "In May 2020," before it) or the
    latest quarter named in the lead ("for the fourth quarter of 2018", "In the first quarter
    2021"; the lead also names the year-ago and previous quarters).
    """
    flat = _flat(text)
    m = _HICP_SENTENCE.search(flat)
    if m:
        named = (m.group(2), m.group(3)) if m.group(2) else None
        for rx in _HICP_MONTH:
            if named is None and (h := rx.search(flat[: m.start()])):
                named = (h.group(1), h.group(2))
        if named is None:
            raise ParseError("HICP flash: no reference month stated")
        month, year = _MONTHS.index(named[0].lower()) + 1, int(named[1])
        return date(year, month, 1), f"{year}-{month:02d}", "M"
    quarters = [
        (int(m.group(2)), _QUARTERS[m.group(1).lower()])
        for m in _QUARTER.finditer(flat[:LEAD_CHARS])
    ]
    if quarters:
        year, q = max(quarters)
        return date(year, 3 * q - 2, 1), f"{year}Q{q}", "Q"
    raise ParseError("no reference period (month or quarter) in the release text")


def ea_composition(period_start: date) -> int:
    """Number of euro-area members for a reference period: 18 in 2014 ... 21 from 2026."""
    for since, n in _EA:
        if period_start >= since:
            return n
    raise ParseError(f"no euro-area composition known for {period_start}")


def classify(title: str, summary: str, day: date) -> str | None:
    """Release type of a feed entry: ``hicp_flash``, ``gdp_preliminary_flash``, ``gdp_flash``.

    From the summary's wording. When the truncated summary is a notice instead (HICP
    methodology changes 2025-26, GDP benchmark revision 2024), from the title and the day of the
    month: HICP flashes fall on the 28th-7th (full HICP releases mid-month), GDP preliminary
    flashes (t+30) on the 28th-2nd, flashes (t+45) on the 12th-17th. A guess to choose fetches:
    the release's own text decides at parse.
    """
    s, t = _flat(summary or ""), _flat(title or "")
    if re.search(r"annual\s+inflation\d*\s+is\s+expected\s+to\s+be", s, re.I):
        return "hicp_flash"
    if re.match(r"Euro area annual inflation\b", t, re.I):
        stated = re.search(r"\binflation(?:\s+rate)?\s+(?:was|is|stood)\b", s, re.I)
        return "hicp_flash" if not stated and (day.day >= 28 or day.day <= 7) else None
    gdp_title = re.match(r"GDP\b(?!\s+per\b)|Preliminary flash estimate\b.*\bGDP\b", t, re.I)
    if not gdp_title:
        return None
    m = _GDP_FLASH.search(s)
    if m:
        return "gdp_preliminary_flash" if m.group(1) else "gdp_flash"
    if re.search(r"according\s+to", s, re.I):
        return None  # a regular (t+65) or second estimate
    if re.search(r"preliminary\s+flash", t, re.I):
        return "gdp_preliminary_flash"
    if re.search(r"\bflash\b", t, re.I):
        return "gdp_flash"
    if 12 <= day.day <= 17:
        return "gdp_flash"
    if day.day >= 28 or day.day <= 2:
        return "gdp_preliminary_flash"
    return None


def pdf_text(payload: bytes) -> str:
    """Text of a release PDF (pypdf)."""
    if not payload.startswith(b"%PDF"):
        raise ParseError("release_pdf payload is not a PDF")
    try:
        import pypdf
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError("reading PDF-era Eurostat releases needs pypdf") from exc
    try:
        reader = pypdf.PdfReader(io.BytesIO(payload))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except (pypdf.errors.PyPdfError, ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"unreadable PDF: {type(exc).__name__}") from exc


class _ReleaseHtml(HTMLParser):
    """Text of an HTML release (March 2024 on): table rows become one line, cells spaced."""

    BLOCK = frozenset(
        "p div h1 h2 h3 h4 h5 h6 li ul ol tr table caption section thead tbody tfoot".split()
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.published: str | None = None
        self.found = False
        self._skip = 0
        self._cell = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and a.get("property") == "article:published_time":
            self.published = a.get("content")
        if tag in ("script", "style"):
            self._skip += 1
            return
        if not self.found:
            if tag == "div" and "component-euind-content" in (a.get("class") or "").split():
                self.found = True
            return
        if tag in ("td", "th"):
            self._cell += 1
            self.parts.append(" ")
        elif tag == "br" or tag in self.BLOCK:
            self.parts.append(" " if self._cell else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if not self.found:
            return
        if tag in ("td", "th"):
            self._cell = max(0, self._cell - 1)
            self.parts.append(" ")
        elif tag in self.BLOCK:
            self.parts.append(" " if self._cell else "\n")

    def handle_data(self, data):
        if self.found and not self._skip:
            # source line breaks are layout only: lines come from block tags and table rows
            self.parts.append(re.sub(r"\s+", " ", data))


def _html_release(payload: bytes) -> tuple[datetime, str]:
    try:
        doc = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParseError("release page is not UTF-8") from exc
    p = _ReleaseHtml()
    p.feed(doc)
    p.close()
    if not p.found:
        raise ParseError("no euro-indicator release content in the page (PDF-era landing?)")
    if not p.published:
        raise ParseError("release page without article:published_time")
    try:
        published = datetime.fromisoformat(p.published)
    except ValueError as exc:
        raise ParseError(f"bad published time {p.published!r}") from exc
    if published.tzinfo is None:
        raise ParseError(f"published time without zone {p.published!r}")
    return published.astimezone(UTC), "".join(p.parts).replace("\xa0", " ")


def _lines(text: str) -> list[str]:
    return [ln for ln in (" ".join(raw.split()) for raw in text.splitlines()) if ln]


def _number(token: str, what: str) -> float:
    if token == ":":
        raise ParseError(f"{what}: not available (':')")
    try:
        return float(re.sub(r"[a-z]+$", "", token))
    except ValueError as exc:
        raise ParseError(f"{what}: {token!r} is not a number") from exc


def _doc_day(lines: list[str]) -> date:
    for ln in lines[:15]:
        m = _DOC_DAY.match(ln)
        if m:
            month = _MONTHS.index(m.group(2).lower()) + 1
            return date(int(m.group(3)), month, int(m.group(1)))
    raise ParseError("no release date line ('NN/YYYY - D Month YYYY') in the PDF text")


# --- HICP flash ---------------------------------------------------------------------------


def _split_hicp_header(lines: list[str], anchor: int) -> tuple[int, list] | None:
    """Table header printed one month or year per line (May to August 2019): everything between
    the table's title and its first row, read as one line."""
    for i in range(anchor + 1, min(anchor + 40, len(lines))):
        if lines[i].startswith("All-items HICP"):
            joined = _CUT_MONTH.sub(r"\1\2", " ".join(lines[anchor + 1 : i]))
            m = _HICP_HEADER.fullmatch(joined)
            return (i - 1, _MONTH_LABEL.findall(m.group(1))) if m else None
    return None


def _hicp(lines: list[str], flat: str, start: date) -> tuple[dict[str, float], set[str]]:
    """Headline and core rates of the reference month, and the keys whose rate token carries
    Eurostat's ``rr`` mark (revised due to error correction)."""
    sentence = _HICP_SENTENCE.search(flat)
    anchor = next(
        (i for i, ln in enumerate(lines) if "annual inflation and its components" in ln.lower()),
        None,
    )
    if anchor is None:
        raise ParseError("HICP flash: no 'annual inflation and its components' table")
    header = None
    for i in range(anchor + 1, min(anchor + 15, len(lines))):
        m = _HICP_HEADER.fullmatch(lines[i])
        if m:
            header = (i, _MONTH_LABEL.findall(m.group(1)))
            break
    if header is None:
        header = _split_hicp_header(lines, anchor)
    if header is None:
        raise ParseError("HICP flash: no month header in the table")
    hi, labels = header
    last_mon, last_year = labels[-1]
    year = int(last_year) + (2000 if len(last_year) == 2 else 0)
    if (year, _SHORT[last_mon[:3].lower()]) != (start.year, start.month):
        raise ParseError(f"HICP flash: table ends at {last_mon} {last_year}, release is {start}")
    monthly_rate = len(labels) >= 2 and labels[-1] == labels[-2]
    out = {}
    corrected: set[str] = set()
    for key, rx in _HICP_ROWS.items():
        found = None
        for ln in lines[hi + 1 : hi + 16]:
            m = rx.fullmatch(ln)
            if m:
                found = m.group(1).split()
                break
        if found is None:
            raise ParseError(f"HICP flash: no row for {key}")
        if len(found) != len(labels) + 1:  # weight + one value per header column
            raise ParseError(f"HICP flash: {key} has {len(found)} values for {len(labels)} columns")
        token = found[-2] if monthly_rate else found[-1]
        if token.endswith("rr"):
            corrected.add(key)
        out[key] = _number(token, key)
    if sentence is None or abs(float(sentence.group(1)) - out["hicp_flash:headline"]) > 1e-9:
        raise ParseError("HICP flash: table headline differs from the lead sentence")
    return out, corrected


# --- GDP flash ----------------------------------------------------------------------------


def _gdp(lines: list[str], flat: str, start: date, label: str) -> dict[str, float]:
    anchor = next((i for i, ln in enumerate(lines) if _GDP_ANCHOR.search(ln)), None)
    if anchor is None:
        raise ParseError("GDP flash: no 'growth rates of GDP in volume' table")
    last_q = None
    rows: list[tuple[int | None, list[str]]] = []
    for i in range(anchor + 1, min(anchor + 40, len(lines))):
        ln = lines[i]
        if _EU_ROW.match(ln):  # the end of the euro area rows, read or not
            break
        m = _EA_ROW.fullmatch(ln)
        if m:
            if last_q is None:
                raise ParseError("GDP flash: euro area row before the quarter header")
            n = m.group(2) or m.group(3) or m.group(4)
            rows.append((int(n) if n else None, m.group(5).split()))
            continue
        quarters = re.findall(r"\b(\d{4})Q([1-4])\b", ln)
        if len(quarters) >= 2:
            last_q = f"{quarters[-1][0]}Q{quarters[-1][1]}"
        elif re.fullmatch(r"Q[1-4](?:\s+Q[1-4])+", ln):
            years = re.findall(r"\b(\d{4})\b", lines[i - 1])
            if not years:
                raise ParseError("GDP flash: quarter header without its year line")
            last_q = f"{years[-1]}{ln.split()[-1]}"
    if not rows:
        raise ParseError("GDP flash: no euro area row in the GDP table")
    if last_q != label:
        raise ParseError(f"GDP flash: table ends at {last_q}, release is about {label}")
    expected = ea_composition(start)
    numbered = [r for r in rows if r[0] is not None]
    if numbered and not any(r[0] == expected for r in numbered):
        raise ParseError(f"GDP flash: no EA{expected} row for {label}")
    chosen = [r for r in rows if r[0] in (None, expected)]
    if len(chosen) != 1:
        raise ParseError(f"GDP flash: {len(chosen)} candidate euro area rows")
    values = chosen[0][1]
    if len(values) < 2 or len(values) % 2:
        raise ParseError(f"GDP flash: {len(values)} values in the euro area row")
    out = {"gdp_flash:qoq": _number(values[len(values) // 2 - 1], "gdp_flash:qoq")}
    if values[-1] != ":":
        out["gdp_flash:yoy"] = _number(values[-1], "gdp_flash:yoy")
    # cross-check with the lead sentence, the one that says "according to a ... flash estimate"
    # (the y/y sentence that follows has the same wording)
    flash = _GDP_FLASH.search(flat)
    sentence = flat[flat.rfind(". ", 0, flash.start()) + 1 : flash.end()] if flash else ""
    move, stable = _GDP_MOVE.search(sentence), _GDP_STABLE.search(sentence)
    lead = None
    if move and (stable is None or move.start() < stable.start()):
        sign = (
            -1.0
            if move.group(1).lower() in ("fell", "decreased", "declined", "contracted")
            else 1.0
        )
        lead = sign * float(move.group(2))
    elif stable:
        lead = 0.0
    if lead is not None and abs(lead - out["gdp_flash:qoq"]) > 1e-9:
        raise ParseError(
            f"GDP flash: table q/q {out['gdp_flash:qoq']} differs from the lead {lead}"
        )
    return out


# --- release ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    code: str
    release_type: str
    release_day: date
    period: str
    rows: list[dict] = field(default_factory=list)
    revision_notice: str | None = None
    # "revised_in_place" (values not emitted) or "corrected_weights_only" (values kept)
    revision_kind: str | None = None


def _document_lead(flat: str, day: date) -> tuple[str, date, float] | None:
    """Topic, period and value of a whole release on unemployment, industrial production or
    retail trade; None for any other (HICP and GDP are read from their tables)."""
    flat = flat.split(" Overview ", 1)[-1]  # after the headlines of a web page
    for topic in ("unemployment", "industrial_production", "retail_trade"):
        try:
            return (topic, *read_lead(topic, flat, day))
        except ParseError:
            continue
    return None


def read_release(code: str, text: str, published: datetime | None = None) -> Release:
    """Values of one release from its text (PDF text, or HTML text with ``published``)."""
    code_day = _code_day(code)
    lines = _lines(text)
    flat = _flat(text)
    if published:
        day = published.astimezone(LUXEMBOURG).date()
    elif code in UNDATED_PDFS and code_day is not None:
        day = code_day
    else:
        day = _doc_day(lines)
    if code_day is not None and day != code_day:
        raise ParseError(f"{code}: document dated {day}, code says {code_day}")
    if (lead := _document_lead(flat, day)) is not None:
        topic, start, value = lead
        row = _lead_row(topic, start, value, day, code)
        notice = _REVISION.search(flat)
        return Release(
            code=code,
            release_type=topic,
            release_day=day,
            period=row["period"],
            rows=[] if notice else [row],
            revision_notice=notice.group(0).strip()[:500] if notice else None,
            revision_kind="revised_in_place" if notice else None,
        )
    start, label, freq = reference_period(flat)
    if _HICP_SENTENCE.search(flat) and re.search(r"flash\s+estimate", flat, re.I):
        rtype = "hicp_flash"
        if freq != "M":
            raise ParseError(f"{code}: HICP flash without a reference month")
        values, corrected = _hicp(lines, flat, start)
    elif (m := _GDP_FLASH.search(flat)) and re.search(r"\bGDP\b", flat):
        rtype = "gdp_preliminary_flash" if m.group(1) else "gdp_flash"
        if freq != "Q":
            raise ParseError(f"{code}: GDP flash without a reference quarter")
        values = _gdp(lines, flat, start, label)
        corrected = set(values)  # GDP tables carry no weights: any correction excludes
    else:
        raise ParseError(f"{code}: not an HICP or GDP flash release (or its wording changed)")
    notice = _REVISION.search(flat)
    # Only the text around the notice: a methodological note elsewhere that mentions weights
    # does not make a correction weights-only.
    weights = (
        _WEIGHTS_ONLY.search(
            flat, max(0, notice.start() - NOTICE_WINDOW), notice.end() + NOTICE_WINDOW
        )
        if notice
        else None
    )
    # Marc's rule (2026-12-20): a correction of the component weights only keeps the release's
    # values, when the text says so explicitly AND no rate read here carries the `rr` mark;
    # any other correction in place excludes the release (its original values are lost).
    weights_only = bool(rtype == "hicp_flash" and weights and not corrected)
    rows = [
        {
            "source_code": SOURCE,
            "provider_key": key,
            "period_start": start,
            "period": label,
            "frequency": freq,
            "value": value,
            "status": "ok",
            "vintage_day": day,
            "vintage_end": None,
            "vintage_label": code,
            "curve_id": None,
            "tenor_months": None,
            "observed_at": None,
        }
        for key, value in values.items()
    ]
    return Release(
        code=code,
        release_type=rtype,
        release_day=day,
        period=label,
        rows=rows if (not notice or weights_only) else [],
        revision_notice=(
            (weights.group(0) if weights_only else notice.group(0)).strip()[:500]
            if notice
            else None
        ),
        revision_kind=(
            None if not notice else "corrected_weights_only" if weights_only else "revised_in_place"
        ),
    )


# --- adapter ------------------------------------------------------------------------------


class EurostatReleasesAdapter:
    source_code = SOURCE

    def __init__(
        self,
        client: RateLimitedClient | None = None,
        *,
        rate_per_min: int = RATE_PER_MIN,
        page_size: int = PAGE_SIZE,
    ) -> None:
        if rate_per_min <= 0:
            raise ValueError("rate_per_min must be positive")
        self._client = client
        self._rate_per_min = rate_per_min
        self.page_size = page_size
        self._press: RateLimitedClient | None = None

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=self._rate_per_min)
        return self._client

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind == "index":
            yield from self._fetch_index(request.keys)
        elif request.kind == "release":
            for code in request.keys:
                if not _SAFE_CODE.match(code):
                    raise ValueError(f"Eurostat release keys are release codes, got {code!r}")
            for code in request.keys:
                yield self._fetch_release(code)
        elif request.kind == "press":
            for ref in request.keys:
                if not _PRESS_CODE.match(ref):
                    raise ValueError(f"press keys are references like STAT/03/24, got {ref!r}")
            for ref in request.keys:
                yield self._fetch_press(ref)
        else:
            raise ValueError(f"unknown eurostat_releases kind {request.kind!r}")

    def _fetch_index(self, pages: tuple[str, ...]) -> Iterator[FetchResult]:
        for page in pages:
            if not page.isdigit() or int(page) < 1:
                raise ValueError(f"index keys are page numbers, got {page!r}")
        for page in pages:
            params = {
                **FEED_PARAMS,
                f"{_P}pageNumber": page,
                f"{_P}pageSize": str(self.page_size),
            }
            resp = self._http().get(FEED_URL, params=params)
            yield FetchResult(
                source_code=SOURCE,
                request_key=f"index:{page}",
                kind="index",
                payload=resp.content,
                content_type=resp.headers.get("content-type", "application/atom+xml"),
                fetched_at=datetime.now(UTC),
                status="ok" if resp.content else "empty",
                request={"url": FEED_URL, "page": page, "page_size": str(self.page_size)},
            )

    def _fetch_release(self, code: str) -> FetchResult:
        resp = self._http().get(PRODUCT_URL, params={"code": code})
        page = resp.content
        page_url = str(resp.url)
        if b"component-euind-content" not in page:
            # feed code 02-02062015-bp, document 2-02062015-BP-EN.pdf
            text = page.decode("utf-8", errors="replace")
            m = re.search(rf'href="([^"]*/{re.escape(code.lstrip("0"))}-EN\.pdf[^"]*)"', text, re.I)
            if m:
                pdf = self._http().get(urljoin(SITE + "/", html.unescape(m.group(1))))
                return FetchResult(
                    source_code=SOURCE,
                    request_key=code,
                    kind="release_pdf",
                    payload=pdf.content,
                    content_type=pdf.headers.get("content-type", "application/pdf"),
                    fetched_at=datetime.now(UTC),
                    status="ok" if pdf.content else "empty",
                    request={"url": str(pdf.url), "page_url": page_url},
                )
        return FetchResult(
            source_code=SOURCE,
            request_key=code,
            kind="release_page",
            payload=page,
            content_type=resp.headers.get("content-type", "text/html"),
            fetched_at=datetime.now(UTC),
            status="ok" if page else "empty",
            request={"url": page_url},
        )

    def _fetch_press(self, ref: str) -> FetchResult:
        if self._press is None:
            self._press = self._client or client(SOURCE, rate_per_min=PRESS_RATE_PER_MIN)
        resp = self._press.get(PRESS_URL, params={"reference": ref, "language": "en"})
        return FetchResult(
            source_code=SOURCE,
            request_key=ref,
            kind="press",
            payload=resp.content,
            content_type=resp.headers.get("content-type", "application/json"),
            fetched_at=datetime.now(UTC),
            status="ok" if resp.content else "empty",
            request={"url": PRESS_URL, "reference": ref},
        )

    def read(self, result: FetchResult) -> Release:
        """The parsed release behind a ``release_page`` or ``release_pdf`` result."""
        if result.kind == "release_page":
            published, text = _html_release(result.payload)
            return read_release(result.request_key, text, published)
        if result.kind == "release_pdf":
            return read_release(result.request_key, pdf_text(result.payload))
        raise ParseError(f"unknown eurostat_releases kind {result.kind!r}")

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind == "index":
            return _parse_index(result)
        rows = _press_rows(result) if result.kind == "press" else self.read(result).rows
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)

    def observations(self, result: FetchResult) -> pa.Table:
        """``RAW_OBS_SCHEMA`` rows of any result: for a feed page, those of its leads."""
        if result.kind != "index":
            return self.parse(result)
        rows = [e["row"] for e in _feed_leads(result) if e["row"] is not None]
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)

    def parse_flags(self, result: FetchResult) -> pa.Table:
        """Corrections stated in a release: ``revised_in_place`` (values not emitted by
        ``parse``) or ``corrected_weights_only`` (values kept)."""
        rows = []
        if result.kind == "index":
            rows = [
                {
                    "source_code": SOURCE,
                    "release_code": e["code"],
                    "release_day": e["day"],
                    "flag": "revised_in_place",
                    "detail": e["corrigendum"],
                }
                for e in _feed_leads(result)
                if e["corrigendum"]
            ]
        elif result.kind != "press":
            release = self.read(result)
            if release.revision_notice:
                rows.append(
                    {
                        "source_code": SOURCE,
                        "release_code": release.code,
                        "release_day": release.release_day,
                        "flag": release.revision_kind,
                        "detail": release.revision_notice,
                    }
                )
        return pa.Table.from_pylist(rows, schema=RELEASE_FLAGS_SCHEMA)


_ATOM = {"a": "http://www.w3.org/2005/Atom"}


def _press_rows(result: FetchResult) -> list[dict]:
    """The value stated by one release of the press corner (JSON: title, HTML text, date)."""
    ref = result.request_key
    try:
        doc = json.loads(result.payload)
        text = doc["docuLanguageResource"]
        title, body = text["title"], text["htmlContent"]
        day = date.fromisoformat(doc["eventDate"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"{ref}: not a press corner document") from exc
    if doc.get("refCd") != ref:
        raise ParseError(f"{ref}: the press corner answered with {doc.get('refCd')!r}")
    title, body = (html.unescape(re.sub(r"<[^>]+>", " ", t or "")) for t in (title, body))
    topic = topic_of(title, body)
    if topic is None:
        raise ParseError(f"{ref}: not a release this adapter reads: {title[:80]!r}")
    return [_lead_row(topic, *read_lead(topic, body, day), day, ref)]


def _feed_leads(result: FetchResult) -> list[dict]:
    """Per feed entry read through its lead: ``code``, ``day``, ``topic`` and either its ``row``,
    a ``corrigendum`` (corrected in place: the first value is lost) or neither (unreadable)."""
    out = []
    for e in _feed_entries(result):
        day = _feed_day(e["published"])
        if day < LEADS_FROM:
            continue
        topic = topic_of(e["title"], e["summary"])
        if topic is None or (topic in TABLE_TOPICS and day >= TABLES_FROM):
            continue
        row = corrigendum = None
        if _CORRIGENDUM.search(e["summary"] or ""):
            corrigendum = _flat(e["summary"])[:500]
        else:
            try:
                row = _lead_row(topic, *read_lead(topic, e["summary"], day), day, e["code"])
            except ParseError:
                pass
        out.append(
            {"code": e["code"], "day": day, "topic": topic, "row": row, "corrigendum": corrigendum}
        )
    return out


def _feed_entries(result: FetchResult) -> list[dict]:
    try:
        root = ET.fromstring(result.payload)
    except ET.ParseError as exc:
        raise ParseError(f"{result.request_key}: not XML") from exc
    if root.tag != f"{{{_ATOM['a']}}}feed":
        raise ParseError(f"{result.request_key}: not an Atom feed")
    rows = []
    for entry in root.iterfind("a:entry", _ATOM):
        link = entry.find("a:link", _ATOM)
        href = link.get("href", "") if link is not None else ""
        m = re.search(r"[?&]code=([^&#]+)", href)
        published = entry.findtext("a:published", default="", namespaces=_ATOM)
        if m is None or not _SAFE_CODE.match(m.group(1)):
            raise ParseError(f"{result.request_key}: entry link {href!r} has no release code")
        try:
            at = datetime.fromisoformat(published)
        except ValueError as exc:
            raise ParseError(f"{result.request_key}: bad published {published!r}") from exc
        if at.tzinfo is None:
            raise ParseError(f"{result.request_key}: published without zone {published!r}")
        at = at.astimezone(UTC)
        rows.append(
            {
                "code": m.group(1),
                "title": entry.findtext("a:title", default="", namespaces=_ATOM),
                "summary": entry.findtext("a:summary", default="", namespaces=_ATOM),
                "published": at,
            }
        )
    return rows


def _parse_index(result: FetchResult) -> pa.Table:
    unread = {
        e["code"]: e["topic"]
        for e in _feed_leads(result)
        if e["row"] is None and not e["corrigendum"] and e["topic"] not in TABLE_TOPICS
    }
    rows = [
        {
            "source_code": SOURCE,
            "release_code": e["code"],
            "title": e["title"],
            "published": e["published"],
            "release_type": unread.get(e["code"])
            or classify(e["title"], e["summary"], e["published"].astimezone(LUXEMBOURG).date()),
        }
        for e in _feed_entries(result)
    ]
    return pa.Table.from_pylist(rows, schema=INDEX_SCHEMA)
