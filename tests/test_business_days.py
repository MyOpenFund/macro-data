from datetime import date

import pytest

from macro_data.business_days import add_business_days, holidays, is_business_day


def test_us_federal_2026():
    h = holidays("us_federal", 2026)
    for d in (
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),  # July 4 on a Saturday: observed Friday
        date(2026, 9, 7),
        date(2026, 10, 12),
        date(2026, 11, 11),
        date(2026, 11, 26),
        date(2026, 12, 25),
    ):
        assert d in h, d
    assert len(h) == 11
    assert date(2025, 12, 24) in holidays("us_federal", 2025)  # one-off closure


def test_target_easter():
    h = holidays("target", 2026)
    assert date(2026, 4, 3) in h and date(2026, 4, 6) in h
    assert date(2024, 3, 29) in holidays("target", 2024)


def test_add_business_days():
    assert add_business_days(date(2026, 12, 24), 1, "target") == date(2026, 12, 28)
    assert add_business_days(date(2026, 12, 24), 0, "target") == date(2026, 12, 24)
    assert not is_business_day(date(2026, 12, 26), "us_federal")  # Saturday
    with pytest.raises(ValueError):
        holidays("lse", 2026)
