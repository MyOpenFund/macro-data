"""Euro-area figure stated in the lead of a Eurostat news release.

The first sentences of a release name the figure, its period and what it is compared with. They
are the only text the news feed keeps (from 2005 on), and the same sentences open the releases
kept by the Commission's press corner (2001 to 2004). ``read_lead`` returns the period and the
value or raises ``ParseError``: a wording it does not know never gives a guess.

Topics: ``unemployment`` (rate), ``hicp_flash`` (annual rate of the flash estimate), ``gdp``
(change on the previous quarter), ``industrial_production`` and ``retail_trade`` (change on the
previous month). A change is read only from a sentence that names both periods, and only when the
second is the one just before: from 2002 to 2007 retail releases open with the yearly change and
give the monthly one in the next sentence.
"""

from __future__ import annotations

import re
from datetime import date

from macro_data.adapters.base import ParseError

__all__ = ["TOPICS", "read_lead", "topic_of"]

LEAD_CHARS = 2500
# Longest delay seen since 2001 between the start of a period and its release, plus a margin.
MAX_LAG_DAYS = {
    "unemployment": 100,
    "hicp_flash": 45,
    "gdp": 210,
    "industrial_production": 125,
    "retail_trade": 125,
}

_MONTHS = (
    "january february march april may june july august september october november december"
).split()
_MONTH = "|".join(_MONTHS)
_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_EA = r"(?:the )?euro[- ]?(?:zone|area)"
_MOVE = (
    r"(?:(?P<up>rose|increased|grew|gained|went up|expanded|jumped)"
    r"|(?P<down>fell|decreased|declined|dropped|contracted|went down|shrank))"
    r"(?: slightly| again| sharply| further)?(?: by)? (?P<value>\d+(?:\.\d+)?) ?%"
    r"|(?P<flat>(?:remained|was|were|stayed) (?:nearly |almost )?(?:stable|unchanged)"
    r"|did not change)"
)
# "rose by 0.4% in (both) the euro area ..."
_MOVE_IN_EA = re.compile(rf"(?:{_MOVE})(?: both)? in (?:the )?(?:both )?(?:{_EA}|zones)\b", re.I)
# "Euro-zone (and EU15) GDP (both) grew by 0.1%"
# "fell by 0.5% and 0.1% respectively", after a sentence that names the euro area first
_MOVE_RESPECTIVE = re.compile(rf"(?:{_MOVE}) and (?:by )?\d+\.\d ?% respectively", re.I)
# "GDP recorded 0.0% growth in the euro-zone" (May 2003); a negative growth has another wording
_RECORDED = re.compile(rf"GDP (?P<up>recorded) (?P<value>\d+\.\d) ?% growth in {_EA}", re.I)
_EA_GDP_MOVE = re.compile(rf"{_EA}(?: and (?:the )?EU ?\d*)? GDP (?:both )?(?:{_MOVE})", re.I)
# a month with a day before it is the date of the release
_PERIOD_MONTH = re.compile(
    rf"(?<!\b\d )(?<!\b\d\d )(?<!\dst )(?<!\dnd )(?<!\drd )(?<!\dth )"
    rf"(?<!\d st )(?<!\d nd )(?<!\d rd )(?<!\d th )\b({_MONTH})\b(?: (\d{{4}}))?",
    re.I,
)
_PERIOD_QUARTER = re.compile(r"\b(first|second|third|fourth) quarter (?:of )?(\d{4})", re.I)
_PREVIOUS_QUARTER = re.compile(r"compared (?:to|with) the previous quarter", re.I)
_UNEMPLOYMENT = (
    re.compile(
        r"unemployment(?: rate)? (?:stood at|was|was unchanged at"
        r"|remained(?: stable| unchanged)? at|rose to|fell to|increased to|decreased to|dropped to)"
        rf" (?P<value>\d+\.\d) ?% in (?P<month>{_MONTH})(?: (?P<year>\d{{4}}))?",
        re.I,
    ),
    re.compile(
        rf"In (?P<month>{_MONTH}) (?P<year>\d{{4}})\b[^.]*?, the euro area seasonally[- ]adjusted "
        r"unemployment rate (?:was|[^.]*?reaching) (?P<value>\d+\.\d) ?%",
        re.I,
    ),
)
_HICP = re.compile(
    r"annual inflation is expected to be (?P<value>-?\d+\.\d) ?%"
    rf" in (?P<month>{_MONTH})(?: (?P<year>\d{{4}}))?",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.%a-z0-9])\. (?=[A-Z])|(?<=[a-z0-9])\.(?=[A-Z][a-z])")
