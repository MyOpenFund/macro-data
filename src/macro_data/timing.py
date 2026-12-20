"""Release-time rules and known_at (spec §6.4, plan Task 4).

Every known_at is timezone-aware UTC. Conservative rule: when unsure, known_at is later, never
earlier. An official calendar time wins; else the documented release-time rule in force on the
day (basis ``release_rule``); else the end of the day in the provider's zone
(``date_end_of_day``). open-data-store knows two kinds only (published, collected): rule-based
times are ``published`` and their basis says they are estimated.
"""

from __future__ import annotations

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from macro_data.business_days import CALENDARS, add_business_days, is_business_day
from macro_data.vocab import KNOWN_AT_BASES

__all__ = [
    "DEFAULT_TZ",
    "KnownAt",
    "PROVIDER_TZ",
    "ReleaseRule",
    "dates_agree",
    "end_of_day",
    "load_rules",
    "release_known_at",
]

KNOWN_AT_KINDS = ("published", "collected")
# Zone of the end-of-day fallback when a provider has no entry below: the latest zone on Earth, so
# an unknown provider never gets an end of day earlier than its own (override with tz=).
DEFAULT_TZ = "Etc/GMT+12"
PROVIDER_TZ = {
    "bls": "America/New_York",
    "bea": "America/New_York",
    "census": "America/New_York",
    "fed": "America/New_York",
    "dol": "America/New_York",
    "nyfed": "America/New_York",
    "philly": "America/New_York",
    "cleveland": "America/New_York",
    "alfred": "America/Chicago",  # FRED/ALFRED vintage dates are St. Louis dates
    "treasury": "America/New_York",
    "fredmd": "America/New_York",
    "philly_rtdsm": "America/New_York",
    "philly_spf": "America/New_York",
    "eurostat": "Europe/Luxembourg",
    "ecb": "Europe/Berlin",
    "ecb_rtd": "Europe/Berlin",
    "bundesbank": "Europe/Berlin",
    "cleveland_nowcast": "America/New_York",
    "atlanta_gdpnow": "America/New_York",
}


def _require_aware(at: datetime, what: str) -> datetime:
    if not isinstance(at, datetime):
        raise ValueError(f"{what} must be a datetime, got {type(at).__name__}")
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware, got naive {at.isoformat()}")
    return at.astimezone(UTC)


@dataclass(frozen=True)
class KnownAt:
    at: datetime
    kind: Literal["published", "collected"]
    basis: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", _require_aware(self.at, "known_at"))
        if self.kind not in KNOWN_AT_KINDS:
            raise ValueError(f"known_at kind must be one of {KNOWN_AT_KINDS}, got {self.kind!r}")
        if self.basis not in KNOWN_AT_BASES:
            raise ValueError(f"known_at basis must be one of {KNOWN_AT_BASES}, got {self.basis!r}")


@dataclass(frozen=True)
class ReleaseRule:
    provider: str
    release: str
    local_time: time
    tz: str
    effective_from: date
    source_url: str
    # Publication on the n-th business day after the given day. The day passed must be the
    # OBSERVATION day for a rule with offset_bdays > 0 (curves); an ALFRED vintage day is already
    # the publication day and needs a rule with offset 0.
    offset_bdays: int = 0
    business_calendar: str = "us_federal"

    def __post_init__(self) -> None:
        ZoneInfo(self.tz)  # raises on an unknown zone
        if self.business_calendar not in CALENDARS:
            raise ValueError(f"business_calendar must be one of {CALENDARS}")
        if self.offset_bdays < 0:
            raise ValueError("offset_bdays must be >= 0")
        if self.local_time.tzinfo is not None:
            raise ValueError("local_time is a wall-clock time; the zone goes in tz")
        if not self.source_url.startswith("https://"):
            raise ValueError(f"rule {self.provider}/{self.release}: source_url must be https")


