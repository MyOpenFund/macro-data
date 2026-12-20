from datetime import UTC, date, datetime, time

import pytest

from macro_data.timing import (
    KnownAt,
    ReleaseRule,
    dates_agree,
    end_of_day,
    load_rules,
    release_known_at,
)

RULES = load_rules()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_dst_us():
    a = release_known_at("bls", "cpi", date(2026, 2, 11), RULES)
    b = release_known_at("bls", "cpi", date(2026, 3, 11), RULES)
    assert a == KnownAt(utc(2026, 2, 11, 13, 30), "published", "release_rule")
    assert b.at == utc(2026, 3, 11, 12, 30)


def test_dst_eu():
    a = release_known_at("eurostat", "euro_indicators", date(2026, 3, 3), RULES)
    b = release_known_at("eurostat", "euro_indicators", date(2026, 3, 31), RULES)
    assert a.at == utc(2026, 3, 3, 10, 0)
    assert b.at == utc(2026, 3, 31, 9, 0)


def test_effective_from_picks_latest():
    rules = [
        ReleaseRule("x", "r", time(8, 30), "America/New_York", date(1990, 1, 1), "https://a"),
        ReleaseRule("x", "r", time(10, 0), "America/New_York", date(2020, 1, 1), "https://b"),
    ]
    assert release_known_at("x", "r", date(2019, 12, 31), rules).at == utc(2019, 12, 31, 13, 30)
    assert release_known_at("x", "r", date(2020, 1, 2), rules).at == utc(2020, 1, 2, 15, 0)


def test_no_rule_end_of_day():
    k = release_known_at("nobody", "nothing", date(2026, 6, 15), RULES, tz="America/New_York")
    assert k == KnownAt(utc(2026, 6, 16, 3, 59, 59), "published", "date_end_of_day")
    # unknown provider, no zone: the latest zone on Earth (UTC-12)
    k = release_known_at("nobody", "nothing", date(2026, 6, 15), RULES)
    assert k.at == utc(2026, 6, 16, 11, 59, 59)


def test_alfred_end_of_day_is_central():
    k = release_known_at("alfred", "vintage", date(2026, 6, 15), RULES)
    assert k.at == utc(2026, 6, 16, 4, 59, 59)


def test_before_effective_from_falls_to_end_of_day():
    k = release_known_at("nyfed", "empire_state", date(2001, 6, 15), RULES)
    assert k.basis == "date_end_of_day" and k.at == utc(2001, 6, 16, 3, 59, 59)
    k = release_known_at("nyfed", "empire_state", date(2001, 7, 1), RULES)
    assert k.basis == "release_rule"


def test_calendar_time_on_earlier_day_or_midnight_refused():
    with pytest.raises(ValueError, match="before the release day"):
        release_known_at(
            "bls", "cpi", date(2026, 2, 13), RULES, calendar_time=utc(2026, 2, 12, 13, 30)
        )
    with pytest.raises(ValueError, match="date-only"):
        release_known_at("bls", "cpi", date(2026, 2, 12), RULES, calendar_time=utc(2026, 2, 12, 5))


def test_ambiguous_local_time_takes_later_instant():
    rules = [ReleaseRule("x", "r", time(1, 30), "America/New_York", date(1990, 1, 1), "https://a")]
    # 2026-11-01 01:30 happens twice in New York: 05:30Z (EDT) and 06:30Z (EST)
    assert release_known_at("x", "r", date(2026, 11, 1), rules).at == utc(2026, 11, 1, 6, 30)


def test_no_rule_uses_given_zone():
    k = release_known_at("nobody", "nothing", date(2026, 6, 15), RULES, tz="Europe/Berlin")
    assert k.at == utc(2026, 6, 15, 21, 59, 59)


def test_calendar_time_wins():
    cal = utc(2026, 2, 11, 13, 31)
    k = release_known_at("bls", "cpi", date(2026, 2, 11), RULES, calendar_time=cal)
    assert k == KnownAt(cal, "published", "release_calendar")


def test_naive_refused():
    with pytest.raises(ValueError):
        KnownAt(datetime(2026, 1, 1, 12), "published", "release_rule")
    with pytest.raises(ValueError):
        release_known_at(
            "bls", "cpi", date(2026, 2, 11), RULES, calendar_time=datetime(2026, 2, 11)
        )


