from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data import pipeline
from macro_data.adapters.base import ParseError
from macro_data.adapters.calendars import CalendarAdapter, parse_ics
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_releases, calendar_times
from macro_data.catalog import load_catalog
from macro_data.contracts import MACRO_RELEASES
from macro_data.timing import load_rules

FIX = Path(__file__).parent / "fixtures" / "calendars"
RULES = load_rules()
CAT = load_catalog()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def rows(name, cal, code):
    return parse_ics((FIX / name).read_bytes(), cal, code, name).to_pylist()


def test_ics_times_to_utc():
    bls = rows("bls.ics", "bls", "bls_calendar")
    assert {r["release_id"] for r in bls} == {"bls.cpi", "bls.employment_situation"}
    emp = next(r for r in bls if r["release_id"] == "bls.employment_situation")
    # 2025-01-10 08:30 US-Eastern (EST) = 13:30 UTC
    assert emp["scheduled_day"] == date(2025, 1, 10) and emp["scheduled_at"] == utc(
        2025, 1, 10, 13, 30
    )
    bea = rows("bea.ics", "bea", "bea_calendar")
    gdp = [r for r in bea if r["release_id"] == "bea.gdp"]
    assert {r["round"] for r in gdp} == {"advance", "second", "third"}
    assert all(r["reference_period"] and "Q" in r["reference_period"] for r in gdp)
    es = rows("eurostat_economy.ics", "eurostat", "eurostat_calendar")
    flash = [r for r in es if r["round"] == "flash" and r["release_id"] == "eurostat.hicp"]
    assert flash and all(r["scheduled_at"] is None for r in flash)  # dates only
    assert not any(r["release_name"] == "House price index" for r in es)  # not mapped


def test_eurostat_theme_calendars():
    pop = rows("eurostat_population.ics", "eurostat", "eurostat_calendar")
    ind = rows("eurostat_industry.ics", "eurostat", "eurostat_calendar")
    assert {r["release_id"] for r in pop} == {"eurostat.unemployment"}
    assert {r["release_id"] for r in ind} == {
        "eurostat.industrial_production",
        "eurostat.retail_trade",
    }


@pytest.mark.parametrize(
    "payload",
    [
        b"<html>Access Denied</html>",
        b"BEGIN:VCALENDAR\nEND:VCALENDAR\n",
        b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Consumer Price Index\nEND:VEVENT\nEND:VCALENDAR\n",
        b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;TZID=Mars/Olympus:20250110T083000\n"
        b"SUMMARY:Consumer Price Index\nEND:VEVENT\nEND:VCALENDAR\n",
    ],
)
def test_calendar_unexpected_layout_raises(payload):
    with pytest.raises(ParseError):
        parse_ics(payload, "bls", "bls_calendar", "x")


def test_bls_needs_contact(monkeypatch):
    from macro_data.adapters.base import FetchRequest

    monkeypatch.delenv("MACRO_DATA_CONTACT_EMAIL", raising=False)
    from macro_data.adapters.base import MissingKeyError

    with pytest.raises(MissingKeyError, match="MACRO_DATA_CONTACT_EMAIL"):
        list(CalendarAdapter("bls").fetch(FetchRequest("calendar", ())))


def ev(day: str, time: str | None = None, title="Consumer Price Index") -> str:
    dt = f"DTSTART;TZID=US-Eastern:{day}T{time}" if time else f"DTSTART;VALUE=DATE:{day}"
    return f"BEGIN:VEVENT\n{dt}\nSUMMARY:{title}\nEND:VEVENT\n"


def cal(*events: str) -> bytes:
    return ("BEGIN:VCALENDAR\n" + "".join(events) + "END:VCALENDAR\n").encode()


def put(archive, payload, at):
    archive.put(
        FetchResult("bls_calendar", "bls:0", "calendar", payload, "text/calendar", at, "ok")
    )


def build(archive, now=None):
    return build_releases(
        archive,
        RULES,
        {"bls_calendar": CalendarAdapter("bls", contact="x")},
        source_code="bls_calendar",
        rule_version=1,
        now=now or utc(2026, 12, 31),
    ).table


@pytest.fixture
def archive(tmp_path):
    return RawArchive(tmp_path / "a")


