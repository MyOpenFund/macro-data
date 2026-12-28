import json
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa
import pytest
from open_data_store.writer.batch import content_hash

from macro_data.adapters.base import RAW_OBS_SCHEMA
from macro_data.adapters.fred import FredAdapter
from macro_data.adapters.fredmd import FredMdAdapter
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import REVISED_FILE_DELAY, build_catalog_rows, build_observations
from macro_data.catalog import CatalogEntry, Segment, load_catalog
from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_SERIES
from macro_data.timing import load_rules

RULES = load_rules()
NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def entry(sid, code, key, freq="M", tier="A", release="bls.cpi", **kw):
    return CatalogEntry(
        series_id=sid,
        title=sid,
        area=sid[:2],
        concept="c",
        unit="u",
        frequency=freq,
        segments=(Segment(code, key, None, None),),
        pit_tier=tier,
        release_id=release,
        **kw,
    )


CAT = load_catalog(
    [],
    generated=[
        entry("us_cpi_core", "alfred", "CPILFESL"),
        entry("us_fredmd_rpi", "fredmd", "md:RPI", release=None),
        entry("us_fredqd_gdpc1", "fredmd", "qd:GDPC1", release=None),
        entry("ea_hicp", "eurostat", "HICP", tier="B", release="eurostat.euro_indicators"),
    ],
)


FETCHED = datetime(2026, 12, 18, 12, tzinfo=UTC)


def alfred_fetch(archive, obs, at=FETCHED, group="g1", page=0, pages=1):
    payload = json.dumps({"count": len(obs), "observations": obs}).encode()
    r = FetchResult(
        source_code="alfred",
        request_key="CPILFESL",
        kind="observations",
        payload=payload,
        content_type="application/json",
        fetched_at=at,
        status="ok",
        request={"fetch_group": group, "page": str(page), "pages": str(pages)},
    )
    return archive.put(r)


def o(day, value, start, end="9999-12-31"):
    return {"date": day, "value": value, "realtime_start": start, "realtime_end": end}


def build(archive, source="alfred", cat=CAT, **kw):
    adapters = {
        "alfred": FredAdapter(api_key="k", frequency={"CPILFESL": "M"}),
        "fredmd": FredMdAdapter(),
        "eurostat": FakeCapture(),
    }
    kw.setdefault("now", NOW)
    return build_observations(
        archive, cat, RULES, adapters, source_code=source, rule_version=1, **kw
    )


class FakeCapture:
    """A tier-B provider: a full snapshot per fetch, no vintage dates."""

    source_code = "eurostat"

    def parse(self, result):
        rows = []
        for period, value in json.loads(result.payload).items():
            y, m = (int(x) for x in period.split("-"))
            rows.append(
                {
                    "source_code": "eurostat",
                    "provider_key": "HICP",
                    "period_start": date(y, m, 1),
                    "period": period,
                    "frequency": "M",
                    "value": value,
                    "status": "ok",
                    "vintage_day": None,
                    "vintage_end": None,
                    "vintage_label": None,
                    "curve_id": None,
                    "tenor_months": None,
                }
            )
        return pa.Table.from_pylist(rows, schema=RAW_OBS_SCHEMA)


def capture(archive, snapshot, at):
    return archive.put(
        FetchResult(
            source_code="eurostat",
            request_key="HICP",
            kind="data",
            payload=json.dumps(snapshot).encode(),
            content_type="application/json",
            fetched_at=at,
            status="ok",
        )
    )


@pytest.fixture
def archive(tmp_path):
    return RawArchive(tmp_path / "a")


def rows_for(res, period):
    return sorted(
        (r for r in res.table.to_pylist() if r["period"] == period), key=lambda r: r["known_at"]
    )


@pytest.mark.slow
def test_unchanged_value_not_reemitted(archive):
    alfred_fetch(
        archive,
        [
            o("2008-09-01", "216.995", "2008-10-16", "2008-11-18"),
            o("2008-09-01", "216.995", "2008-11-19", "2009-02-19"),
            o("2008-09-01", "217.021", "2009-02-20"),
        ],
    )
    res = build(archive)
    got = rows_for(res, "2008-09")
    assert [r["value"] for r in got] == [216.995, 217.021]
    assert res.table.schema == MACRO_OBSERVATIONS.schema


def test_known_at_rule_and_columns(archive):
    alfred_fetch(archive, [o("2008-09-01", "216.995", "2008-10-16")])
    (r,) = build(archive).table.to_pylist()
    assert r["known_at"] == utc(2008, 10, 16, 12, 30)
    assert (r["known_at_kind"], r["known_at_basis"]) == ("published", "release_rule")
    assert r["series_id"] == "us_cpi_core" and r["pit_tier"] == "A" and r["rule_version"] == 1
    assert r["valid_date"] == date(2008, 9, 1) and r["source_code"] == "alfred"


def test_benchmark_revision_years_later(archive):
    alfred_fetch(
        archive,
        [
            o("2008-09-01", "216.995", "2008-10-16", "2013-02-20"),
            o("2008-09-01", "216.951", "2013-02-21"),
        ],
    )
    got = rows_for(build(archive), "2008-09")
    assert got[1]["known_at"].year == 2013 and got[1]["value"] == 216.951


def test_deleted_then_restored(archive):
    alfred_fetch(
        archive,
        [
            o("2008-09-01", "216.995", "2008-10-16", "2009-01-15"),
            o("2008-09-01", "217.100", "2009-03-01"),
        ],
    )
    got = rows_for(build(archive), "2008-09")
    assert [(r["value"], r["status"]) for r in got] == [
        (216.995, "ok"),
        (None, "withdrawn"),
        (217.1, "ok"),
    ]
    assert got[1]["valid_date"] == date(2008, 9, 1)
    # a deletion is dated at the end of its day, St. Louis time
    assert got[1]["known_at"] == utc(2009, 1, 17, 5, 59, 59)
    assert got[1]["known_at_basis"] == "date_end_of_day"


def test_alfred_calendar_mismatch_keeps_later(archive):
    alfred_fetch(archive, [o("2025-09-01", "330.1", "2025-11-14")])
    cal = {("bls.cpi", date(2025, 11, 12)): utc(2025, 11, 12, 13, 30)}
    res = build(archive, release_calendar=cal)
    (r,) = res.table.to_pylist()
    assert r["known_at"] == utc(2025, 11, 14, 13, 30)
    assert [f.code for f in res.findings] == ["vintage_date_mismatch"]


