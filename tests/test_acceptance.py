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


def months(start, n, step=1):
    out, y, m = [], start.year, start.month
    for _ in range(n):
        out.append(date(y, m, 1))
        m += step
        y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return out


def flash_rows(days):
    return [{"source_code": "eurostat_releases", "period_start": d} for d in days]


def ea(rows, now=date(2026, 12, 20), **kw):
    return check_ea_first_releases(
        rows, "ea_hicp_yoy", since=date(2015, 3, 1), step_months=1, now=now, max_lag_months=3, **kw
    )


def test_ea_first_releases():
    full = months(date(2015, 1, 1), 143)  # 2015-01 .. 2026-11
    assert ea(flash_rows(full)).passed
    assert not ea(flash_rows(full[60:])).passed  # starts in 2020
    assert not ea([]).passed
    holes = [d for i, d in enumerate(full) if i not in (10, 40, 80)]
    r = ea(flash_rows(holes))
    assert not r.passed and "3 missing" in r.detail  # planted: three missing months
    assert ea(flash_rows(holes), max_gaps=3).passed
    assert not ea(flash_rows(full[:100])).passed  # stops in 2023: not recent
    database = [{"source_code": "eurostat", "period_start": d} for d in full]
    assert not ea(database).passed  # first prints must come from the news releases


def test_ea_gdp_first_releases_quarterly():
    q = months(date(2016, 1, 1), 43, step=3)  # 2016-Q1 .. 2026-Q3
    r = check_ea_first_releases(
        flash_rows(q),
        "ea_gdp_qoq",
        since=date(2016, 4, 1),
        step_months=3,
        now=date(2026, 12, 20),
        max_lag_months=7,
    )
    assert r.passed and "0 missing" in r.detail


def test_fredmd_vs_alfred():
    assert check_fredmd_vs_alfred([("INDPRO", "2026-08", 100.0, 100.1)]).passed
    partial = check_fredmd_vs_alfred(
        [("INDPRO", "2026-08", 100.0, 100.1)], expected=["INDPRO", "UNRATE"]
    )
    assert not partial.passed and "UNRATE" in partial.detail
    bad = check_fredmd_vs_alfred([("INDPRO", "2026-08", 100.0, 110.0)])
    assert not bad.passed and "INDPRO" in bad.detail
    assert not check_fredmd_vs_alfred([]).passed


def test_curves_last_year():
    year = [date(2025, 1, 1) + timedelta(days=i) for i in range(365) if (i % 7) < 5]
    assert check_curves_last_year({"a": year}, 2025).passed
    one_day = check_curves_last_year({"a": year, "b": [date(2025, 12, 31)]}, 2025)
    assert not one_day.passed and "b (1)" in one_day.detail  # planted: one day only
    assert not check_curves_last_year({"a": year, "b": []}, 2025).passed
    assert not check_curves_last_year({}, 2025).passed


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
        row("us_gdp_real", "survey", date(2014, 1, 1), r - timedelta(days=60), r),
    ]
    assert check_surprises(good).passed
    assert not check_surprises(good[:3]).passed  # no SPF survey surprise
    planted = good + [row("us_cpi_core_sa_index", "nowcast", date(2014, 1, 1), r, r)]
    assert not check_surprises(planted).passed  # expectation_known_at == released_at


def test_run_isolates_each_check():
    from macro_data import acceptance

    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("store down")

    checks = acceptance.run(Broken(), now=utc(2026, 12, 20))
    assert [c.name for c in checks] == [n for n, _ in acceptance._CHECKS]
    assert all(not c.passed and "store down" in c.detail for c in checks)
