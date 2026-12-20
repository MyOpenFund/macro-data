import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data.adapters.base import ParseError
from macro_data.adapters.gdpnow import GdpNowArchiveAdapter
from macro_data.adapters.nowcast_cleveland import ClevelandNowcastAdapter
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_observations
from macro_data.catalog import load_catalog
from macro_data.timing import load_rules

FIX = Path(__file__).parent / "fixtures" / "nowcasts"
C = ClevelandNowcastAdapter()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def result(kind, name=None, payload=None, source="cleveland_nowcast"):
    return FetchResult(
        source_code=source,
        request_key=kind,
        kind=kind,
        payload=payload if payload is not None else (FIX / name).read_bytes(),
        content_type="x",
        fetched_at=utc(2026, 12, 20),
        status="ok",
    )


def month_rows():
    return C.parse(result("month", "nowcast_month.json")).to_pylist()


def test_year_inference_december_target():
    rows = [r for r in month_rows() if r["period"] == "2024-12"]
    days = sorted({r["vintage_day"] for r in rows})
    assert days[0] == date(2024, 12, 2) and days[-1] == date(2025, 1, 31)


def test_first_target_path_starts_next_month():
    rows = [r for r in month_rows() if r["period"] == "2013-07"]
    assert min(r["vintage_day"] for r in rows) == date(2013, 8, 20)


def test_empty_strings_skipped_and_actual_kept_apart():
    rows = month_rows()
    assert all(r["value"] is not None for r in rows)
    keys = {r["provider_key"] for r in rows}
    assert {"cleveland:cpi:mom", "cleveland:core_pce:mom"} <= keys
    assert all(k.startswith(("cleveland:", "cleveland_actual:")) for k in keys)


def test_daily_path_rows():
    raw = json.loads((FIX / "nowcast_month.json").read_text())
    chart = next(c for c in raw if c["chart"]["subcaption"] == "2026-12")
    labels = [c for c in chart["categories"][0]["category"] if not c.get("vline")]
    rows = [
        r
        for r in month_rows()
        if r["period"] == "2026-12" and r["provider_key"] == "cleveland:cpi:mom"
    ]
    assert len(rows) == len(labels)  # one per day label, release markers carry no point


def test_quarter_and_year_files():
    q = C.parse(result("quarter", "nowcast_quarter.json")).to_pylist()
    assert {r["frequency"] for r in q} == {"Q"} and q[0]["provider_key"].endswith(":qoq_saar")
    y = C.parse(result("year", "nowcast_year.json")).to_pylist()
    assert y[0]["provider_key"].endswith(":yoy")


@pytest.mark.parametrize(
    "payload",
    [b"<html>moved</html>", b"{}", b"[]", b'[{"chart": {"subcaption": "2026-12"}}]'],
)
def test_cleveland_unexpected_layout_raises(payload):
    with pytest.raises(ParseError):
        C.parse(result("month", payload=payload))


def test_nowcast_known_at_end_of_day_previous_to_release(tmp_path):
    archive = RawArchive(tmp_path / "a")
    archive.put(result("month", "nowcast_month.json"))
    res = build_observations(
        archive,
        load_catalog(),
        load_rules(),
        {"cleveland_nowcast": C},
        source_code="cleveland_nowcast",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    rows = [
        r
        for r in res.table.to_pylist()
        if r["provider_key"] == "cleveland:cpi:mom" and r["period"] == "2024-12"
    ]
    # the nowcast labelled 01/14 (before the 01/15 08:30 CPI release) is known 01/15 04:59:59Z
    before = [r for r in rows if r["known_at"] < utc(2025, 1, 15, 13, 30)]
    assert before[-1]["known_at"] <= utc(2025, 1, 15, 4, 59, 59)
    assert all(r["known_at_basis"] == "date_end_of_day" for r in rows)
    assert not any(r["initial_backfill"] for r in rows)


def test_gdpnow_archive_rows():
    rows = (
        GdpNowArchiveAdapter()
        .parse(result("workbook", "gdpnow_tracking.xlsx", source="atlanta_gdpnow"))
        .to_pylist()
    )
    assert rows[0]["vintage_day"] == date(2014, 5, 1) and rows[0]["period"] == "2014Q2"
    assert all(r["provider_key"] == "gdpnow:gdp" for r in rows)


def test_gdpnow_layout_raises():
    with pytest.raises(ParseError):
        GdpNowArchiveAdapter().parse(result("workbook", payload=b"x", source="atlanta_gdpnow"))