def test_calendar_time_used_when_dates_agree(archive):
    alfred_fetch(archive, [o("2025-09-01", "330.1", "2025-11-12")])
    cal = {("bls.cpi", date(2025, 11, 12)): utc(2025, 11, 12, 13, 31)}
    (r,) = build(archive, release_calendar=cal).table.to_pylist()
    assert r["known_at"] == utc(2025, 11, 12, 13, 31) and r["known_at_basis"] == "release_calendar"


def test_calendar_later_within_tolerance_wins(archive):
    # ALFRED Friday, calendar Monday: within 1 business day, the later (calendar) time is kept
    alfred_fetch(archive, [o("2025-09-01", "330.1", "2025-12-12")])
    cal = {("bls.cpi", date(2025, 12, 15)): utc(2025, 12, 15, 13, 30)}
    res = build(archive, release_calendar=cal)
    (r,) = res.table.to_pylist()
    assert r["known_at"] == utc(2025, 12, 15, 13, 30) and not res.findings


def test_tier_b_silent_revision_collected(archive):
    capture(archive, {"2026-09": 2.1}, utc(2026, 10, 2, 9, 30))  # first capture
    capture(archive, {"2026-09": 2.1, "2026-10": 2.3}, utc(2026, 11, 3, 10, 30))
    capture(archive, {"2026-09": 2.2, "2026-10": 2.3}, utc(2026, 11, 20, 15))  # no release
    cal = {("eurostat.euro_indicators", date(2026, 11, 3)): utc(2026, 11, 3, 10)}
    res = build(archive, source="eurostat", release_calendar=cal)
    oct_ = rows_for(res, "2026-10")
    assert oct_[0]["known_at"] == utc(2026, 11, 3, 10) and oct_[0]["pit_tier"] == "B"
    assert oct_[0]["known_at_basis"] == "release_calendar"
    sep = rows_for(res, "2026-09")
    assert sep[-1]["value"] == 2.2
    assert (sep[-1]["known_at_kind"], sep[-1]["known_at_basis"]) == ("collected", "fetch_time")
    assert sep[-1]["known_at"] == utc(2026, 11, 20, 15)
    assert "unscheduled_revision" in [f.code for f in res.findings]


def test_tier_c_prefix_uses_first_fetch(archive):
    first = utc(2026, 10, 2, 9, 30)
    capture(archive, {"2026-07": 1.9, "2026-08": 2.0, "2026-09": 2.1}, first)
    capture(archive, {"2026-07": 1.9, "2026-08": 2.0, "2026-09": 2.1}, utc(2026, 10, 3))
    res = build(archive, source="eurostat", tier_b_since={"HICP": date(2026, 9, 1)})
    rows = {r["period"]: r for r in res.table.to_pylist()}
    for p in ("2026-07", "2026-08"):
        assert rows[p]["pit_tier"] == "C" and rows[p]["known_at"] == first
        assert (rows[p]["known_at_kind"], rows[p]["known_at_basis"]) == (
            "collected",
            "backfill_fetch",
        )
    assert rows["2026-09"]["pit_tier"] == "B"
    assert len(res.table) == 3


def test_tier_b_dropped_period_withdrawn(archive):
    capture(archive, {"2026-08": 2.0, "2026-09": 2.1}, utc(2026, 10, 2))
    capture(archive, {"2026-09": 2.1}, utc(2026, 10, 5))
    got = rows_for(build(archive, source="eurostat"), "2026-08")
    assert [(r["value"], r["status"]) for r in got] == [(2.0, "ok"), (None, "withdrawn")]


def test_fredmd_vintage_month_end(archive):
    csv = b"sasdate,RPI\nTransform:,5\n1/1/1959,2583.560\n"
    archive.put(
        FetchResult("fredmd", "2026-08-md.csv", "vintage", csv, "text/csv", utc(2026, 12, 1), "ok")
    )
    (r,) = build(archive, source="fredmd").table.to_pylist()
    assert r["known_at"] == datetime(2026, 9, 1, 3, 59, 59, tzinfo=UTC)
    assert r["known_at_basis"] == "vintage_month_end" and r["vintage_label"] == "2026-08"


def test_fredmd_revised_file_dated_at_fetch(archive):
    base = b"sasdate,RPI\nTransform:,5\n1/1/1959,1.0\n"
    rev = b"sasdate,RPI\nTransform:,5\n1/1/1959,1.5\n"
    archive.put(
        FetchResult("fredmd", "2026-08-md.csv", "vintage", base, "t", utc(2026, 12, 1), "ok")
    )
    archive.put(
        FetchResult("fredmd", "2026-rev-08-md.csv", "vintage", rev, "t", utc(2026, 12, 2), "ok")
    )
    res = build(archive, source="fredmd")
    got = sorted(res.table.to_pylist(), key=lambda r: r["known_at"])
    assert [r["value"] for r in got] == [1.0, 1.5]
    assert got[1]["known_at"] == utc(2026, 12, 2) and got[1]["known_at_basis"] == "fetch_time"


def test_future_known_at_held_back(archive):
    csv = b"sasdate,RPI\nTransform:,5\n1/1/1959,1.0\n"
    archive.put(
        FetchResult("fredmd", "2026-12-md.csv", "vintage", csv, "t", utc(2026, 12, 5), "ok")
    )
    res = build(archive, source="fredmd")
    assert res.table.num_rows == 0
    assert [f.code for f in res.findings] == ["held_back_future"]


def test_incomplete_fetch_skipped(archive):
    alfred_fetch(archive, [o("2008-09-01", "1", "2008-10-16")], group="g1", page=0, pages=2)
    res = build(archive)
    assert res.table.num_rows == 0
    assert [f.code for f in res.findings] == ["incomplete_fetch"]


def test_fetch_id_is_first_seen(archive):
    obs = [o("2008-09-01", "216.995", "2008-10-16")]
    first = alfred_fetch(archive, obs, at=utc(2026, 12, 1), group="a")
    alfred_fetch(archive, obs, at=utc(2026, 12, 2), group="b")
    (r,) = build(archive).table.to_pylist()
    assert r["fetch_id"] == first