_SUBJECT = {
    "industrial_production": re.compile(r"industrial production|total industry", re.I),
    "retail_trade": re.compile(r"retail (?:trade|sales)", re.I),
}
_TITLES = (
    (
        "unemployment",
        re.compile(r"unemployment(?: rate)?(?: down| up| at| stable| unch| steady)", re.I),
    ),
    ("hicp_flash", re.compile(r"inflation (?:rate )?estimated", re.I)),
    ("industrial_production", re.compile(r"\bindustrial production\b", re.I)),
    ("retail_trade", re.compile(r"\bretail trade\b", re.I)),
    (
        "gdp",
        re.compile(
            r"^(?!.*\bof GDP\b)(?!.*G20).*\bGDP (?:and EU ?\d* )?(?:both )?"
            r"(?:up|down|stable|unch|grew|growth)",
            re.I,
        ),
    ),
)
TOPICS = tuple(t for t, _ in _TITLES)


def topic_of(title: str, text: str = "") -> str | None:
    """Topic of a release from its title; None when it is not one of ``TOPICS``. A flash estimate
    of inflation has the title of a full release from 2013 on: its text decides."""
    t = " ".join((title or "").split())
    if re.search(r"\binflation\b", t, re.I) and _HICP.search(_clean(text)[:LEAD_CHARS]):
        return "hicp_flash"
    return next((name for name, rx in _TITLES if rx.search(t)), None)


def _clean(text: str) -> str:
    """One line, without footnote marks (``trade1``, ``July 2004 3``, ``June\u00b3``)."""
    t = re.sub(r"[\u00b9\u00b2\u00b3\u2070-\u2079]", " ", text.replace("\xa0", " "))
    t = re.sub(r"(?i)\b(euro)- (?=zone|area)", r"\1-", " ".join(t.split()))
    # PDF text of 2005: "December 200 43" is 2004 with footnote 3
    t = re.sub(r"\b(20\d) (\d)[1-9](?=,)", r"\1\2", t)
    t = re.sub(r"(?<=[a-z])[1-9](?=[ ,]|\.(?!\d))", "", t)
    t = re.sub(r"(?<=[a-z]) [1-9](?:,[1-9])?(?=(?: ?,| ?\.(?!\d)| [a-z(]| GDP| \d{4}\b))", "", t)
    t = re.sub(r"(?<=\b\d{4}) [1-9](?:,[1-9])?(?=(?: ?,| ?\.(?!\d)| [a-z(]))", "", t)
    t = re.sub(r"\(EA ?\d\d\) ?", "", t)
    t = re.sub(r", (?=Compared (?:to|with) )", ". ", t)  # a comma for a full stop, August 2005
    return re.sub(r" (?=[,.])", "", re.sub(r" +", " ", t))


def _month(name: str, year: int) -> date:
    return date(year, _MONTHS.index(name.lower()) + 1, 1)


def _dated(name: str, year: str | None, day: date) -> date:
    if year:
        return _month(name, int(year))
    d = _month(name, day.year)
    return d if d < day else _month(name, day.year - 1)


