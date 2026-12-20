"""Business-day calendars for release rules and date checks (spec §17 nit): the US federal
calendar for US providers, TARGET for euro-area providers. Rules only, no network."""

from __future__ import annotations

import tomllib
from datetime import date, timedelta
from functools import cache, lru_cache
from importlib.resources import files

__all__ = ["CALENDARS", "add_business_days", "holidays", "is_business_day"]

CALENDARS = ("us_federal", "target")


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lc = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lc) // 451
    month = (h + lc - 7 * m + 114) // 31
    day = (h + lc - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@cache
def _closures(calendar: str) -> frozenset[date]:
    """One-off closures listed in the packaged calendar/closures.toml."""
    raw = files("macro_data.calendar").joinpath("closures.toml").read_text(encoding="utf-8")
    return frozenset(tomllib.loads(raw).get(calendar, {}).get("closures", []))


@lru_cache(maxsize=512)
def holidays(calendar: str, year: int) -> frozenset[date]:
    """Regular holidays of ``calendar`` in ``year`` plus its listed one-off closures."""
    extra = {d for d in _closures(calendar) if d.year == year}
    return _regular(calendar, year) | extra


def _regular(calendar: str, year: int) -> frozenset[date]:
    if calendar == "us_federal":
        days = {
            _observed(date(year, 1, 1)),
            _nth_weekday(year, 2, 0, 3),  # Washington's Birthday
            _last_weekday(year, 5, 0),  # Memorial Day
            _observed(date(year, 7, 4)),
            _nth_weekday(year, 9, 0, 1),  # Labor Day
            _nth_weekday(year, 10, 0, 2),  # Columbus Day
            _observed(date(year, 11, 11)),
            _nth_weekday(year, 11, 3, 4),  # Thanksgiving
            _observed(date(year, 12, 25)),
        }
        if year >= 1986:
            days.add(_nth_weekday(year, 1, 0, 3))  # Martin Luther King Jr. Day
        if year >= 2021:
            days.add(_observed(date(year, 6, 19)))  # Juneteenth
        # New Year's Day of the next year observed on Friday Dec 31
        if date(year + 1, 1, 1).weekday() == 5:
            days.add(date(year, 12, 31))
        return frozenset(d for d in days if d.year == year)
    if calendar == "target":
        easter = _easter(year)
        return frozenset(
            {
                date(year, 1, 1),
                easter - timedelta(days=2),
                easter + timedelta(days=1),
                date(year, 5, 1),
                date(year, 12, 25),
                date(year, 12, 26),
            }
        )
    raise ValueError(f"unknown business calendar {calendar!r}: one of {CALENDARS}")


def is_business_day(d: date, calendar: str) -> bool:
    return d.weekday() < 5 and d not in holidays(calendar, d.year)


def add_business_days(d: date, n: int, calendar: str) -> date:
    """The n-th business day after d (n >= 0; n = 0 returns d unchanged)."""
    if n < 0:
        raise ValueError("n must be >= 0")
    while n:
        d += timedelta(days=1)
        if is_business_day(d, calendar):
            n -= 1
    return d