def test_unknown_series_reported(archive):
    payload = json.dumps({"count": 1, "observations": [o("2008-09-01", "1", "2008-10-16")]})
    archive.put(
        FetchResult("alfred", "ZZZ", "observations", payload.encode(), "j", utc(2026, 12, 1), "ok")
    )
    res = build(archive)
    assert res.table.num_rows == 0 and [f.code for f in res.findings] == ["unknown_series"]


def test_build_deterministic(archive):
    alfred_fetch(
        archive,
        [
            o("2008-09-01", "216.995", "2008-10-16", "2009-01-15"),
            o("2008-09-01", "2", "2009-03-01"),
        ],
    )
    capture(archive, {"2026-09": 2.1}, utc(2026, 10, 2))
    a, b = build(archive), build(archive)
    assert content_hash(a.table) == content_hash(b.table)
    assert build(archive, now=NOW + timedelta(days=1)).table.equals(a.table)


def test_build_catalog_rows():
    cat = load_catalog()
    t = build_catalog_rows(
        cat, valid_from=date(2026, 12, 20), known_at=utc(2026, 12, 19, 6), rule_version=1
    )
    assert t.schema == MACRO_SERIES.schema
    rows = {r["provider_key"]: r for r in t.to_pylist()}
    assert rows["CPILFESL"]["series_id"] == "us_cpi_core_sa_index"
    assert rows["CPILFESL"]["surprise_methods"] == "nowcast,naive"
    assert rows["CPILFESL"]["known_at_basis"] == "fetch_time"
    # alfred is not open at source level: restricted unless the series metadata says open
    assert rows["CPILFESL"]["redistribution"] == "restricted"
    t2 = build_catalog_rows(
        cat,
        valid_from=date(2026, 12, 20),
        known_at=utc(2026, 12, 19, 6),
        rule_version=1,
        redistribution={("alfred", "CPILFESL"): "open"},
    )
    assert {r["provider_key"]: r for r in t2.to_pylist()}["CPILFESL"]["redistribution"] == "open"


# Regression tests from the Task 9 review (look-ahead and rerun stability).


def test_tier_b_new_period_not_dated_before_previous_capture(archive):
    capture(archive, {"2026-09": 2.1}, utc(2026, 10, 2))
    capture(archive, {"2026-09": 2.1}, utc(2026, 11, 10))
    capture(archive, {"2026-09": 2.1, "2026-10": 2.3}, utc(2026, 11, 12))
    cal = {("eurostat.euro_indicators", date(2026, 11, 3)): utc(2026, 11, 3, 10)}
    (r,) = rows_for(build(archive, source="eurostat", release_calendar=cal), "2026-10")
    assert r["known_at"] == utc(2026, 11, 12) and r["known_at_basis"] == "fetch_time"


def test_tier_b_first_capture_never_calendar_dated(archive):
    capture(archive, {"2026-10": 2.3}, utc(2026, 11, 12))
    cal = {("eurostat.euro_indicators", date(2026, 11, 3)): utc(2026, 11, 3, 10)}
    (r,) = build(archive, source="eurostat", release_calendar=cal).table.to_pylist()
    assert r["known_at"] == utc(2026, 11, 12)


def _md(archive, name, value, at):
    csv = f"sasdate,RPI\nTransform:,5\n1/1/1959,{value}\n".encode()
    archive.put(FetchResult("fredmd", name, "vintage", csv, "t", at, "ok"))


def test_fredmd_revised_file_fetched_first_never_month_end(archive):
    _md(archive, "2026-rev-08-md.csv", 1.5, utc(2026, 12, 1, 0, 0, 0))
    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 12, 1, 0, 0, 1))
    got = sorted(build(archive, source="fredmd").table.to_pylist(), key=lambda r: r["known_at"])
    assert [(r["value"], r["known_at_basis"]) for r in got] == [
        (1.0, "vintage_month_end"),
        (1.5, "fetch_time"),
    ]


def test_fredmd_revised_file_fetched_inside_its_month_dated_after_the_regular_file(archive):
    # Rule 7 of 12-23: the regular file of December is dated at the end of December; a revised
    # file fetched on the 20th must not sort before it, or reads from 1 January would return the
    # uncorrected value.
    _md(archive, "2026-12-md.csv", 1.0, utc(2026, 12, 5))
    _md(archive, "2026-rev-12-md.csv", 1.5, utc(2026, 12, 20))
    res = build(archive, source="fredmd", now=utc(2027, 1, 15))
    got = sorted(res.table.to_pylist(), key=lambda r: r["known_at"])
    month_end = datetime(2027, 1, 1, 4, 59, 59, tzinfo=UTC)
    assert [(r["value"], r["known_at"], r["known_at_basis"]) for r in got] == [
        (1.0, month_end, "vintage_month_end"),
        (1.5, month_end + REVISED_FILE_DELAY, "vintage_month_end"),
    ]
    assert got[1]["known_at_kind"] == "published"
    assert [f.code for f in res.findings] == ["revised_vintage_file"]


def test_fredmd_revised_file_inside_its_month_waits_in_a_build_before_month_end(archive):
    # built on the 21st: the revised value is not known yet by our rule, so it is held back
    _md(archive, "2026-12-md.csv", 1.0, utc(2026, 12, 5))
    _md(archive, "2026-rev-12-md.csv", 1.5, utc(2026, 12, 20))
    res = build(archive, source="fredmd", now=utc(2026, 12, 21))
    assert res.table.num_rows == 0
    assert sorted(f.code for f in res.findings) == ["held_back_future", "revised_vintage_file"]


def test_fredmd_revised_file_inside_its_month_without_the_regular_file(archive):
    # adversarial: the regular file was never archived; the revised one still waits for the month
    _md(archive, "2026-rev-11-md.csv", 1.5, utc(2026, 11, 20))
    (r,) = build(archive, source="fredmd", now=utc(2027, 1, 15)).table.to_pylist()
    assert r["known_at"] == datetime(2026, 12, 1, 4, 59, 59, tzinfo=UTC) + REVISED_FILE_DELAY


