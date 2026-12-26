"""Corrected dates: vintages a provider dated before their values were published.

``calendar/date_corrections.toml`` lists every case with its reason and its evidence. The build
gives the listed vintage of the listed series (of the listed ``periods`` only, when the entry names
some: the vintage also holds values dated right) the corrected ``known_at`` and says so on the row:
``known_at_basis = corrected``, ``known_at_provider`` (the time the row would have had) and
``date_correction_id`` (the entry). No other row changes. ``read.date_corrections`` returns the
list, and ``docs/DATA_ISSUES.md`` is generated from it:

    python -m macro_data.corrections > docs/DATA_ISSUES.md
"""

from __future__ import annotations

import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib import resources
from pathlib import Path

__all__ = ["CERTAINTIES", "DateCorrection", "load_corrections", "render_data_issues"]

CERTAINTIES = ("proven", "precaution")
_FIELDS = {
    "id",
    "source_code",
    "series_ids",
    "vintage_day",
    "known_at",
    "certainty",
    "reason",
    "evidence_url",
}
_OPTIONAL = {"periods"}


@dataclass(frozen=True)
class DateCorrection:
    id: str
    source_code: str
    series_ids: tuple[str, ...]
    vintage_day: date  # as the provider dates it
    known_at: datetime  # corrected, UTC
    certainty: str  # proven: the value was published later; precaution: it may have been
    reason: str
    evidence_url: str
    periods: tuple[str, ...] = ()  # period labels; empty = every period of the vintage


def load_corrections(path: Path | None = None) -> tuple[DateCorrection, ...]:
    """The packaged corrections, or those of ``path``. A malformed file raises ``ValueError``."""
    if path is None:
        raw = (resources.files("macro_data") / "calendar" / "date_corrections.toml").read_text()
    else:
        raw = path.read_text()
    out: list[DateCorrection] = []
    ids: set[str] = set()
    owned: set[tuple[str, str, date]] = set()
    for d in tomllib.loads(raw).get("correction", []):
        what = f"date correction {d.get('id')!r}"
        if not _FIELDS <= set(d) <= _FIELDS | _OPTIONAL:
            raise ValueError(f"{what}: fields must be {sorted(_FIELDS)}, optional: periods")
        if d["id"] in ids:
            raise ValueError(f"{what}: duplicate id")
        ids.add(d["id"])
        if d["certainty"] not in CERTAINTIES:
            raise ValueError(f"{what}: certainty must be one of {CERTAINTIES}")
        if type(d["vintage_day"]) is not date:
            raise ValueError(f"{what}: vintage_day must be a date")
        at = d["known_at"]
        if not isinstance(at, datetime) or at.tzinfo is None:
            raise ValueError(f"{what}: known_at must carry its UTC offset")
        if not d["series_ids"] or not d["reason"] or not d["evidence_url"]:
            raise ValueError(f"{what}: series_ids, reason and evidence_url must not be empty")
        labels = d.get("periods", ["all"])
        if type(labels) is not list or not labels or any(type(x) is not str for x in labels):
            raise ValueError(f"{what}: periods must be a list of labels; leave it out for all")
        for sid in d["series_ids"]:
            k = (d["source_code"], sid, d["vintage_day"])
            if k in owned:
                raise ValueError(f"{what}: {sid} {d['vintage_day']} is already corrected")
            owned.add(k)
        out.append(
            DateCorrection(
                **{
                    **d,
                    "series_ids": tuple(d["series_ids"]),
                    "periods": tuple(d.get("periods", ())),
                    "known_at": _utc(at),
                }
            )
        )
    return tuple(out)


def _utc(t: datetime) -> datetime:
    return t.astimezone(UTC)


def index(
    corrections: Iterable[DateCorrection], source_code: str
) -> dict[tuple[str, date], DateCorrection]:
    """``{(series_id, vintage day): correction}`` of one source."""
    return {
        (sid, c.vintage_day): c
        for c in corrections
        if c.source_code == source_code
        for sid in c.series_ids
    }


