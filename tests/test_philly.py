from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data.adapters.base import ParseError
from macro_data.adapters.philly import PhillyAdapter, parse_release_dates, rtdsm_vintage_day
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_observations
from macro_data.catalog import load_catalog
from macro_data.timing import load_rules

FIX = Path(__file__).parent / "fixtures" / "philly"
DATES = parse_release_dates((FIX / "spf-release-dates.txt").read_bytes())


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def result(source, key, kind, name, payload=None):
    return FetchResult(
        source_code=source,
        request_key=key,
        kind=kind,
        payload=payload if payload is not None else (FIX / name).read_bytes(),
        content_type="x",
        fetched_at=utc(2026, 12, 20),
        status="ok",
    )


def test_release_dates_table():
    assert DATES["1990Q2"] == date(1990, 8, 31) and DATES["2025Q4"] == date(2025, 11, 17)
    assert DATES["2026Q1"] == date(2026, 3, 6)  # delayed by the shutdown, asterisks stripped
    assert "1990Q1" not in DATES
    with pytest.raises(ParseError):
        parse_release_dates(b"<html>moved</html>")


def test_rtdsm_columns_are_vintages():
    assert rtdsm_vintage_day("ROUTPUT65Q4") == date(1965, 11, 30)
    assert rtdsm_vintage_day("ROUTPUT26Q1") == date(2026, 2, 28)
    rows = (
        PhillyAdapter()
        .parse(result("philly_rtdsm", "routputqvqd", "rtdsm", "routputqvqd.xlsx"))
        .to_pylist()
    )
    q1 = [r for r in rows if r["period"] == "1947Q1"]
    assert [r["vintage_label"] for r in q1][:2] == ["ROUTPUT65Q4", "ROUTPUT66Q1"]
    assert all(r["provider_key"] == "ROUTPUT" and r["frequency"] == "Q" for r in rows)
    assert not any(r["value"] is None for r in rows)  # #N/A cells are absent


def test_spf_horizons_and_release_dates():
    a = PhillyAdapter("philly_spf", release_dates=DATES)
    rows = a.parse(result("philly_spf", "medianlevel", "spf", "medianlevel.xlsx")).to_pylist()
    assert {r["vintage_label"] for r in rows} == {"1990Q2", "2025Q4", "2026Q1"}  # 1990Q1: no date
    r = next(
        x for x in rows if x["provider_key"] == "spf:RGDP:3" and x["vintage_label"] == "2026Q1"
    )
    assert r["period"] == "2026Q2" and r["vintage_day"] == date(2026, 3, 6)
    h2 = next(
        x for x in rows if x["provider_key"] == "spf:CPI:2" and x["vintage_label"] == "2025Q4"
    )
    assert h2["period"] == "2025Q4"


def test_spf_needs_release_dates():
    with pytest.raises(ParseError, match="release dates"):
        PhillyAdapter("philly_spf").parse(
            result("philly_spf", "medianlevel", "spf", "medianlevel.xlsx")
        )


def test_philly_unexpected_layout_raises():
    with pytest.raises(ParseError):
        PhillyAdapter().parse(result("philly_rtdsm", "x", "rtdsm", "", payload=b"not a workbook"))


def test_spf_known_at_publication_not_deadline(tmp_path):
    archive = RawArchive(tmp_path / "a")
    archive.put(result("philly_spf", "medianlevel", "spf", "medianlevel.xlsx"))
    res = build_observations(
        archive,
        load_catalog(),
        load_rules(),
        {"philly_spf": PhillyAdapter("philly_spf", release_dates=DATES)},
        source_code="philly_spf",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    r = next(
        x
        for x in res.table.to_pylist()
        if x["provider_key"] == "spf:RGDP:3" and x["period"] == "2026Q2"
    )
    # released 2026-03-06 (deadline 2026-03-02): end of the release day, New York
    assert r["known_at"] == utc(2026, 3, 7, 4, 59, 59)
    assert r["known_at_basis"] == "release_calendar" and r["initial_backfill"] is False


def test_rtdsm_build_vintage_month_end(tmp_path):
    archive = RawArchive(tmp_path / "a")
    archive.put(result("philly_rtdsm", "routputqvqd", "rtdsm", "routputqvqd.xlsx"))
    res = build_observations(
        archive,
        load_catalog(),
        load_rules(),
        {"philly_rtdsm": PhillyAdapter()},
        source_code="philly_rtdsm",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    rows = [r for r in res.table.to_pylist() if r["period"] == "1947Q1"]
    assert rows[0]["known_at"] == utc(1965, 12, 1, 4, 59, 59)
    assert (
        rows[0]["known_at_basis"] == "vintage_month_end" and rows[0]["series_id"] == "us_gdp_real"
    )