def _before(d: date, months: int) -> date:
    n = d.year * 12 + d.month - 1 - months
    return date(n // 12, n % 12 + 1, 1)


def _signed(m: re.Match) -> float:
    if m.groupdict().get("flat"):
        return 0.0
    return float(m.group("value")) * (1 if m.group("up") else -1)


def _two_months(sentence: str) -> tuple[date, date] | None:
    """The first month a sentence names and the first other one (never the day of the release); a
    missing year is the nearest one that puts the second month before the first."""
    found = [m.groups() for m in _PERIOD_MONTH.finditer(sentence)]
    if not found or not found[0][1]:
        return None
    ref = _month(found[0][0], int(found[0][1]))
    for name, year in found[1:]:
        if year:
            other = _month(name, int(year))
        else:
            other = _month(name, ref.year)
            other = other if other <= ref else _month(name, ref.year - 1)
        if other != ref:
            return ref, other
    return None


def _monthly(topic: str, sentences: list[str]) -> tuple[date, float]:
    ref: date | None = None
    opened: date | None = None  # "In April 2020, the measures ...", the sentence before
    for s in sentences:
        if ref is not None:  # after the yearly change: "Compared to June 2004, sales rose by ..."
            m = _PERIOD_MONTH.match(re.sub(r"^Compared (?:to|with) ", "", s))
            move = _MOVE_IN_EA.search(s) or _MOVE_RESPECTIVE.search(s)
            # "industrial production in capital goods": a component
            part = re.search(rf"(?:{_SUBJECT[topic].pattern}) (?:in|of|for)\b", s, re.I)
            if s.startswith("Compared") and m and m.group(2) and move and not part:
                if _month(m.group(1), int(m.group(2))) == _before(ref, 1):
                    return ref, _signed(move)
            continue
        move = _MOVE_IN_EA.search(s)
        pair = _two_months(s)
        opening = re.findall(rf"(?i)\bin ({_MONTH}) (\d{{4}}),", s)
        months = [_month(n, int(y)) for n, y in _PERIOD_MONTH.findall(s) if y]
        # "..., production fell by 17.1% compared with March 2020": a sentence that opens with its
        # own month states that month's (revised) figure, never the one before's
        continues = re.search(r"(?i)\bcompared (?:to|with)\b", s) and " when " not in s
        if pair is None and opened and continues and not opening:
            pair = (opened, months[0]) if months == [_before(opened, 1)] else None
        opened = _month(opening[-1][0], int(opening[-1][1])) if opening else None
        if not _SUBJECT[topic].search(s) or move is None or pair is None:
            continue
        if pair[1] == _before(pair[0], 1):
            return pair[0], _signed(move)
        if pair[1] == _before(pair[0], 12):
            ref = pair[0]
            continue
        break
    raise ParseError(f"{topic}: no change on the previous month in the lead")


def read_lead(topic: str, text: str, day: date) -> tuple[date, float]:
    """``_read_lead``, refused when the period is not a recent one: a first figure comes within
    ``MAX_LAG_DAYS`` of the start of its period."""
    start, value = _read_lead(topic, text, day)
    if not 0 < (day - start).days <= MAX_LAG_DAYS[topic]:
        raise ParseError(f"{topic}: period {start} is not one a release of {day} states first")
    return start, value


def _read_lead(topic: str, text: str, day: date) -> tuple[date, float]:
    """``(period start, value)`` of the euro area in the lead of a release on ``topic``
    published on ``day`` (which gives the year of a month stated without one)."""
    if topic not in TOPICS:
        raise ValueError(f"unknown topic {topic!r}")
    flat = _clean(text)[:LEAD_CHARS]
    if topic in ("unemployment", "hicp_flash"):
        patterns = _UNEMPLOYMENT if topic == "unemployment" else (_HICP,)
        found = [m for rx in patterns for m in rx.finditer(flat)]
        for m in sorted(found, key=lambda m: m.start()):  # the headline comes first
            sentence = flat[: m.start()].rsplit(". ", 1)[-1] + m.group()
            # not the EU, a member state or the young
            if re.search(_EA, sentence, re.I) and not re.search(
                r"\b(?:youth|young|among)\b", sentence
            ):
                return _dated(m.group("month"), m.group("year"), day), float(m.group("value"))
        raise ParseError(f"{topic}: no rate with its month in the lead")
    sentences = _SENTENCE.split(flat)
    if topic != "gdp":
        return _monthly(topic, sentences)
    for s in sentences:
        move = (
            _EA_GDP_MOVE.search(s) or ("GDP" in s and _MOVE_IN_EA.search(s)) or _RECORDED.search(s)
        )
        # "grew by 0.3% in the third quarter of ...", else "In the third quarter of ..., GDP grew"
        quarter = move and (
            _PERIOD_QUARTER.search(s, move.end())
            or next(iter(list(_PERIOD_QUARTER.finditer(s, 0, move.start()))[::-1]), None)
        )
        if quarter and _PREVIOUS_QUARTER.search(s):
            q = _QUARTERS[quarter.group(1).lower()]
            return date(int(quarter.group(2)), 3 * q - 2, 1), _signed(move)
    raise ParseError("gdp: no change on the previous quarter in the lead")
