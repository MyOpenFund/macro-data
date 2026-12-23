"""FRED-MD / FRED-QD vintage files (spec §7, plan Task 8).

Each monthly vintage file is its own provider series set (``source_code="fredmd"``,
``provider_key="md:<MNEMONIC>"`` or ``"qd:<MNEMONIC>"``), the only route to spliced or adjusted
series with no ALFRED id. The files carry a month, not a day: the build dates a vintage at the end
of its month, New York (basis ``vintage_month_end``). File names are irregular
(``2026-rev-08-md.csv``, ``FRED-QD_2019m1.csv`` in a history zip): the index page is listed, never
a hard-coded pattern; a link whose name yields no year-month label (``current.csv``) is skipped,
since every vintage is also published under its month, and so are the appendix zips (series
descriptions, no vintage).
"""

from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

import pyarrow as pa

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.archive import FetchResult
from macro_data.catalog import CatalogEntry, Segment
from macro_data.http import RateLimitedClient, client

__all__ = ["INDEX_URL", "FredMdAdapter", "generated_entries", "transform_codes", "vintage_label"]

INDEX_URL = "https://www.stlouisfed.org/research/economists/mccracken/fred-databases"
RATE_PER_MIN = 20
SOURCE = "fredmd"
# 2026-08, 2026-rev-08 or 2019m1
_LABEL = re.compile(r"(?<!\d)(\d{4})(?:-(?:[a-z]+-)?(\d{2})|m(\d{1,2}))(?!\d)", re.IGNORECASE)
_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.hrefs.append(v)


def vintage_label(name: str) -> str | None:
    """``2026-rev-08-md.csv`` → ``2026-08``, ``FRED-QD_2019m1.csv`` → ``2019-01``; None when the
    name holds no year-month."""
    base = name.rsplit("/", 1)[-1]
    m = _LABEL.search(base)
    month = int(m.group(2) or m.group(3)) if m else 0
    if not 1 <= month <= 12:
        return None
    return f"{m.group(1)}-{month:02d}"


def _is_appendix(name: str) -> bool:
    return "appendix" in name.lower()


def _panel(name: str) -> str | None:
    low = name.lower().rsplit("/", 1)[-1]
    if re.search(r"(^|[^a-z])qd([^a-z]|$)", low) or "fred-qd" in low:
        return "qd"
    if re.search(r"(^|[^a-z])md([^a-z]|$)", low) or "fred-md" in low:
        return "md"
    return None


def _rows(payload: bytes, what: str) -> list[list[str]]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"{what}: not UTF-8 text") from exc
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        raise ParseError(f"{what}: empty file")
    return rows


def _split(rows: list[list[str]], what: str) -> tuple[list[str], dict[str, int], list[list[str]]]:
    """Header mnemonics, transform codes, data rows; ParseError on any unknown layout."""
    header = [c.strip() for c in rows[0]]
    if header[0].lower() != "sasdate" or len(header) < 2:
        raise ParseError(f"{what}: first header cell is {header[0]!r}, expected 'sasdate'")
    names = header[1:]
    if len(set(names)) != len(names) or any(not n for n in names):
        raise ParseError(f"{what}: blank or duplicate column names")
    codes: dict[str, int] | None = None
    i = 1
    while i < len(rows) and not _DATE.match(rows[i][0].strip()):
        label = rows[i][0].strip().lower().rstrip(":")
        cells = [c.strip() for c in rows[i][1:]]
        if label == "transform":
            try:
                codes = {n: int(float(c)) for n, c in zip(names, cells, strict=True) if c}
            except ValueError as exc:
                raise ParseError(f"{what}: bad transform row") from exc
        elif label != "factors":
            raise ParseError(f"{what}: unexpected row {rows[i][0]!r} before the data")
        i += 1
    if codes is None:
        raise ParseError(f"{what}: no Transform row")
    data = rows[i:]
    for r in data:
        if len(r) != len(header):
            raise ParseError(f"{what}: ragged row starting {r[0]!r}")
        if not _DATE.match(r[0].strip()):
            raise ParseError(f"{what}: date {r[0]!r} is not M/D/YYYY")
    return names, codes, data


def _period(cell: str, panel: str) -> tuple[date, str, str]:
    m, _d, y = (int(x) for x in _DATE.match(cell.strip()).groups())
    if panel == "qd":
        q = (m - 1) // 3 + 1
        return date(y, 3 * q - 2, 1), f"{y}Q{q}", "Q"
    return date(y, m, 1), f"{y}-{m:02d}", "M"


def _members(result: FetchResult) -> Iterator[tuple[str, bytes]]:
    """(name, bytes) of each CSV in the payload: the file itself, or the members of a zip."""
    if result.payload[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(result.payload)) as z:
                for info in sorted(z.infolist(), key=lambda i: i.filename):
                    name = info.filename
                    if info.is_dir() or "__MACOSX" in name or not name.lower().endswith(".csv"):
                        continue
                    yield name, z.read(info)
        except zipfile.BadZipFile as exc:
            raise ParseError(f"{result.request_key}: bad zip") from exc
    else:
        yield result.request_key, result.payload


