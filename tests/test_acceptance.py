from datetime import UTC, date, datetime, timedelta

from macro_data.acceptance import (
    check_cpi_core_vintages,
    check_curves_last_year,
    check_ea_first_releases,
    check_fredmd_vs_alfred,
    check_surprises,
)


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_cpi_core_vintages():
    versions = [{"known_at": utc(2008, 1, 1) + timedelta(days=15 * i)} for i in range(250)]
    first = [{"period": "2008-09", "value": 216.995}]
    assert check_cpi_core_vintages(versions, first).passed
    assert not check_cpi_core_vintages(versions, []).passed  # planted: 2008-09 missing
    assert not check_cpi_core_vintages(versions[:50], first).passed


def test_ea_first_releases():
    rows = [{"source_code": "eurostat_releases", "period_start": date(2015, 1, 1)}]
    assert check_ea_first_releases(rows, "ea_hicp_yoy").passed
    late = [{"source_code": "eurostat_releases", "period_start": date(2020, 1, 1)}]
    assert not check_ea_first_releases(late, "ea_hicp_yoy").passed


def test_fredmd_vs_alfred():
    assert check_fredmd_vs_alfred([("INDPRO", "2026-08", 100.0, 100.1)]).passed
    bad = check_fredmd_vs_alfred([("INDPRO", "2026-08", 100.0, 110.0)])
    assert not bad.passed and "INDPRO" in bad.detail
    assert not check_fredmd_vs_alfred([]).passed


def test_curves_last_year():
    assert check_curves_last_year({"a": date(2025, 12, 31)}, 2025).passed
    assert not check_curves_last_year({"a": date(2024, 12, 31), "b": None}, 2025).passed


def row(sid, method, vd, known, released):
    return {
        "series_id": sid,
        "method": method,
        "valid_date": vd,
        "expectation_known_at": known,
        "released_at": released,
    }


def test_surprises():
    r = utc(2014, 1, 15, 13, 30)
    good = [
        row("us_cpi_core_sa_index", "nowcast", date(2013, 8, 1), r - timedelta(hours=9), r),
        row("us_cpi_core_sa_index", "naive", date(2010, 2, 1), r - timedelta(days=30), r),
        row("us_gdp_real", "nowcast", date(2014, 1, 1), r - timedelta(days=1), r),
    ]
    assert check_surprises(good).passed
    planted = good + [row("us_cpi_core_sa_index", "nowcast", date(2014, 1, 1), r, r)]
    assert not check_surprises(planted).passed  # expectation_known_at == released_at