def test_fredmd_second_copy_inside_its_month_dated_after_the_regular_file(archive):
    # a second file of the month (not named rev) follows the same rule
    _md(archive, "2026-11-md.csv", 1.0, utc(2026, 11, 3))
    _md(archive, "FRED-MD_2026m11.csv", 1.5, utc(2026, 11, 25))
    got = sorted(
        build(archive, source="fredmd", now=utc(2027, 1, 15)).table.to_pylist(),
        key=lambda r: r["known_at"],
    )
    month_end = datetime(2026, 12, 1, 4, 59, 59, tzinfo=UTC)
    assert [(r["value"], r["known_at"], r["known_at_basis"]) for r in got] == [
        (1.0, month_end, "vintage_month_end"),
        (1.5, month_end + REVISED_FILE_DELAY, "vintage_month_end"),
    ]


def test_fredmd_two_revised_files_inside_their_month_keep_order_and_basis(archive):
    # review minor: the second one used to fall to fetch_time through the strict-order rule
    _md(archive, "2026-11-md.csv", 1.0, utc(2026, 11, 3))
    _md(archive, "2026-rev-11-md.csv", 1.5, utc(2026, 11, 20))
    _md(archive, "FRED-MD_2026m11.csv", 1.7, utc(2026, 11, 25))
    got = sorted(
        build(archive, source="fredmd", now=utc(2027, 1, 15)).table.to_pylist(),
        key=lambda r: r["known_at"],
    )
    assert [(r["value"], r["known_at_basis"]) for r in got] == [
        (1.0, "vintage_month_end"),
        (1.5, "vintage_month_end"),
        (1.7, "vintage_month_end"),
    ]
    assert got[0]["known_at"] < got[1]["known_at"] < got[2]["known_at"]


def test_fredmd_late_revised_file_keeps_published_rows(archive):
    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 10, 1))
    _md(archive, "2026-09-md.csv", 2.0, utc(2026, 10, 2))
    before = build(archive, source="fredmd").table.to_pylist()
    _md(archive, "2026-rev-08-md.csv", 1.5, utc(2026, 11, 2))
    res = build(archive, source="fredmd")
    assert res.table.to_pylist() == before  # D3a: reported, not applied
    assert [(f.code, f.provider_key) for f in res.findings] == [
        ("revised_vintage_not_applied", "md:2026-08")
    ]


# us_fredmd_indpro on the official files of December 2026: the revised August file ends in July
# (102.9939), the November file in October (102.2421).
INDPRO = {"2026-07": 102.9939, "2026-08": 102.80, "2026-09": 102.50, "2026-10": 102.2421}
INDPRO_CAT = load_catalog([], generated=[entry("us_indpro", "fredmd", "md:INDPRO", release=None)])


def _indpro(archive, name, last, at, shift=0.0):
    rows = [f"{int(p[5:])}/1/{p[:4]},{v + shift}" for p, v in INDPRO.items() if p <= last]
    csv = "\n".join(["sasdate,INDPRO", "Transform:,5", *rows]) + "\n"
    archive.put(FetchResult("fredmd", name, "vintage", csv.encode(), "t", at, "ok"))


@pytest.mark.parametrize("revised_first", [False, True])
def test_fredmd_first_load_revised_august_never_outranks_november(archive, revised_first):
    # one first load, whatever the order of the fetches
    minute = {True: 0, False: 9}[revised_first]
    _indpro(archive, "2026-rev-08-md.csv", "2026-07", utc(2026, 12, 5, 10, minute))
    _indpro(archive, "2026-11-md.csv", "2026-10", utc(2026, 12, 5, 10, 1))
    _indpro(archive, "2026-10-md.csv", "2026-09", utc(2026, 12, 5, 10, 2), 0.01)
    _indpro(archive, "2026-09-md.csv", "2026-08", utc(2026, 12, 5, 10, 3), 0.02)
    _indpro(archive, "2026-08-md.csv", "2026-07", utc(2026, 12, 5, 10, 4), 0.03)
    res = build(archive, cat=INDPRO_CAT, source="fredmd")
    rows = res.table.to_pylist()
    assert not [r for r in rows if r["status"] == "withdrawn"]
    latest = {r["period"]: r["value"] for r in sorted(rows, key=lambda r: r["known_at"])}
    assert latest == INDPRO
    assert [f.code for f in res.findings] == ["revised_vintage_not_applied"]


def test_fredmd_second_copy_of_an_old_month_is_not_applied(archive):
    # a history zip repeats a month already loaded from its own file: same rule as a revised file
    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 12, 1, 0, 0, 0))
    _md(archive, "2026-09-md.csv", 2.0, utc(2026, 12, 1, 0, 0, 1))
    _md(archive, "FRED-MD_2026m08.csv", 1.5, utc(2026, 12, 1, 0, 0, 2))
    res = build(archive, source="fredmd")
    assert [r["value"] for r in res.table.to_pylist()] == [1.0, 2.0]
    assert [f.code for f in res.findings] == ["revised_vintage_not_applied"]


def test_fredmd_revised_file_waits_for_no_other_panel_nor_future_month(archive):
    # a newer FRED-QD file, or a file of a month not over yet, is no newer known vintage
    _md(archive, "2026-10-md.csv", 1.0, utc(2026, 11, 2))
    _md(archive, "2026-11-md.csv", 3.0, utc(2026, 11, 20))
    csv = b"sasdate,GDPC1\nfactors,1\ntransform,5\n6/1/2026,9.0\n"
    archive.put(
        FetchResult("fredmd", "2026-11-qd.csv", "vintage", csv, "t", utc(2026, 11, 3), "ok")
    )
    _md(archive, "2026-rev-10-md.csv", 1.5, utc(2026, 11, 21))
    res = build(archive, source="fredmd")
    got = [r for r in res.table.to_pylist() if r["provider_key"] == "md:RPI"]
    assert [(r["value"], r["known_at_basis"]) for r in got] == [
        (1.0, "vintage_month_end"),
        (1.5, "fetch_time"),
        (3.0, "vintage_month_end"),
    ]
    assert [f.code for f in res.findings] == ["revised_vintage_file"]


def test_fredmd_newer_month_archived_after_a_revised_file(archive):
    # known limit: what the revised file published is no longer built once September arrives late
    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 9, 2))
    _md(archive, "2026-rev-08-md.csv", 1.5, utc(2026, 10, 2))
    published = build(archive, source="fredmd").table.to_pylist()
    assert [r["value"] for r in published] == [1.0, 1.5]
    _md(archive, "2026-09-md.csv", 2.0, utc(2026, 10, 5))
    res = build(archive, source="fredmd")
    assert [r["value"] for r in res.table.to_pylist()] == [1.0, 2.0]
    assert [f.code for f in res.findings] == ["revised_vintage_not_applied"]


