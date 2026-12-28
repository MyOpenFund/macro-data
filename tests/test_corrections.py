"""Corrected dates: the packaged file, the build, the reads and the permanent check."""

import dataclasses
import json
import warnings
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from test_build import CAT, NOW, alfred_fetch, archive, build, o, rows_for  # noqa: F401
from test_read import make_store, obs

from macro_data import corrections as mc
from macro_data import read
from macro_data.acceptance import check_known_before_release, early_values
from macro_data.catalog import load_catalog
from macro_data.vocab import KNOWN_AT_BASES, SOURCE_CODES

ALL = mc.load_corrections()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def fix(day, at, sid="us_cpi_core", **kw):
    d = {
        "id": "x1",
        "source_code": "alfred",
        "series_ids": (sid,),
        "vintage_day": day,
        "known_at": at,
        "certainty": "proven",
        "reason": "r",
        "evidence_url": "https://example.org",
    }
    return mc.DateCorrection(**{**d, **kw})


# --- the packaged list ---------------------------------------------------------------------------


def test_packaged_list():
    known = load_catalog().entries
    assert "corrected" in KNOWN_AT_BASES
    assert Counter((c.source_code, len(c.series_ids)) for c in ALL) == {
        ("ecb_rtd", 1): 36,
        ("ecb_rtd", 3): 1,
        ("alfred", 2): 3,
        ("alfred", 11): 2,
    }
    for c in ALL:
        assert c.source_code in SOURCE_CODES and set(c.series_ids) <= set(known), c.id
        # never earlier than the provider's day, and never more than a month later
        assert timedelta(0) <= c.known_at.date() - c.vintage_day <= timedelta(days=30), c.id
        assert c.evidence_url.startswith("https://"), c.id


@pytest.mark.parametrize(
    ("sid", "day", "at"),
    [
        ("ea_hicp_yoy", date(2015, 7, 15), utc(2015, 7, 16, 9)),
        ("ea_unemployment_rate", date(2020, 4, 29), utc(2020, 4, 30, 9)),
        ("ea_gdp_real", date(2019, 3, 6), utc(2019, 3, 7, 10)),
        # 11:00 Luxembourg before 2015 too, whatever the news feed says
        ("ea_gdp_real", date(2010, 9, 1), utc(2010, 9, 2, 9)),
        ("ea_hicp_yoy", date(2009, 1, 14), utc(2009, 1, 15, 10)),
        ("ea_unemployment_rate", date(2005, 11, 30), utc(2005, 12, 1, 10)),
        ("ea_unemployment_rate", date(2004, 6, 30), utc(2004, 7, 1, 21, 59, 59)),
        ("ea_gdp_real", date(2003, 3, 5), utc(2003, 3, 6, 22, 59, 59)),
        ("ea_gdp_real", date(2007, 1, 10), utc(2007, 2, 7, 22, 59, 59)),
        ("ea_esi", date(2005, 6, 1), utc(2005, 6, 30, 21, 59, 59)),
        ("us_pce_core_price_index", date(2026, 1, 22), utc(2026, 1, 22, 15)),
        ("us_h15_cmt_10y", date(2015, 4, 2), utc(2015, 4, 3, 20, 30)),
    ],
)
def test_corrected_times(sid, day, at):
    assert [c.known_at for c in ALL if sid in c.series_ids and c.vintage_day == day] == [at]


@pytest.mark.docs
def test_docs_in_step():
    page = Path(__file__).parents[1] / "docs" / "DATA_ISSUES.md"
    assert page.read_text() == mc.render_data_issues(), "python -m macro_data.corrections > docs/…"