def test_release_rows_do_not_name_series():
    # published rows are immutable: a series added to a release must not change them
    assert "series_ids" not in MACRO_RELEASES.schema.names
    assert CAT.series_of_release("bls.cpi") == [
        "us_cpi_core_sa_index",
        "us_cpi_nsa_index",
        "us_cpi_sa_index",
    ]


def test_future_release_known_at_is_fetch_time(archive):
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 20))
    (r,) = build(archive).to_pylist()
    assert r["known_at"] == utc(2026, 11, 20) and r["released_at"] is None
    assert r["scheduled_at"] == utc(2026, 12, 10, 13, 30)
    assert (r["known_at_kind"], r["known_at_basis"]) == ("collected", "fetch_time")
    put(archive, cal(ev("20261210", "083000")), utc(2026, 12, 11))
    t = build(archive)
    assert t.schema == MACRO_RELEASES.schema
    later = t.to_pylist()[-1]
    assert (
        later["released_at"] == utc(2026, 12, 10, 13, 30)
        and later["known_at"] == later["released_at"]
    )
    expected = (utc(2026, 12, 10, 13, 30), "release_calendar")
    assert calendar_times(t) == {("bls.cpi", date(2026, 12, 10)): expected}


def test_calendar_captured_after_the_event_never_dates_it(archive):
    # only schedules captured before the release feed observation dating: a late capture
    # cannot change rows built before it (rerun stability)
    put(archive, cal(ev("20261210", "083000")), utc(2026, 12, 11))
    assert calendar_times(build(archive)) == {}


def test_release_moved_new_row(archive):
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 20))
    put(archive, cal(ev("20261212", "083000")), utc(2026, 11, 25))  # moved two days later
    days = [r["valid_date"] for r in build(archive).to_pylist()]
    assert days == [date(2026, 12, 10), date(2026, 12, 12)]


def test_unchanged_capture_not_reemitted_and_future_held(archive):
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 20))
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 21))
    assert build(archive).num_rows == 1


def test_date_only_event_uses_rule(archive):
    archive.put(
        FetchResult(
            "eurostat_calendar",
            "eurostat:0",
            "calendar",
            cal(ev("20260302", title="Flash estimate inflation euro area")),
            "t",
            utc(2026, 3, 5),
            "ok",
        )
    )
    t = build_releases(
        archive,
        RULES,
        {"eurostat_calendar": CalendarAdapter("eurostat")},
        source_code="eurostat_calendar",
        rule_version=1,
        now=utc(2026, 12, 31),
    ).table.to_pylist()
    assert (
        t[0]["released_at"] == utc(2026, 3, 2, 10, 0) and t[0]["known_at_basis"] == "release_rule"
    )
    assert t[0]["round"] == "flash" and t[0]["reference_period"] == "unstated"


def test_unreadable_capture_superseded_and_lenient(archive):
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 20))
    put(archive, b"<html>Access Denied</html>", utc(2026, 11, 21))
    # newest capture unreadable: the calendar's own build fails, dating stays lenient
    with pytest.raises(ParseError):
        build(archive)
    lenient = build_releases(
        archive,
        RULES,
        {"bls_calendar": CalendarAdapter("bls", contact="x")},
        source_code="bls_calendar",
        rule_version=1,
        now=utc(2026, 12, 31),
        lenient=True,
    )
    assert calendar_times(lenient.table)  # the good capture still dates observations
    put(archive, cal(ev("20261210", "083000")), utc(2026, 11, 22))
    assert build(archive).num_rows == 1  # superseded by a later readable capture


def test_pipeline_keeps_the_calendar_findings_and_its_outcome(archive):
    # a page of refusal, then a calendar whose titles changed: rows may silently stop
    put(archive, b"<html>Access Denied</html>", utc(2026, 11, 19))
    put(archive, cal(ev("20261210", "083000", "CPI for All Urban Consumers")), utc(2026, 11, 20))
    adapters = {"bls_calendar": CalendarAdapter("bls", contact="x")}
    step = pipeline.build(archive, CAT, RULES, adapters, source_code="bls_calendar")
    assert [(f.code, f.provider_key) for f in step.findings] == [
        ("superseded_bad_payload", "bls:0"),
        ("calendar_no_mapped_event", "bls:0"),
    ]
    assert step.status == "ok" and step.counts["releases"] == 0  # reported, never counted