def test_fredmd_zip_of_both_panels_loses_only_the_repeated_month(archive):
    import io
    import zipfile

    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 10, 1))
    _md(archive, "2026-09-md.csv", 2.0, utc(2026, 10, 2))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("FRED-MD_2026m08.csv", "sasdate,RPI\nTransform:,5\n1/1/1959,1.5\n")
        z.writestr("FRED-QD_2026m08.csv", "sasdate,GDPC1\nfactors,1\ntransform,5\n6/1/2026,9.0\n")
    archive.put(
        FetchResult("fredmd", "history.zip", "vintage", buf.getvalue(), "t", utc(2026, 11, 2), "ok")
    )
    res = build(archive, source="fredmd")
    got = {(r["provider_key"], r["value"], r["known_at_basis"]) for r in res.table.to_pylist()}
    assert got == {
        ("md:RPI", 1.0, "vintage_month_end"),
        ("md:RPI", 2.0, "vintage_month_end"),
        ("qd:GDPC1", 9.0, "vintage_month_end"),
    }
    assert [f.provider_key for f in res.findings] == ["md:2026-08"]


def test_fredmd_not_applied_finding_keeps_its_text(archive):
    # the daily verdict compares the full text: a later month must not raise it again
    _md(archive, "2026-08-md.csv", 1.0, utc(2026, 12, 1))
    _md(archive, "2026-09-md.csv", 2.0, utc(2026, 12, 1, 1))
    _md(archive, "2026-rev-08-md.csv", 1.5, utc(2026, 12, 1, 2))
    before = build(archive, source="fredmd").findings
    _md(archive, "2026-10-md.csv", 3.0, utc(2026, 12, 2))
    assert build(archive, source="fredmd").findings == before


def test_fredmd_revised_file_older_than_a_newer_revised_one(archive):
    # the newest month is itself only known through a revised file
    _md(archive, "2026-rev-09-md.csv", 2.0, utc(2026, 10, 5))
    _md(archive, "2026-rev-08-md.csv", 1.5, utc(2026, 10, 6))
    res = build(archive, source="fredmd")
    assert [r["value"] for r in res.table.to_pylist()] == [2.0]
    assert sorted(f.code for f in res.findings) == [
        "revised_vintage_file",
        "revised_vintage_not_applied",
    ]


def test_fredmd_and_fredqd_vintages_of_one_month_are_separate(archive):
    # the page lists the monthly files first, then the quarterly ones, newest first: the fetch
    # order of a first load
    def _qd(name, cells, at):
        csv = "sasdate,GDPC1\nfactors,1\ntransform,5\n" + cells
        archive.put(FetchResult("fredmd", name, "vintage", csv.encode(), "t", at, "ok"))

    _md(archive, "2026-11-md.csv", 1.1, utc(2026, 12, 21, 20, 0, 1))
    _md(archive, "2026-10-md.csv", 1.0, utc(2026, 12, 21, 20, 0, 2))
    _qd("2026-11-qd.csv", "6/1/2026,24408.011\n9/1/2026,24665.201\n", utc(2026, 12, 21, 20, 0, 3))
    _qd("2026-10-qd.csv", "6/1/2026,24270.599\n", utc(2026, 12, 21, 20, 0, 4))
    res = build(archive, source="fredmd")
    assert res.findings == []  # no file of the other panel is taken for a revised one
    got = [r for r in res.table.to_pylist() if r["provider_key"] == "qd:GDPC1"]
    assert {r["known_at_basis"] for r in got} == {"vintage_month_end"}
    assert [(r["period"], r["vintage_label"], r["value"], r["status"]) for r in got] == [
        ("2026Q2", "2026-10", 24270.599, "ok"),
        ("2026Q2", "2026-11", 24408.011, "ok"),
        ("2026Q3", "2026-11", 24665.201, "ok"),
    ]


def test_fredqd_second_file_of_a_month_is_dated_at_its_fetch(archive):
    # within one panel the rule stays: the first file of a month has the month end, the next not
    csv = "sasdate,GDPC1\nfactors,1\ntransform,5\n6/1/2026,{}\n"
    for name, value, at in (
        ("2026-08-qd.csv", 1.0, utc(2026, 12, 1, 0, 0, 0)),
        ("FRED-QD_2026m08.csv", 1.5, utc(2026, 12, 1, 0, 0, 1)),
    ):
        payload = csv.format(value).encode()
        archive.put(FetchResult("fredmd", name, "vintage", payload, "t", at, "ok"))
    res = build(archive, source="fredmd")
    assert [(r["value"], r["known_at_basis"]) for r in res.table.to_pylist()] == [
        (1.0, "vintage_month_end"),
        (1.5, "fetch_time"),
    ]
    assert [(f.code, f.provider_key) for f in res.findings] == [("revised_vintage_file", "2026-08")]


def test_alfred_rewritten_history_ignored_and_reported(archive):
    alfred_fetch(
        archive,
        [o("2008-09-01", "1", "2008-10-10", "2008-11-19"), o("2008-09-01", "2", "2008-11-20")],
        at=utc(2026, 12, 1),
        group="a",
    )
    before = build(archive).table.to_pylist()
    alfred_fetch(
        archive,
        [o("2008-09-01", "1", "2008-10-10", "2008-10-31"), o("2008-09-01", "2", "2008-11-01")],
        at=utc(2026, 12, 2),
        group="b",
    )
    res = build(archive)
    assert res.table.to_pylist() == before
    assert "provider_history_changed" in [f.code for f in res.findings]


def test_calendar_collision_falls_back_to_own_day_not_fetch_time(archive):
    alfred_fetch(
        archive,
        [
            o("2025-09-01", "1", "2025-11-10", "2025-11-10"),
            o("2025-09-01", "2", "2025-11-11", "2025-12-09"),
            o("2025-09-01", "3", "2025-12-10"),
        ],
    )
    cal = {("bls.cpi", date(2025, 11, 13)): utc(2025, 11, 13, 13, 30)}
    got = rows_for(build(archive, release_calendar=cal), "2025-09")
    assert [r["known_at"].date() for r in got] == [
        date(2025, 11, 13),
        date(2025, 11, 14),  # end of 11-11 snapped day would collide: own day's end (Chicago)
        date(2025, 12, 10),
    ]
    assert all(r["known_at_kind"] == "published" for r in got)