def entry_text(**kw):
    d = {
        "id": '"a"',
        "source_code": '"alfred"',
        "series_ids": '["s"]',
        "vintage_day": "2020-01-01",
        "known_at": "2020-01-02T10:00:00+01:00",
        "certainty": '"proven"',
        "reason": '"r"',
        "evidence_url": '"u"',
    } | kw
    return "[[correction]]\n" + "\n".join(f"{k} = {v}" for k, v in d.items() if v) + "\n"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (entry_text(certainty='"maybe"'), "certainty"),
        (entry_text(known_at="2020-01-02T10:00:00"), "UTC offset"),
        (entry_text(vintage_day="2020-01-01T00:00:00"), "vintage_day"),
        (entry_text(reason=None), "fields"),
        (entry_text(series_ids="[]"), "empty"),
        (entry_text(periods="[]"), "periods"),
        (entry_text(periods="[2020-01-01]"), "periods"),
        (entry_text(periods='"2020-01-01"'), "periods"),
        (entry_text() * 2, "duplicate id"),
        (entry_text() + entry_text(id='"b"'), "already corrected"),
    ],
)
def test_malformed_file_refused(tmp_path, text, message):
    f = tmp_path / "c.toml"
    f.write_text(text)
    with pytest.raises(ValueError, match=message):
        mc.load_corrections(f)


# --- the build -----------------------------------------------------------------------------------


def three_vintages(archive):  # noqa: F811
    alfred_fetch(
        archive,
        [
            o("2026-09-01", "330.1", "2026-10-15", "2026-11-12"),
            o("2026-09-01", "330.2", "2026-11-13"),
            o("2026-10-01", "331.0", "2026-11-13"),
        ],
    )


def test_only_the_listed_vintage_moves(archive):  # noqa: F811
    three_vintages(archive)
    before = build(archive, corrections=[]).table.to_pylist()
    at = utc(2026, 11, 14, 15)
    res = build(archive, corrections=[fix(date(2026, 11, 13), at)])
    after = res.table.to_pylist()
    assert not [f for f in res.findings if "correction" in f.code]
    moved = [r for r in after if r["date_correction_id"]]
    assert {(r["period"], r["value"]) for r in moved} == {("2026-09", 330.2), ("2026-10", 331.0)}
    old = {(r["period"], r["value"]): r for r in before}
    for r in after:
        was = old[r["period"], r["value"]]
        if r["date_correction_id"]:
            assert r["known_at"] == at and r["known_at_basis"] == "corrected"
            assert r["known_at_provider"] == was["known_at"] and r["date_correction_id"] == "x1"
        else:
            assert r == was and r["known_at_provider"] is None


def test_a_correction_never_makes_a_value_known_earlier(archive):  # noqa: F811
    three_vintages(archive)
    early = build(archive, corrections=[fix(date(2026, 11, 13), utc(2026, 11, 1))])
    assert early.table.equals(build(archive, corrections=[]).table)
    # an entry that changes nothing is reported
    assert "date_correction_unmatched" in [f.code for f in early.findings]


def test_a_correction_can_name_its_periods(archive):  # noqa: F811
    three_vintages(archive)
    one = dataclasses.replace(fix(date(2026, 11, 13), utc(2026, 11, 14, 15)), periods=("2026-10",))
    rows = build(archive, corrections=[one]).table.to_pylist()
    assert [r["period"] for r in rows if r["date_correction_id"]] == ["2026-10"]
    # the two H.15 days also hold the yields of the day before, dated right
    assert {c.periods for c in ALL if c.id.startswith("us-h15")} == {
        ("2015-04-01",),
        ("2015-04-02",),
    }


def test_correction_without_its_vintage_is_reported(archive):  # noqa: F811
    three_vintages(archive)

    def codes(*fixes):
        res = build(archive, corrections=fixes)
        return [f.code for f in res.findings if f.code == "date_correction_unmatched"]

    at = utc(2026, 11, 14)
    assert codes(fix(date(2026, 11, 1), at)) == ["date_correction_unmatched"]
    assert codes(fix(date(2020, 1, 1), at)) == []  # the archive does not go that far
    assert codes(fix(date(2026, 11, 1), at, sid="us_other")) == []  # nor hold that series
    assert codes(fix(date(2026, 11, 1), at, source_code="ecb_rtd")) == []


# --- the reads ----------------------------------------------------------------------------------


def corrected(row, provider):
    return row | {
        "known_at_basis": "corrected",
        "known_at_provider": provider,
        "date_correction_id": "ecb-x",
    }