def test_bad_basis_or_kind_refused():
    with pytest.raises(ValueError):
        KnownAt(utc(2026, 1, 1), "published", "guess")
    with pytest.raises(ValueError):
        KnownAt(utc(2026, 1, 1), "estimated", "release_rule")


def test_known_at_normalised_to_utc():
    from zoneinfo import ZoneInfo

    k = KnownAt(
        datetime(2026, 1, 1, 8, 30, tzinfo=ZoneInfo("America/New_York")),
        "published",
        "release_rule",
    )
    assert k.at.tzinfo is UTC and k.at == utc(2026, 1, 1, 13, 30)


def test_end_of_day():
    assert end_of_day(date(2026, 1, 15), "America/New_York") == utc(2026, 1, 16, 4, 59, 59)


def test_dates_agree():
    fri, mon, tue = date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 22)
    assert dates_agree(mon, fri)
    assert dates_agree(fri, mon)
    assert not dates_agree(tue, fri)
    assert dates_agree(tue, fri, tolerance_bdays=2)
    assert dates_agree(fri, fri, tolerance_bdays=0)
    assert not dates_agree(date(2026, 12, 19), fri, tolerance_bdays=0)
    with pytest.raises(ValueError):
        dates_agree(fri, mon, tolerance_bdays=-1)


def test_rules_file_rows_have_sources():
    assert RULES
    for r in RULES:
        assert r.source_url.startswith("https://")
        assert r.local_time.tzinfo is None


def test_duplicate_rule_refused(tmp_path):
    p = tmp_path / "rules.toml"
    row = (
        '[[rule]]\nprovider="x"\nrelease="r"\nlocal_time="08:30"\ntz="America/New_York"\n'
        'effective_from=1990-01-01\nsource_url="https://a"\n'
    )
    p.write_text(row + row)
    with pytest.raises(ValueError):
        load_rules(p)
    p.write_text(row.replace("effective_from=1990-01-01", 'effective_from="1990-01-01"'))
    with pytest.raises(ValueError):
        load_rules(p)
    p.write_text(row + 'note="x"\n')
    with pytest.raises(ValueError):
        load_rules(p)


def test_h15_point_known_next_business_day():
    k = release_known_at("fed", "h15", date(2026, 12, 17), RULES)
    assert k.at == utc(2026, 12, 18, 21, 30) and k.basis == "release_rule"
    # Friday before a Monday holiday (Martin Luther King Jr. Day 2026-01-19) → Tuesday
    assert release_known_at("fed", "h15", date(2026, 1, 16), RULES).at.date() == date(2026, 1, 20)


def test_ecb_curve_thursday_known_friday_and_target_holidays():
    k = release_known_at("ecb", "yield_curve", date(2026, 12, 17), RULES)
    assert k.at == utc(2026, 12, 18, 11, 0)
    # Christmas Eve 2026 (Thursday): 25 and 26 Dec are TARGET holidays → Monday 28 Dec
    k = release_known_at("ecb", "yield_curve", date(2026, 12, 24), RULES)
    assert k.at == utc(2026, 12, 28, 11, 0)


def test_treasury_same_day_evening():
    assert release_known_at("treasury", "yield_curve", date(2026, 7, 1), RULES).at == utc(
        2026, 7, 1, 22, 0
    )


def test_dates_agree_skips_holidays():
    # Thanksgiving 2026-11-26: Wednesday to Friday is one US federal business day
    assert dates_agree(date(2026, 11, 25), date(2026, 11, 27))
    assert not dates_agree(date(2026, 11, 25), date(2026, 11, 27), calendar="target")
    # Good Friday 2026-04-03 and Easter Monday 04-06 are TARGET holidays
    assert dates_agree(date(2026, 4, 2), date(2026, 4, 7), calendar="target")


def test_h15_skips_one_off_closure():
    # 2025-12-24 and 12-26 were federal closures: a 12-23 point is published on 12-29 (Monday)
    assert release_known_at("fed", "h15", date(2025, 12, 23), RULES).at.date() == date(2025, 12, 29)