def test_midnight_calendar_entry_does_not_abort(archive):
    alfred_fetch(archive, [o("2025-09-01", "1", "2025-11-12")])
    cal = {("bls.cpi", date(2025, 11, 12)): utc(2025, 11, 12, 5)}  # 00:00 New York
    res = build(archive, release_calendar=cal)
    assert res.table.num_rows == 1
    assert "calendar_time_refused" in [f.code for f in res.findings]


def test_alfred_first_vintage_backfill_flagged(archive):
    alfred_fetch(
        archive,
        [
            o("2000-01-01", "170.0", "2008-10-16", "2009-01-01"),
            o("2008-09-01", "216.995", "2008-10-16"),
            o("2000-01-01", "170.1", "2009-01-02"),
        ],
    )
    rows = {
        (r["period"], r["value"]): r["initial_backfill"] for r in build(archive).table.to_pylist()
    }
    assert rows == {
        ("2000-01", 170.0): True,
        ("2008-09", 216.995): False,
        ("2000-01", 170.1): False,
    }


def test_capture_window_other_series_release_collected(archive):
    capture(archive, {"2026-09": 2.1}, utc(2026, 10, 2))
    capture(archive, {"2026-09": 2.2}, utc(2026, 11, 5))
    cal = {("eurostat.gdp_flash", date(2026, 10, 30)): utc(2026, 10, 30, 10)}
    got = rows_for(build(archive, source="eurostat", release_calendar=cal), "2026-09")
    assert got[-1]["known_at"] == utc(2026, 11, 5) and got[-1]["known_at_kind"] == "collected"


def test_fast_release_previous_month_flagged_in_first_vintage(archive):
    # payrolls-like: first vintage on 2008-10-03 carries August (revised) and September
    alfred_fetch(
        archive,
        [o("2008-08-01", "137.4", "2008-10-03"), o("2008-09-01", "137.3", "2008-10-03")],
    )
    flags = {r["period"]: r["initial_backfill"] for r in build(archive).table.to_pylist()}
    assert flags == {"2008-08": True, "2008-09": False}


def _flags(res):
    """period → initial_backfill of its first row."""
    out = {}
    for r in sorted(res.table.to_pylist(), key=lambda r: r["known_at"]):
        out.setdefault((r["provider_key"], r["period"]), r["initial_backfill"])
    return {p: f for (_k, p), f in out.items()}


def test_history_added_later_by_alfred_is_backfill(archive):
    # US payrolls: 1939-1950 entered ALFRED with the vintage of 1961-11-04, beside October's print
    old = [f"{y}-{m:02d}-01" for y in range(1939, 1951) for m in range(1, 13)]
    alfred_fetch(
        archive,
        [
            # sorted by observation date, as ALFRED answers: the old history comes first
            *[o(d, "30.0", "1961-11-04", "1962-02-01") for d in old],
            *[o(d, "30.5", "1962-02-02") for d in old],
            o("1961-08-01", "54.0", "1961-10-07"),
            o("1961-09-01", "54.1", "1961-10-07"),
            o("1961-10-01", "54.2", "1961-11-04"),
        ],
    )
    res = build(archive)
    flags = _flags(res)
    assert len(old) == 144 and all(flags[d[:7]] for d in old)
    assert flags["1961-08"] and not flags["1961-09"] and not flags["1961-10"]
    # only the row that brought the history is flagged, not its later revision
    assert sum(r["initial_backfill"] for r in res.table.to_pylist()) == 145


def test_several_new_periods_in_one_vintage_are_first_prints(archive):
    # the October 2025 payrolls came out with November's, after the shutdown: both are new
    alfred_fetch(
        archive,
        [
            o("2025-08-01", "159.5", "2025-11-20"),
            o("2025-09-01", "159.6", "2025-11-20"),
            o("2025-10-01", "159.5", "2025-12-16"),
            o("2025-11-01", "159.6", "2025-12-16"),
        ],
    )
    assert _flags(build(archive)) == {
        "2025-08": True,
        "2025-09": False,
        "2025-10": False,
        "2025-11": False,
    }


def test_hole_filled_after_a_later_period_is_backfill(archive):
    # October arrives once November is known. In ALFRED it can be a true first print: the loss is
    # accepted (a first release can be missing, never invented)
    alfred_fetch(
        archive,
        [
            o("2025-08-01", "1", "2025-10-24"),
            o("2025-09-01", "2", "2025-10-24"),
            o("2025-11-01", "4", "2025-12-18"),
            o("2025-10-01", "3", "2026-01-13"),
            o("2025-12-01", "5", "2026-01-13"),
        ],
    )
    flags = _flags(build(archive))
    assert flags["2025-10"] and not flags["2025-11"] and not flags["2025-12"]


def test_hole_filled_after_a_vintage_of_old_history_only(archive):
    # the vintage that brings only 1950 does not lower the latest period known
    alfred_fetch(
        archive,
        [
            o("1950-01-01", "0.5", "2025-11-20"),
            o("2025-07-01", "1", "2025-10-24"),
            o("2025-08-01", "3", "2025-12-18"),
            o("2025-09-01", "4", "2025-10-24"),
        ],
    )
    flags = _flags(build(archive))
    assert flags == {"1950-01": True, "2025-07": True, "2025-08": True, "2025-09": False}


def test_missing_cell_then_value(archive):
    # "." cells: the first vintage's latest period stays the only possible first print there, and
    # a period listed without a value is first printed when its value comes
    alfred_fetch(
        archive,
        [
            o("2008-08-01", "1", "2008-10-16"),
            o("2008-09-01", "2", "2008-10-16"),
            o("2008-10-01", ".", "2008-10-16", "2008-11-18"),
            o("2008-10-01", "3", "2008-11-19"),
            o("2008-11-01", "4", "2008-11-19"),
        ],
    )
    got = {
        r["period"]: r["initial_backfill"]
        for r in build(archive).table.to_pylist()
        if r["status"] == "ok"
    }
    assert got == {"2008-08": True, "2008-09": True, "2008-10": False, "2008-11": False}