_INTRO = """# Data issues

What a user should know before trusting a date or a value. Generated from
`src/macro_data/calendar/date_corrections.toml` (`python -m macro_data.corrections`); do not edit.

## Corrected dates

Providers sometimes date a value before it was published. The cases found are corrected, and each
corrected row says so: `known_at_basis` is `corrected`, `known_at_provider` keeps the time the row
would have had, `date_correction_id` names the entry below. `read.series_asof`,
`read.first_release` and `read.vintage_matrix` warn with `DateCorrectedWarning`;
`read.date_corrections()` returns this list.

- **proven**: the value was published after the provider's date.
- **precaution**: an official release came the next morning and the values cannot tell whether the
  provider already had it. The later time is used: a few hours late is safe, early is not.

A correction applies to everything the provider filed under that date, unless the reason names one
day or month: a revision filed with it moves too, since it cannot be told apart. In the table,
21:59 and 22:59 UTC are the end of the day in Europe.

`macro-data acceptance` and the daily job compare the first value of each period with the official
Eurostat release (`known_before_release`), so a new case is reported when it concerns a first
value. A revision dated too early is not detected. Published rows are never changed: a case added
here after its row was published adds the corrected row beside the early one (same value, later
`known_at`), and the early row stays until a `RULE_VERSION` bump republishes the rows without it.
Until then `first_release` and reads before the corrected time return the early row, and the daily
job stays degraded.
"""

_LIMITS = """
## Known limits

- **Euro-area revisions** (inflation, unemployment, GDP level, sentiment) come from the ECB
  Real-Time Database until the end of 2027. It has about eight vintages a year, so a revision often
  arrives days or weeks after its publication. Its dates were compared one by one with the
  releases since 2001 in December 2026: the cases above are the only ones found. First
  published values of inflation and unemployment come from the release itself, at its time;
  `ea_gdp_real` and `ea_esi` have the ECB dates only.
- **Euro-area core inflation, GDP growth, and the monthly change of industrial production and
  retail trade** have their first published values (core inflation since 2015, the others since
  2001) but no dated revisions: their full history is tier C, refused unless `allow_tier_c=True`.
- **Euro-area GDP growth** is the first estimate available: about ten weeks after the quarter in
  2001-2002, then 45 days (flash), then 30 days (preliminary flash) from 2016.
- **The euro area grew** from 12 to 21 countries: a first value covers the countries of its day.
- **Eurostat releases corrected in place** (inflation of January 2015 and January 2026, GDP of
  13 May 2016 and 15 May 2019, industrial production of December 2024) are left out: Eurostat
  overwrote the original value. Before 2025 the news feed does not mark a corrected text, so an
  older correction could be read as a first value; none was found.
- **US consumer price vintages** each have their own index base (changed in 1953, 1962, 1971 and
  1988 for the unadjusted index): compare values of one vintage only.
- **Old US retail sales** (`us_retail_sales_sic`): for March 1970 to February 1972 and June 1991
  to March 1992 the first value held comes a month later than usual, probably the first revision.
- **US October 2025**: the consumer price index and the unemployment rate have no first value.
- **Times before 1990** are the end of the day: the hour of old releases is not documented.
"""


def render_data_issues(corrections: Sequence[DateCorrection] | None = None) -> str:
    """The text of ``docs/DATA_ISSUES.md``."""
    cs = load_corrections() if corrections is None else corrections
    n = Counter(c.certainty for c in cs)
    lines = [
        _INTRO,
        f"{len(cs)} entries: {n['proven']} proven, {n['precaution']} precaution.",
        "",
        "| Series | Provider's date | Corrected (UTC) | Certainty | Reason |",
        "|---|---|---|---|---|",
    ]
    for c in sorted(cs, key=lambda c: (c.source_code, c.series_ids, c.vintage_day)):
        names = ", ".join(f"`{s}`" for s in c.series_ids)
        lines.append(
            f"| {names} | {c.vintage_day} ({c.source_code}) | {c.known_at:%Y-%m-%d %H:%M} | "
            f"{c.certainty} | {c.reason} ([evidence]({c.evidence_url})) |"
        )
    return "\n".join(lines) + "\n" + _LIMITS


if __name__ == "__main__":
    print(render_data_issues(), end="")