def _parse_csv(name: str, payload: bytes, outer: str) -> list[dict]:
    label = vintage_label(name)
    panel = _panel(name) or _panel(outer)
    if label is None or panel is None:
        raise ParseError(f"{name}: no vintage month or panel (md/qd) in the file name")
    names, _codes, data = _split(_rows(payload, name), name)
    out = []
    for r in data:
        start, period, freq = _period(r[0], panel)
        for n, cell in zip(names, r[1:], strict=True):
            cell = cell.strip()
            if not cell:
                continue
            try:
                value = float(cell)
            except ValueError as exc:
                raise ParseError(f"{name}: {n} {period}: {cell!r} is not a number") from exc
            if math.isnan(value):
                continue  # a NaN cell is a missing value, as an empty one
            out.append(
                {
                    "source_code": SOURCE,
                    "provider_key": f"{panel}:{n}",
                    "period_start": start,
                    "period": period,
                    "frequency": freq,
                    "value": value,
                    "status": "ok",
                    "vintage_day": None,
                    "vintage_end": None,
                    "vintage_label": label,
                    "curve_id": None,
                    "tenor_months": None,
                }
            )
    return out


def transform_codes(result: FetchResult) -> dict[str, int]:
    """McCracken–Ng transformation codes of a single vintage CSV, by mnemonic."""
    name, payload = next(_members(result))
    return _split(_rows(payload, name), name)[1]


def generated_entries_all(result: FetchResult) -> list[tuple[str, CatalogEntry]]:
    """(vintage label, entry) for every column of every CSV in the payload (zip members too)."""
    out = []
    for name, payload in _members(result):
        label = vintage_label(name) or ""
        single = FetchResult(
            result.source_code,
            name if _panel(name) else result.request_key,
            result.kind,
            payload,
            result.content_type,
            result.fetched_at,
            result.status,
        )
        out.extend((label, e) for e in generated_entries(single))
    return out


def generated_entries(result: FetchResult) -> list[CatalogEntry]:
    """One tier-A catalogue entry per column of a vintage CSV (whole-panel coverage)."""
    name, payload = next(_members(result))
    panel = _panel(name) or _panel(result.request_key)
    if panel is None:
        raise ParseError(f"{name}: no panel (md/qd) in the file name")
    names, codes, _ = _split(_rows(payload, name), name)
    out = []
    for n in names:
        mnemonic = re.sub(r"[^a-z0-9_]", "_", n.lower())
        out.append(
            CatalogEntry(
                series_id=f"us_fred{panel}_{mnemonic}",
                title=f"FRED-{panel.upper()} {n}",
                area="us",
                concept="fred_" + panel,
                unit="as in the vintage file",
                frequency="Q" if panel == "qd" else "M",
                segments=(Segment(SOURCE, f"{panel}:{n}", None, None),),
                pit_tier="A",
                transform_code=codes.get(n),
            )
        )
    return out


class FredMdAdapter:
    source_code = SOURCE

    def __init__(self, client: RateLimitedClient | None = None, index_url: str = INDEX_URL):
        self._client = client
        self.index_url = index_url

    def _http(self) -> RateLimitedClient:
        if self._client is None:
            self._client = client(SOURCE, rate_per_min=RATE_PER_MIN)
        return self._client

    def _get(self, url: str, kind: str, key: str) -> FetchResult:
        resp = self._http().get(url)
        return FetchResult(
            source_code=SOURCE,
            request_key=key,
            kind=kind,
            payload=resp.content,
            content_type=resp.headers.get("content-type", ""),
            fetched_at=datetime.now(UTC),
            status="ok" if resp.content else "empty",
            request={"url": url},
        )

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]:
        if request.kind == "index":
            yield self._get(self.index_url, "index", "index")
        elif request.kind == "vintage":
            for url in request.keys:
                yield self._get(url, "vintage", url.rsplit("/", 1)[-1])
        else:
            raise ValueError(f"unknown FRED-MD kind {request.kind!r}")

    def snapshot_scope(self, result: FetchResult) -> str:
        """Every vintage file is a full vintage of the whole panel: one scope for all files."""
        return "panels"

    def list_files(self, result: FetchResult) -> list[str]:
        """Absolute URLs of the labelled md/qd CSV and zip files linked from the index page."""
        p = _Links()
        try:
            p.feed(result.payload.decode("utf-8", errors="replace"))
        except AssertionError as exc:  # malformed markup
            raise ParseError("index page is not HTML") from exc
        out = []
        for href in p.hrefs:
            url = urljoin(self.index_url, href)
            name = url.rsplit("/", 1)[-1].split("?")[0]
            low = name.lower()
            if not (low.endswith(".csv") or low.endswith(".zip")) or _panel(name) is None:
                continue
            if low.endswith(".csv") and vintage_label(name) is None:
                continue
            if _is_appendix(name):
                continue
            if url not in out:
                out.append(url)
        if not out:
            raise ParseError("index page lists no FRED-MD/QD file: layout changed?")
        return out

    def parse(self, result: FetchResult) -> pa.Table:
        if result.kind == "index":
            return pa.table({"url": pa.array(self.list_files(result), pa.string())})
        if result.kind != "vintage":
            raise ParseError(f"unknown FRED-MD kind {result.kind!r}")
        if _is_appendix(result.request_key):  # archived before the index listing skipped them
            return RAW_OBS_SCHEMA.empty_table()
        return pa.concat_tables(self.parse_members(result))

    def parse_members(self, result: FetchResult) -> Iterator[pa.Table]:
        """One table per vintage file of the payload, one at a time: a history zip holds hundreds
        of files of about 90,000 cells each."""
        if _is_appendix(result.request_key):
            yield RAW_OBS_SCHEMA.empty_table()
            return
        found = False
        for name, payload in _members(result):
            rows = _parse_csv(name, payload, result.request_key)
            found = found or bool(rows)
            yield pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)
        if not found:
            raise ParseError(f"{result.request_key}: no observation")

    def check(self, result: FetchResult) -> None:
        """``ParseError`` when a vintage file cannot be read; keeps nothing in memory."""
        for _ in self.parse_members(result):
            pass