def test_two_missing_cells_then_values(archive):
    # neither period had a value in the first vintage: both are first printed later
    alfred_fetch(
        archive,
        [
            o("2008-08-01", "1", "2008-10-16"),
            o("2008-09-01", ".", "2008-10-16", "2008-11-18"),
            o("2008-10-01", ".", "2008-10-16", "2008-11-18"),
            o("2008-09-01", "2", "2008-11-19"),
            o("2008-10-01", "3", "2008-11-19"),
        ],
    )
    got = {
        r["period"]: r["initial_backfill"]
        for r in build(archive).table.to_pylist()
        if r["status"] == "ok"
    }
    assert got == {"2008-08": True, "2008-09": False, "2008-10": False}


def test_forecasts_are_never_backfill():
    from macro_data.build import _initial_backfill, _Version

    def v(period, start):
        return _Version(period, start, "M", 1.0, "ok", (date(2020, 1, 1),), "f", utc(2026, 1, 1))

    versions = {
        ("K", "2019-12"): [v("2019-12", date(2019, 12, 1))],
        ("K", "2020-01"): [v("2020-01", date(2020, 1, 1))],
    }
    for source in ("philly_spf", "cleveland_nowcast", "atlanta_gdpnow", "eurostat"):
        assert _initial_backfill(versions, source) == set()
    assert {p for _k, p, _o in _initial_backfill(versions, "alfred")} == {"2019-12"}


def test_period_deleted_then_published_again_is_not_new_history(archive):
    alfred_fetch(
        archive,
        [
            o("2008-08-01", "1", "2008-09-16"),
            o("2008-09-01", "2", "2008-10-16", "2008-11-10"),
            o("2008-10-01", "3", "2008-11-19"),
            o("2008-09-01", "2.1", "2008-12-16"),
        ],
    )
    rows = rows_for(build(archive), "2008-09")
    assert [r["status"] for r in rows] == ["ok", "withdrawn", "ok"]
    assert not any(r["initial_backfill"] for r in rows)


def _panel(archive, name, columns, at):
    """A FRED-MD file from {mnemonic: {period: value}}."""
    periods = sorted({p for c in columns.values() for p in c})
    lines = ["sasdate," + ",".join(columns), "Transform:" + ",5" * len(columns)]
    for p in periods:
        cells = ",".join(str(c.get(p, "")) for c in columns.values())
        lines.append(f"{int(p[5:])}/1/{p[:4]},{cells}")
    csv = "\n".join(lines) + "\n"
    archive.put(FetchResult("fredmd", name, "vintage", csv.encode(), "t", at, "ok"))


FREDMD_CAT = load_catalog(
    [],
    generated=[
        entry("us_fredmd_indpro", "fredmd", "md:INDPRO", release=None),
        entry("us_fredmd_unrate", "fredmd", "md:UNRATE", release=None),
    ],
)


def test_whole_first_fredmd_file_is_backfill(archive):
    # newest file fetched first, as in a first load: the first *vintage* counts, not the fetch
    ip = {"1959-01": 21.9616, "1959-02": 22.3917, "2026-08": 102.80}
    _panel(
        archive,
        "2026-10-md.csv",
        {
            "INDPRO": {**ip, "1959-02": 22.4, "2026-09": 102.5},
            "UNRATE": {"1959-01": 6.0, "2026-09": 4.4},  # a column the first file did not have
        },
        utc(2026, 12, 5, 10, 0),
    )
    _panel(archive, "2026-09-md.csv", {"INDPRO": ip}, utc(2026, 12, 5, 10, 1))
    rows = build(archive, source="fredmd", cat=FREDMD_CAT).table.to_pylist()
    got = {
        (r["provider_key"], r["period"], r["vintage_label"]): r["initial_backfill"] for r in rows
    }
    assert got == {
        ("md:INDPRO", "1959-01", "2026-09"): True,
        ("md:INDPRO", "1959-02", "2026-09"): True,
        ("md:INDPRO", "2026-08", "2026-09"): True,  # its latest month too: a revised value or not
        ("md:INDPRO", "1959-02", "2026-10"): False,  # a revision
        ("md:INDPRO", "2026-09", "2026-10"): False,  # the first print
        ("md:UNRATE", "1959-01", "2026-10"): True,
        ("md:UNRATE", "2026-09", "2026-10"): True,
    }


def test_history_added_by_a_later_fredmd_file_is_backfill(archive):
    _panel(archive, "2026-08-md.csv", {"INDPRO": {"1960-01": 1, "2026-07": 2}}, utc(2026, 12, 1))
    later = {"1959-12": 0.9, "1960-01": 1, "2026-07": 2, "2026-08": 3}
    _panel(archive, "2026-09-md.csv", {"INDPRO": later}, utc(2026, 12, 2))
    flags = _flags(build(archive, source="fredmd", cat=FREDMD_CAT))
    assert flags == {"1960-01": True, "2026-07": True, "1959-12": True, "2026-08": False}


def test_captures_are_tier_c_never_flagged(archive):
    capture(archive, {"2026-08": 2.0, "2026-09": 2.1}, utc(2026, 10, 2))
    capture(archive, {"2026-07": 1.9, "2026-08": 2.0, "2026-09": 2.1}, utc(2026, 11, 2))
    assert not any(_flags(build(archive, source="eurostat")).values())


def test_independent_documents_keep_a_late_earlier_release():
    from macro_data.build import _union_first_seen, _Version

    def v(day, value, fid):
        return _Version(
            "2026Q1",
            date(2026, 1, 1),
            "Q",
            value,
            "ok",
            (day,),
            fid,
            utc(2026, 5, 1),
            vintage_day=day,
        )

    t45 = {("gdp_flash:qoq", "2026Q1"): [v(date(2026, 5, 15), 0.3, "b")]}
    t30 = {("gdp_flash:qoq", "2026Q1"): [v(date(2026, 4, 30), 0.2, "c")]}
    findings = []
    kept = _union_first_seen([t45, t30], findings, append_only=False)
    assert [x.value for x in kept[("gdp_flash:qoq", "2026Q1")]] == [0.2, 0.3] and not findings
    dropped = _union_first_seen([t45, t30], [], append_only=True)
    assert [x.value for x in dropped[("gdp_flash:qoq", "2026Q1")]] == [0.3]