def load_rules(path: Path | None = None) -> list[ReleaseRule]:
    """Read release-time rules (default: the packaged calendar/rules.toml)."""
    if path is None:
        raw = files("macro_data.calendar").joinpath("rules.toml").read_text(encoding="utf-8")
    else:
        raw = Path(path).read_text(encoding="utf-8")
    rows = tomllib.loads(raw).get("rule", [])
    out: list[ReleaseRule] = []
    seen: set[tuple[str, str, date]] = set()
    fields = {"provider", "release", "local_time", "tz", "effective_from", "source_url"}
    optional = {"offset_bdays", "business_calendar"}
    for r in rows:
        if not fields <= set(r) or set(r) - fields - optional:
            raise ValueError(
                f"release rule {r}: needs the keys {sorted(fields)} (optional {sorted(optional)})"
            )
        eff = r["effective_from"]
        if not isinstance(eff, date) or isinstance(eff, datetime):
            raise ValueError(f"release rule {r}: effective_from must be a TOML date")
        rule = ReleaseRule(
            provider=r["provider"],
            release=r["release"],
            local_time=time.fromisoformat(str(r["local_time"])),
            tz=r["tz"],
            effective_from=eff,
            source_url=r["source_url"],
            offset_bdays=int(r.get("offset_bdays", 0)),
            business_calendar=r.get("business_calendar", "us_federal"),
        )
        key = (rule.provider, rule.release, rule.effective_from)
        if key in seen:
            raise ValueError(f"duplicate release rule {key}")
        seen.add(key)
        out.append(rule)
    return out


def _local(day: date, at: time, tz: str) -> datetime:
    """A wall-clock time as UTC; an ambiguous or skipped local time takes the later instant."""
    zone = ZoneInfo(tz)
    a = datetime.combine(day, at, tzinfo=zone).astimezone(UTC)
    b = datetime.combine(day, at, tzinfo=zone).replace(fold=1).astimezone(UTC)
    return max(a, b)


def end_of_day(day: date, tz: str) -> datetime:
    """23:59:59 local time on ``day`` in zone ``tz``, as UTC."""
    return _local(day, time(23, 59, 59), tz)


def release_known_at(
    provider: str,
    release: str,
    day: date,
    rules: Sequence[ReleaseRule],
    *,
    calendar_time: datetime | None = None,
    tz: str | None = None,
) -> KnownAt:
    """known_at of a release on ``day``: calendar time, else rule time, else end of day.

    ``tz`` is the zone of the end-of-day fallback (default: the provider's zone in PROVIDER_TZ,
    else DEFAULT_TZ).
    """
    zone = tz or PROVIDER_TZ.get(provider, DEFAULT_TZ)
    if calendar_time is not None:
        at = _require_aware(calendar_time, "calendar_time")
        local = at.astimezone(ZoneInfo(zone))
        if local.date() < day:
            raise ValueError(
                f"calendar_time {at.isoformat()} is before the release day {day}: "
                "keep the later date"
            )
        if local.time() == time(0, 0):
            raise ValueError(f"calendar_time {at.isoformat()} looks date-only")
        return KnownAt(at, "published", "release_calendar")
    in_force = [
        r
        for r in rules
        if r.provider == provider and r.release in (release, "*") and r.effective_from <= day
    ]
    if in_force:
        rule = max(in_force, key=lambda r: (r.release != "*", r.effective_from))
        pub = add_business_days(day, rule.offset_bdays, rule.business_calendar)
        return KnownAt(_local(pub, rule.local_time, rule.tz), "published", "release_rule")
    return KnownAt(end_of_day(day, zone), "published", "date_end_of_day")


def _business_days_between(a: date, b: date, calendar: str) -> int:
    """Business days in (min, max]: Friday to Monday is 1."""
    lo, hi = min(a, b), max(a, b)
    n, d = 0, lo
    while d < hi:
        d += timedelta(days=1)
        if is_business_day(d, calendar):
            n += 1
    return n


def dates_agree(
    alfred_day: date,
    calendar_day: date,
    tolerance_bdays: int = 1,
    calendar: Literal["us_federal", "target"] = "us_federal",
) -> bool:
    """True when the two dates are at most ``tolerance_bdays`` business days apart, on the US
    federal calendar (US providers) or TARGET (euro-area providers).

    Two different dates are always at least 1 apart (a weekend date never matches Friday at
    tolerance 0).
    """
    if tolerance_bdays < 0:
        raise ValueError("tolerance_bdays must be >= 0")
    n = _business_days_between(alfred_day, calendar_day, calendar)
    if alfred_day != calendar_day:
        n = max(n, 1)
    return n <= tolerance_bdays
