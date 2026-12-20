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
# Zone used for the end-of-day fallback when a provider has no entry below. New York is later than
# every European zone, so an unknown provider never gets an earlier time than its own end of day
# for US and European providers (configurable through the tz argument).
DEFAULT_TZ = "America/New_York"
PROVIDER_TZ = {
    "bls": "America/New_York",
    "bea": "America/New_York",
    "census": "America/New_York",
    "fed": "America/New_York",
    "dol": "America/New_York",
    "nyfed": "America/New_York",
    "philly": "America/New_York",
    "cleveland": "America/New_York",
    "alfred": "America/New_York",
    "treasury": "America/New_York",
    "eurostat": "Europe/Luxembourg",
    "ecb": "Europe/Berlin",
    "bundesbank": "Europe/Berlin",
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

    def __post_init__(self) -> None:
        ZoneInfo(self.tz)  # raises on an unknown zone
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
    for r in rows:
        hh, mm = (int(x) for x in str(r["local_time"]).split(":"))
        rule = ReleaseRule(
            provider=r["provider"],
            release=r["release"],
            local_time=time(hh, mm),
            tz=r["tz"],
            effective_from=r["effective_from"],
            source_url=r["source_url"],
        )
        key = (rule.provider, rule.release, rule.effective_from)
        if key in seen:
            raise ValueError(f"duplicate release rule {key}")
        seen.add(key)
        out.append(rule)
    return out


def end_of_day(day: date, tz: str) -> datetime:
    """23:59:59 local time on ``day`` in zone ``tz``, as UTC."""
    return datetime.combine(day, time(23, 59, 59), tzinfo=ZoneInfo(tz)).astimezone(UTC)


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
    if calendar_time is not None:
        return KnownAt(
            _require_aware(calendar_time, "calendar_time"), "published", "release_calendar"
        )
    in_force = [
        r
        for r in rules
        if r.provider == provider and r.release == release and r.effective_from <= day
    ]
    if in_force:
        rule = max(in_force, key=lambda r: r.effective_from)
        at = datetime.combine(day, rule.local_time, tzinfo=ZoneInfo(rule.tz))
        return KnownAt(at, "published", "release_rule")
    zone = tz or PROVIDER_TZ.get(provider, DEFAULT_TZ)
    return KnownAt(end_of_day(day, zone), "published", "date_end_of_day")


def _business_days_between(a: date, b: date) -> int:
    """Weekdays in (min, max]: Friday to Monday is 1."""
    lo, hi = min(a, b), max(a, b)
    n, d = 0, lo
    while d < hi:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def dates_agree(alfred_day: date, calendar_day: date, tolerance_bdays: int = 1) -> bool:
    """True when the two dates are at most ``tolerance_bdays`` business days apart."""
    return _business_days_between(alfred_day, calendar_day) <= tolerance_bdays