# --- ALFRED real-time windows (TASK-140) ---------------------------------------------------


def windowed(archive, windows, at=FETCHED, group="w1"):
    """Archive one fetch served as real-time windows: ``windows`` = [(start, obs), ...]."""
    for w, (start, obs) in enumerate(windows):
        payload = json.dumps({"count": len(obs), "observations": obs}).encode()
        archive.put(
            FetchResult(
                source_code="alfred",
                request_key="CPILFESL",
                kind="observations",
                payload=payload,
                content_type="application/json",
                fetched_at=at,
                status="ok",
                request={
                    "fetch_group": group,
                    "page": "0",
                    "pages": "1",
                    "window": str(w),
                    "windows": str(len(windows)),
                    "window_start": start,
                },
            )
        )


def rows_of(res):
    return sorted(
        (r["valid_date"], r["known_at"], r["value"], r["status"], r["pit_tier"])
        for r in res.table.to_pylist()
    )


def test_stitch_merges_same_value_across_boundary(tmp_path):
    a = RawArchive(tmp_path / "a")
    windowed(
        a,
        [
            ("1776-07-04", [o("2008-09-01", "1.5", "2008-10-16", "2010-12-31")]),
            ("2011-01-01", [o("2008-09-01", "1.5", "2011-01-01")]),
        ],
    )
    rows = [r for r in build(a).table.to_pylist() if r["valid_date"] == date(2008, 9, 1)]
    assert [(r["value"], r["status"]) for r in rows] == [(1.5, "ok")]


def test_stitch_keeps_revision_at_boundary(tmp_path):
    a = RawArchive(tmp_path / "a")
    windowed(
        a,
        [
            ("1776-07-04", [o("2008-09-01", "1.5", "2008-10-16", "2010-12-31")]),
            ("2011-01-01", [o("2008-09-01", "1.6", "2011-01-01")]),
        ],
    )
    rows = sorted(
        (r for r in build(a).table.to_pylist() if r["valid_date"] == date(2008, 9, 1)),
        key=lambda r: r["known_at"],
    )
    assert [r["value"] for r in rows] == [1.5, 1.6]
    assert rows[1]["known_at"].date() == date(2011, 1, 1)


def test_stitch_keeps_deletion_at_boundary(tmp_path):
    a = RawArchive(tmp_path / "a")
    windowed(
        a,
        [
            ("1776-07-04", [o("2008-09-01", "1.5", "2008-10-16", "2010-12-31")]),
            ("2011-01-01", [o("2008-10-01", "2.0", "2011-01-01")]),
        ],
    )
    rows = [r for r in build(a).table.to_pylist() if r["valid_date"] == date(2008, 9, 1)]
    assert [r["status"] for r in sorted(rows, key=lambda r: r["known_at"])] == ["ok", "withdrawn"]


HISTORY = [
    o("2008-09-01", "1.5", "2008-10-16", "2009-02-19"),
    o("2008-09-01", "1.6", "2009-02-20", "2013-02-20"),
    o("2008-09-01", "1.7", "2013-02-21"),
    o("2008-10-01", "2.0", "2008-11-14", "2014-06-30"),
    o("2008-10-01", ".", "2014-07-01", "2015-01-01"),
    o("2008-10-01", "2.1", "2015-01-02"),
]


def cut(history, starts):
    """Serve ``history`` as windows starting at ``starts`` (as FRED does: rows clipped)."""
    bounds = ["1776-07-04", *starts]
    ends = [(date.fromisoformat(s) - timedelta(days=1)).isoformat() for s in starts]
    ends.append("9999-12-31")
    out = []
    for lo, hi in zip(bounds, ends, strict=True):
        obs = []
        for r in history:
            if r["realtime_start"] <= hi and r["realtime_end"] >= lo:
                obs.append(
                    dict(
                        r,
                        realtime_start=max(r["realtime_start"], lo),
                        realtime_end=min(r["realtime_end"], hi),
                    )
                )
        out.append((lo, obs))
    return out


def test_windowed_equals_single_request(tmp_path):
    single = RawArchive(tmp_path / "s")
    alfred_fetch(single, HISTORY)
    win = RawArchive(tmp_path / "w")
    windowed(win, cut(HISTORY, ["2010-01-01", "2014-07-01"]))
    assert rows_of(build(win)) == rows_of(build(single))


def test_mixed_old_and_windowed_fetches(tmp_path):
    later = FETCHED + timedelta(days=1)
    mixed = RawArchive(tmp_path / "m")
    alfred_fetch(mixed, HISTORY)
    windowed(mixed, cut(HISTORY, ["2010-01-01"]), at=later, group="w2")
    twice = RawArchive(tmp_path / "t")
    alfred_fetch(twice, HISTORY)
    alfred_fetch(twice, HISTORY, at=later, group="g2")
    assert rows_of(build(mixed)) == rows_of(build(twice))


def test_two_fetches_cut_at_different_boundaries_no_findings(tmp_path):
    later = FETCHED + timedelta(days=1)
    moved = RawArchive(tmp_path / "m")
    windowed(moved, cut(HISTORY, ["2010-01-01"]), group="w1")
    windowed(moved, cut(HISTORY, ["2012-01-01"]), at=later, group="w2")
    twice = RawArchive(tmp_path / "t")
    alfred_fetch(twice, HISTORY)
    alfred_fetch(twice, HISTORY, at=later, group="g2")
    got, want = build(moved), build(twice)
    assert [f.code for f in got.findings] == [f.code for f in want.findings] == []
    assert rows_of(got) == rows_of(want)


def test_windowed_equals_single_request_full_rows(tmp_path):
    single = RawArchive(tmp_path / "s")
    alfred_fetch(single, HISTORY)
    win = RawArchive(tmp_path / "w")
    windowed(win, cut(HISTORY, ["2009-01-01", "2010-01-01", "2014-07-01"]))
    a, b = build(win), build(single)
    cols = ("valid_date", "known_at", "value", "status", "pit_tier", "initial_backfill")
    assert [tuple(r[c] for c in cols) for r in a.table.to_pylist()] == [
        tuple(r[c] for c in cols) for r in b.table.to_pylist()
    ]
    assert a.findings == b.findings == []