def test_reads_show_and_warn_once(tmp_path):
    q1, q2 = date(2020, 1, 1), date(2020, 4, 1)
    rows = [
        obs("GDPC1", q1, 1.0, utc(2020, 4, 29)),
        corrected(obs("GDPC1", q2, 2.0, utc(2020, 7, 31, 9)), utc(2020, 7, 30, 22)),
    ]
    with make_store(tmp_path, "c", rows) as store:
        for call in (
            lambda: read.series_asof(store, "us_gdp_real", utc(2021, 1, 1)),
            lambda: read.first_release(store, "us_gdp_real"),
        ):
            with pytest.warns(read.DateCorrectedWarning, match="1 value with") as seen:
                got = {r["period_start"]: r for r in call().to_pylist()}
            assert len(seen) == 1
            assert got[q1]["date_correction_id"] is None and got[q1]["known_at_provider"] is None
            assert got[q2]["date_correction_id"] == "ecb-x"
            assert got[q2]["known_at_provider"] == utc(2020, 7, 30, 22)
        with pytest.warns(read.DateCorrectedWarning):
            read.vintage_matrix(store, "us_gdp_real", date(2020, 1, 1), date(2020, 12, 31))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            # just before the corrected time the value is absent, and nothing warns
            t = read.series_asof(store, "us_gdp_real", utc(2020, 7, 31, 8))
            read.vintage_matrix(store, "us_gdp_real", date(2020, 1, 1), date(2020, 5, 31))
        assert t["period_start"].to_pylist() == [q1]


def test_date_corrections_table():
    t = read.date_corrections()
    assert t.num_rows == sum(len(c.series_ids) for c in ALL)
    hicp = read.date_corrections("ea_hicp_yoy").to_pylist()
    assert len(hicp) == 8 and {r["certainty"] for r in hicp} == {"proven"}
    assert [r["vintage_day"] for r in hicp] == sorted(r["vintage_day"] for r in hicp)
    assert {r["periods"] for r in hicp} == {None}
    h15 = read.date_corrections("us_h15_cmt_2y").to_pylist()
    assert [r["periods"] for r in h15] == ["2015-04-01", "2015-04-02"]
    assert read.date_corrections("us_payrolls").num_rows == 0


# --- the permanent check ------------------------------------------------------------------------


def test_early_values():
    d1, d2, d3 = date(2020, 1, 1), date(2020, 4, 1), date(2020, 7, 1)
    ecb = [
        obs("k", d1, 1.0, utc(2020, 4, 28)),  # a day early
        obs("k", d1, 1.1, utc(2020, 6, 1)),
        obs("k", d2, 2.0, utc(2020, 7, 31, 9)),  # on time
        obs("k", d3, 3.0, utc(2020, 10, 1)),  # no official release to compare with
        obs("k", d2, 2.0, utc(2020, 1, 1), tier="C"),  # latest-only history proves nothing
    ]
    official = [
        obs("r", d1, 1.0, utc(2020, 5, 30)),  # a later round never hides the first
        obs("r", d1, 1.0, utc(2020, 4, 29, 9)),
        obs("r", d2, 2.0, utc(2020, 7, 31, 9)),
    ]
    found = early_values(ecb, official, "s")
    assert [(s, p) for s, p, _ in found] == [("s", "2020Q1")]
    assert "2020-04-28" in found[0][2] and "2020-04-29 09:00" in found[0][2]
    assert not check_known_before_release(found).passed
    assert check_known_before_release([]).passed


def test_daily_reports_an_early_value(tmp_path):
    from macro_data.daily import run_daily
    from macro_data.pipeline import DEGRADING, Finding, StepResult

    assert {"known_before_release", "date_correction_unmatched"} <= DEGRADING
    step = StepResult("known before release", "degraded")
    step.findings = [Finding("known_before_release", "ea_gdp_real", "2020Q1: early")]
    report = run_daily(
        NOW,
        run_step=lambda s: [],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda sid: set(),
        early_dates=lambda: step,
        sources=[],
        reports_dir=tmp_path,
        ntfy_url="",
    )
    assert report.status == "degraded"
    doc = json.loads(next(tmp_path.glob("daily-*.json")).read_text())
    assert "known_before_release" in json.dumps(doc)
