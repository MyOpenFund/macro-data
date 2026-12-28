import warnings
from datetime import UTC, date, datetime

import pyarrow as pa
import pytest
from open_data_store.config import StoreConfig
from open_data_store.contracts.standard.sources import SOURCES
from open_data_store.publisher import approve_contract, publish_pending
from open_data_store.reader import Store

from macro_data import read
from macro_data.build import build_catalog_rows
from macro_data.catalog import CatalogEntry, Segment, load_catalog
from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_SERIES, contracts
from macro_data.pipeline import publish


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def entry(segments, sid="us_gdp_real", freq="Q"):
    return CatalogEntry(
        series_id=sid,
        title="GDP",
        area="us",
        concept="gdp",
        unit="u",
        frequency=freq,
        segments=tuple(segments),
        pit_tier="A",
        release_id="bea.gdp",
    )


ONE = load_catalog([], generated=[entry([Segment("alfred", "GDPC1", None, None)])])
TWO = load_catalog(
    [],
    generated=[
        entry(
            [
                Segment("philly_rtdsm", "ROUTPUT", None, date(1996, 12, 31)),
                Segment("alfred", "GDPC1", date(1997, 1, 1), None),
            ]
        )
    ],
)


def obs(key, period_start, value, known, *, source="alfred", tier="A", status="ok", rule=1):
    q = (period_start.month - 1) // 3 + 1
    return {
        "valid_date": period_start,
        "known_at": known,
        "known_at_kind": "published" if tier != "C" else "collected",
        "known_at_basis": "release_rule" if tier != "C" else "backfill_fetch",
        "rule_version": rule,
        "source_code": source,
        "source_doc_id": None,
        "provider_key": key,
        "series_id": "us_gdp_real",
        "period": f"{period_start.year}Q{q}",
        "frequency": "Q",
        "value": value,
        "status": status,
        "pit_tier": tier,
        "vintage_label": None,
        "curve_id": None,
        "tenor_months": None,
        "fetch_id": "f",
        "observed_at": None,
        "initial_backfill": False,
        "known_at_provider": None,
        "date_correction_id": None,
    }


def make_store(tmp_path, name, rows, cat=ONE, rule_version=1):
    cfg = StoreConfig(data_root=tmp_path / name, catalog=str(tmp_path / f"{name}.ducklake"))
    for c in [*contracts(), SOURCES]:
        approve_contract(cfg, c, "test")
    series = build_catalog_rows(
        cat, valid_from=date(2026, 1, 1), known_at=utc(2026, 12, 1), rule_version=rule_version
    )
    tables = {MACRO_SERIES: series}
    if rows:
        tables[MACRO_OBSERVATIONS] = pa.Table.from_pylist(rows, schema=MACRO_OBSERVATIONS.schema)
    res = publish(tables, landing=cfg.landing, run_id=name, write=True)
    assert res.status == "ok", res.to_dict()
    rep = publish_pending(cfg, run_id=name)
    assert rep.exit_code == 0, rep.to_json()
    return Store.open(cfg)


Q3 = date(2008, 7, 1)
Q4 = date(2008, 10, 1)
ROWS = [
    obs("GDPC1", Q3, 100.0, utc(2008, 10, 30, 12, 30)),
    obs("GDPC1", Q3, 101.0, utc(2008, 11, 25, 13, 30)),
    obs("GDPC1", Q4, 99.0, utc(2009, 1, 30, 13, 30)),
    obs("GDPC1", Q3, 102.0, utc(2013, 7, 31, 12, 30)),
]


def values(t):
    return [(r["period"], r["value"]) for r in t.to_pylist()]


def test_asof_hides_later_vintage(tmp_path):
    with make_store(tmp_path, "s", ROWS) as store:
        assert values(read.series_asof(store, "us_gdp_real", utc(2008, 11, 1))) == [
            ("2008Q3", 100.0)
        ]
        assert values(read.series_asof(store, "us_gdp_real", utc(2009, 6, 1))) == [
            ("2008Q3", 101.0),
            ("2008Q4", 99.0),
        ]
        assert values(read.first_release(store, "us_gdp_real")) == [
            ("2008Q3", 100.0),
            ("2008Q4", 99.0),
        ]
        with pytest.raises(ValueError):
            read.series_asof(store, "us_gdp_real", datetime(2009, 1, 1))
        with pytest.raises(KeyError):
            read.series_asof(store, "us_nothing", utc(2009, 1, 1))


@pytest.mark.slow
def test_truncation_invariance(tmp_path):
    t = utc(2009, 6, 1)
    truncated = [r for r in ROWS if r["known_at"] <= t]
    injected = ROWS + [
        obs("GDPC1", Q3, 999.0, utc(2010, 1, 1)),
        obs("GDPC1", date(2009, 1, 1), 5.0, utc(2009, 6, 2)),
    ]
    results = []
    for name, rows in (("full", ROWS), ("trunc", truncated), ("inj", injected)):
        with make_store(tmp_path, name, rows) as store:
            results.append(
                (
                    read.series_asof(store, "us_gdp_real", t).to_pylist(),
                    read.first_release(store, "us_gdp_real", as_of=t).to_pylist(),
                    read.vintage_matrix(
                        store, "us_gdp_real", date(2008, 1, 1), date(2009, 12, 31), as_of=t
                    ).to_pylist(),
                )
            )
    assert results[0] == results[1] == results[2]


def test_latest_rule_version_only(tmp_path):
    rows = [obs("GDPC1", Q3, 100.0, utc(2008, 10, 30, 12, 30), rule=1)]
    rows += [obs("GDPC1", Q3, 100.0, utc(2008, 10, 30, 23, 59), rule=2)]
    with make_store(tmp_path, "s", rows, rule_version=2) as store:
        (r,) = read.series_asof(store, "us_gdp_real", utc(2008, 12, 1)).to_pylist()
        assert r["known_at"] == utc(2008, 10, 30, 23, 59)


def test_withdrawn_period_absent(tmp_path):
    rows = ROWS[:1] + [obs("GDPC1", Q3, None, utc(2008, 12, 1), status="withdrawn")]
    with make_store(tmp_path, "s", rows) as store:
        assert values(read.series_asof(store, "us_gdp_real", utc(2008, 12, 2))) == []
        assert values(read.series_asof(store, "us_gdp_real", utc(2008, 11, 2))) == [
            ("2008Q3", 100.0)
        ]


def test_tier_c_refused_by_default_and_labelled_with_flag(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", Q4, 99.0, utc(2026, 11, 3)),
    ]
    with make_store(tmp_path, "s", rows) as store:
        as_of = utc(2026, 11, 10)
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            assert values(read.series_asof(store, "us_gdp_real", as_of)) == [("2008Q4", 99.0)]
        early = utc(2020, 1, 1)
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            assert values(read.series_asof(store, "us_gdp_real", early)) == []
        with pytest.warns(read.TierCWarning):
            t = read.series_asof(store, "us_gdp_real", early, allow_tier_c=True).to_pylist()
        assert [(r["period"], r["pit_tier"]) for r in t] == [("2008Q3", "C")]


@pytest.mark.slow
def test_segment_for_old_vintage_and_overlap_unit_mismatch_reported(tmp_path):
    rows = [
        obs("ROUTPUT", Q3, 100.0, utc(1995, 1, 1), source="philly_rtdsm"),
        obs("GDPC1", Q3, 100.1, utc(1995, 1, 2)),
    ]
    with make_store(tmp_path, "s", rows, cat=TWO) as store:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            t = read.series_asof(store, "us_gdp_real", utc(1996, 1, 1)).to_pylist()
        assert [(r["source_code"], r["value"]) for r in t] == [("philly_rtdsm", 100.0)]
    rows[1] = obs("GDPC1", Q3, 100100.0, utc(1995, 1, 2))  # thousands vs units
    with make_store(tmp_path, "s2", rows, cat=TWO) as store:
        with pytest.warns(read.SegmentDivergence):
            t = read.series_asof(store, "us_gdp_real", utc(1996, 1, 1)).to_pylist()
        assert [r["value"] for r in t] == [100.0]  # never merged


def test_vintage_matrix(tmp_path):
    with make_store(tmp_path, "s", ROWS) as store:
        m = read.vintage_matrix(store, "us_gdp_real", date(2008, 1, 1), date(2009, 12, 31))
    assert m.column_names == ["period", "2008-10-30", "2008-11-25", "2009-01-30"]
    assert m.to_pylist() == [
        {"period": "2008Q3", "2008-10-30": 100.0, "2008-11-25": 101.0, "2009-01-30": 101.0},
        {"period": "2008Q4", "2008-10-30": None, "2008-11-25": None, "2009-01-30": 99.0},
    ]


def test_catalog_and_releases(tmp_path):
    with make_store(tmp_path, "s", ROWS) as store:
        c = read.catalog(store, series_id="us_gdp_real").to_pylist()
        assert [r["provider_key"] for r in c] == ["GDPC1"]
        assert read.releases(store, date(2008, 1, 1), date(2009, 1, 1)).num_rows == 0
        assert read.surprises(store, method="naive", as_of=utc(2009, 1, 1)).num_rows == 0


def _store_with_syncs(tmp_path, name, rows, syncs):
    """syncs: [(valid_from, known_at, rule_version)] catalogue syncs, one batch each."""
    cfg = StoreConfig(data_root=tmp_path / name, catalog=str(tmp_path / f"{name}.ducklake"))
    for c in [*contracts(), SOURCES]:
        approve_contract(cfg, c, "test")
    for i, (valid, known, rule) in enumerate(syncs):
        t = build_catalog_rows(ONE, valid_from=valid, known_at=known, rule_version=rule)
        assert (
            publish({MACRO_SERIES: t}, landing=cfg.landing, run_id=f"s{i}", write=True).status
            == "ok"
        )
    if rows:
        t = pa.Table.from_pylist(rows, schema=MACRO_OBSERVATIONS.schema)
        assert (
            publish({MACRO_OBSERVATIONS: t}, landing=cfg.landing, run_id="o", write=True).status
            == "ok"
        )
    rep = publish_pending(cfg, run_id=name)
    assert rep.exit_code == 0, rep.to_json()
    return Store.open(cfg)


@pytest.mark.slow
def test_rule_bump_across_two_syncs_reads_new_rule_only(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 1, 10), rule=1),
        obs("GDPC1", Q3, 100.0, utc(2026, 1, 20, 12), rule=2),
    ]
    syncs = [(date(2026, 2, 1), utc(2026, 2, 1), 1), (date(2026, 2, 2), utc(2026, 2, 2), 2)]
    with _store_with_syncs(tmp_path, "s", rows, syncs) as store:
        assert values(read.series_asof(store, "us_gdp_real", utc(2026, 1, 15))) == []
        assert values(read.first_release(store, "us_gdp_real"))[0] == ("2008Q3", 100.0)
        (r,) = read.first_release(store, "us_gdp_real").to_pylist()
        assert r["known_at"] == utc(2026, 1, 20, 12)
        m = read.vintage_matrix(store, "us_gdp_real", date(2026, 1, 1), date(2026, 12, 31))
        assert m.column_names == ["period", "2026-01-20"]


def test_rule_listed_but_unpublished_reads_empty_with_warning(tmp_path):
    rows = [obs("GDPC1", Q3, 100.0, utc(2026, 1, 10), rule=1)]
    syncs = [(date(2026, 2, 2), utc(2026, 2, 2), 2)]
    with _store_with_syncs(tmp_path, "s", rows, syncs) as store:
        with pytest.warns(read.RuleVersionNotPublished):
            t = read.series_asof(store, "us_gdp_real", utc(2026, 3, 1))
        assert values(t) == []  # never the older rule's rows


def test_vintage_dates_are_provider_local(tmp_path):
    # end of 2008-10-30 in Chicago is 2008-10-31 04:59:59 UTC
    rows = [obs("GDPC1", Q3, 100.0, utc(2008, 10, 31, 4, 59, 59))]
    with make_store(tmp_path, "s", rows) as store:
        m = read.vintage_matrix(store, "us_gdp_real", date(2008, 10, 30), date(2008, 10, 30))
    assert m.column_names == ["period", "2008-10-30"]


def test_past_asof_uses_latest_catalog(tmp_path):
    # the catalogue was synced in 2026; a read as of 2008 still finds the series
    with make_store(tmp_path, "s", ROWS) as store:
        t = read.series_asof(store, "us_gdp_real", utc(2008, 11, 1))
        assert values(t) == [("2008Q3", 100.0)]
        assert t.schema.metadata[b"metadata_basis"] == b"latest"
        assert (
            read.first_release(store, "us_gdp_real").schema.metadata[b"metadata_basis"] == b"latest"
        )


ROUND = load_catalog(
    [],
    generated=[
        CatalogEntry(
            series_id="us_gdp_real",
            title="GDP",
            area="us",
            concept="gdp",
            unit="u",
            frequency="Q",
            segments=(
                Segment("alfred", "GDPC1", None, None),
                Segment("philly_rtdsm", "ROUTPUT_FIRST", None, None),
            ),
            pit_tier="A",
            first_release_source="philly_rtdsm",
        )
    ],
)


ROUND_TWO = load_catalog(
    [],
    generated=[
        CatalogEntry(
            series_id="us_gdp_real",
            title="GDP",
            area="us",
            concept="gdp",
            unit="u",
            frequency="Q",
            segments=(
                Segment("alfred", "GDPC1", date(1997, 1, 1), None),
                Segment("philly_rtdsm", "ROUTPUT_FIRST", None, None),
            ),
            pit_tier="A",
            first_release_source="philly_rtdsm",
        )
    ],
)


@pytest.mark.slow
def test_first_release_uses_round_source(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2008, 10, 30, 12, 30), tier="A"),
        obs("ROUTPUT_FIRST", Q3, 99.5, utc(2008, 10, 30, 12, 30), source="philly_rtdsm"),
        obs("GDPC1", Q4, 99.0, utc(2009, 1, 30, 13, 30)),
    ]
    with make_store(tmp_path, "s", rows, cat=ROUND) as store:
        got = [
            (r["period"], r["value"], r["source_code"])
            for r in read.first_release(store, "us_gdp_real").to_pylist()
        ]
        assert got == [("2008Q3", 99.5, "philly_rtdsm"), ("2008Q4", 99.0, "alfred")]
        # series_asof reads the revision source only
        assert values(read.series_asof(store, "us_gdp_real", utc(2009, 6, 1))) == [
            ("2008Q3", 100.0),
            ("2008Q4", 99.0),
        ]


def test_first_release_excludes_initial_backfill(tmp_path):
    rows = [dict(obs("GDPC1", Q3, 100.0, utc(2008, 10, 30, 12, 30)), initial_backfill=True)]
    rows.append(obs("GDPC1", Q3, 101.0, utc(2008, 11, 25, 13, 30)))
    with make_store(tmp_path, "s", rows) as store:
        # first seen as initial backfill: no first print; the later value is a revision
        assert values(read.first_release(store, "us_gdp_real")) == []


def test_first_release_never_a_revision_of_captured_history(tmp_path):
    # a period first captured as tier C was published before; its next value is a revision
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 11, 14, 5, 45), tier="C"),
        obs("GDPC1", Q3, 100.3, utc(2026, 12, 15, 10), tier="B"),
        obs("GDPC1", Q4, 99.0, utc(2026, 12, 15, 10), tier="B"),
    ]
    with make_store(tmp_path, "s", rows) as store:
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            assert values(read.first_release(store, "us_gdp_real")) == [("2008Q4", 99.0)]
        # the capture itself is neither a first print nor a vintage
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            assert values(read.first_release(store, "us_gdp_real", as_of=utc(2026, 12, 1))) == []
        m = read.vintage_matrix(store, "us_gdp_real", date(2026, 1, 1), date(2026, 12, 31))
        assert m.column_names == ["period", "2026-12-15"]


@pytest.mark.slow
def test_first_release_capture_before_its_segment(tmp_path):
    # the daily job captures a provider before the day its segment starts
    rows = [
        obs("GDPC1", Q3, 100.0, utc(1996, 12, 20), tier="C"),
        obs("GDPC1", Q3, 100.3, utc(1997, 1, 20), tier="B"),
        obs("GDPC1", Q4, 99.0, utc(1996, 12, 20), tier="C"),
        obs("ROUTPUT", Q4, 98.0, utc(1996, 12, 30), source="philly_rtdsm"),
        obs("GDPC1", Q4, 98.5, utc(1997, 1, 20), tier="B"),
    ]
    with make_store(tmp_path, "s", rows, cat=TWO) as store:
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            got = read.first_release(store, "us_gdp_real").to_pylist()
    # 2008Q3: a revision only. 2008Q4: the covering provider's own first vintage stays
    assert [(r["period"], r["value"], r["source_code"]) for r in got] == [
        ("2008Q4", 98.0, "philly_rtdsm")
    ]


@pytest.mark.slow
def test_first_release_never_a_revision_of_a_print_before_its_segment(tmp_path):
    # Rule 6 of 12-23: the revision source captured live (tier B, a true first print) before its
    # segment starts; its next value, inside the segment, is a revision, never a first release.
    # The earlier provider's vintages stop before these periods.
    q2 = date(2008, 4, 1)
    rows = [
        obs("ROUTPUT", q2, 97.0, utc(1996, 11, 1), source="philly_rtdsm"),
        obs("GDPC1", Q3, 100.0, utc(1996, 11, 29), tier="B"),  # never revised: no first at all
        obs("GDPC1", Q4, 96.5, utc(1996, 12, 23), tier="B"),
        obs("GDPC1", Q4, 96.9, utc(1997, 1, 28), tier="B"),  # the revision inside the segment
        obs("GDPC1", date(2009, 1, 1), 95.0, utc(1997, 1, 28), tier="B"),  # first shown inside
    ]
    with make_store(tmp_path, "s", rows, cat=TWO) as store:
        with pytest.warns(read.FirstReleaseWithheldWarning, match="2 periods "):
            got = read.first_release(store, "us_gdp_real").to_pylist()
        assert [(r["period"], r["value"]) for r in got] == [("2008Q2", 97.0), ("2009Q1", 95.0)]
        # an as-of before the revision: still nothing for 2008Q4
        with pytest.warns(read.FirstReleaseWithheldWarning, match="2 periods "):
            early = read.first_release(store, "us_gdp_real", as_of=utc(1997, 1, 1)).to_pylist()
        assert [r["period"] for r in early] == ["2008Q2"]
        # vintage_matrix and series_asof are unchanged: rows outside a segment stay out
        m = read.vintage_matrix(store, "us_gdp_real", date(1996, 1, 1), date(1997, 12, 31))
        assert m.column_names == ["period", "1996-10-31", "1997-01-27"]  # Chicago days


@pytest.mark.slow
def test_first_release_after_a_segment_end_and_withdrawn_rows_are_not_counted(tmp_path):
    # review minor: a version dated after its provider's segment ends is left out as before
    # (never "shown before its segment starts"), and a period whose only row outside is a
    # withdrawal is not counted
    rows = [
        obs("ROUTPUT", Q3, 100.0, utc(1997, 3, 1), source="philly_rtdsm"),  # after its 1996 end
        obs("ROUTPUT", date(2008, 4, 1), 97.0, utc(1997, 3, 1), source="philly_rtdsm"),  # only
        obs("GDPC1", Q3, 100.2, utc(1997, 3, 2)),
        obs("GDPC1", Q4, None, utc(1996, 12, 23), tier="B", status="withdrawn"),
        obs("GDPC1", Q4, 98.0, utc(1997, 1, 28)),
    ]
    with make_store(tmp_path, "s", rows, cat=TWO) as store, warnings.catch_warnings():
        warnings.simplefilter("error")
        got = read.first_release(store, "us_gdp_real").to_pylist()
    assert [(r["period"], r["value"], r["source_code"]) for r in got] == [
        ("2008Q3", 100.2, "alfred"),
        ("2008Q4", 98.0, "alfred"),
    ]


@pytest.mark.slow
def test_first_release_source_wins_over_a_print_before_the_revision_segment(tmp_path):
    # the entry's first-release source keeps its own first print of such a period
    rows = [
        obs("GDPC1", Q4, 96.5, utc(1996, 12, 23), tier="B"),
        obs("GDPC1", Q4, 96.9, utc(1997, 1, 28), tier="B"),
        obs("ROUTPUT_FIRST", Q4, 96.4, utc(1996, 12, 23), source="philly_rtdsm"),
    ]
    with make_store(tmp_path, "s", rows, cat=ROUND_TWO) as store:
        got = read.first_release(store, "us_gdp_real").to_pylist()
    assert [(r["value"], r["source_code"]) for r in got] == [(96.4, "philly_rtdsm")]


@pytest.mark.slow
def test_first_release_source_stands_beside_a_capture(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2008, 11, 14), tier="C"),
        obs("GDPC1", Q3, 100.3, utc(2008, 12, 15), tier="B"),
        obs("ROUTPUT_FIRST", Q3, 99.5, utc(2008, 10, 30, 12, 30), source="philly_rtdsm"),
    ]
    with make_store(tmp_path, "s", rows, cat=ROUND) as store:
        got = read.first_release(store, "us_gdp_real").to_pylist()
    assert [(r["value"], r["source_code"]) for r in got] == [(99.5, "philly_rtdsm")]


def test_known_at_kind_effective():
    assert read.known_at_kind_effective("release_calendar") == "published"
    assert read.known_at_kind_effective("release_rule") == "estimated"
    assert read.known_at_kind_effective("vintage_month_end") == "estimated"
    assert read.known_at_kind_effective("fetch_time") == "collected"
    assert read.known_at_kind_effective("backfill_fetch") == "collected"
    with pytest.raises(ValueError):
        read.known_at_kind_effective("guess")


# --- D3c: the euro-area switch date, and a warning when tier-C rows are withheld ----------------

SWITCHED = ("ea_hicp_yoy", "ea_gdp_real", "ea_unemployment_rate", "ea_esi")


def test_euro_area_switch_is_2028():
    entries = load_catalog().entries
    for sid in SWITCHED:
        by_source = {s.source_code: s for s in entries[sid].segments}
        assert by_source["ecb_rtd"].vintage_to == date(2027, 12, 31), sid
        assert by_source["eurostat"].vintage_from == date(2028, 1, 1), sid


def hicp(source, key, start, value, known, *, tier="A"):
    row = obs(key, start, value, known, source=source, tier=tier)
    period = f"{start:%Y-%m}"
    return {**row, "series_id": "ea_hicp_yoy", "period": period, "frequency": "M"}


def hicp_rows():
    """Real shape of ea_hicp_yoy: ECB vintages, and the same months captured from Eurostat (tier
    C), plus one month that only the capture has."""
    rtd, estat = "M.S0.N.P_C_OV.A", "prc_hicp_minr/M.RCH_A.TOTAL.EA"
    months = [date(2026, m, 1) for m in (8, 9, 10)]
    vintages = [
        hicp("ecb_rtd", rtd, d, 2.0 + i / 10, utc(2026, 11, 5, 22)) for i, d in enumerate(months)
    ]
    captured = [
        hicp("eurostat", estat, d, 2.0 + i / 10, utc(2026, 12, 15), tier="C")
        for i, d in enumerate([*months, date(2026, 11, 1)])
    ]
    return vintages + captured


@pytest.mark.slow
def test_hicp_history_survives_new_year_2027(tmp_path):
    with make_store(tmp_path, "s", hicp_rows(), cat=load_catalog()) as store:
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # ECB vintages serve the date: nothing is withheld
            before = values(read.series_asof(store, "ea_hicp_yoy", utc(2026, 12, 31, 12)))
            after = values(read.series_asof(store, "ea_hicp_yoy", utc(2027, 1, 2, 12)))
    assert [p for p, _ in before] == ["2026-08", "2026-09", "2026-10"]
    assert after == before


@pytest.mark.slow
def test_series_asof_warns_with_the_count_of_withheld_periods(tmp_path):
    with make_store(tmp_path, "s", hicp_rows(), cat=load_catalog()) as store:
        with pytest.warns(read.TierCWithheldWarning, match=r"ea_hicp_yoy: 4 periods"):
            assert values(read.series_asof(store, "ea_hicp_yoy", utc(2028, 1, 2, 12))) == []
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            t = read.series_asof(store, "ea_hicp_yoy", utc(2028, 1, 2, 12), allow_tier_c=True)
        assert t.num_rows == 4
        assert [w.category for w in caught] == [read.TierCWarning]  # returned, not withheld


@pytest.mark.slow
def test_withheld_counts_only_periods_the_result_lacks(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", Q3, 101.0, utc(2026, 11, 20)),  # revised since: served, not withheld
        obs("GDPC1", Q4, 99.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", date(2009, 1, 1), 98.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", date(2009, 1, 1), None, utc(2026, 11, 20), status="withdrawn"),
    ]
    with make_store(tmp_path, "s", rows) as store:
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            t = read.series_asof(store, "us_gdp_real", utc(2026, 11, 25))
        assert values(t) == [("2008Q3", 101.0)]
        # captured after as_of: still said, but never for a period that had not started then
        with pytest.warns(read.TierCWithheldWarning, match="2 periods"):
            assert values(read.series_asof(store, "us_gdp_real", utc(2008, 12, 1))) == []


@pytest.mark.slow
def test_first_release_does_not_blame_a_capture_for_backfill(tmp_path):
    # the ECB's first vintage carried these months: no first print, captured or not
    rows = [
        {**r, "initial_backfill": True} if r["source_code"] == "ecb_rtd" else r for r in hicp_rows()
    ]
    with make_store(tmp_path, "s", rows, cat=load_catalog()) as store:
        with (
            pytest.warns(read.FirstReleaseSourceMissingWarning),  # no Eurostat flash in this store
            pytest.warns(read.TierCWithheldWarning, match="1 period "),  # November: capture only
        ):
            assert values(read.first_release(store, "ea_hicp_yoy")) == []


@pytest.mark.slow
def test_withheld_count_is_what_allow_tier_c_returns(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", Q3, 100.5, utc(2026, 11, 9), tier="C"),  # captured twice: one period
        obs("GDPC1", Q4, None, utc(2026, 11, 2), tier="C", status="withdrawn"),
    ]
    with make_store(tmp_path, "s", rows) as store:
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            read.series_asof(store, "us_gdp_real", utc(2026, 11, 25))
        with pytest.warns(read.TierCWarning):
            t = read.series_asof(store, "us_gdp_real", utc(2026, 11, 25), allow_tier_c=True)
        assert values(t) == [("2008Q3", 100.0)]


@pytest.mark.slow
def test_surprises_never_warn_about_captures(tmp_path):
    from macro_data.surprises import compute_surprises

    with make_store(tmp_path, "s", hicp_rows(), cat=load_catalog()) as store:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            compute_surprises(store, load_catalog(), series_ids=["ea_hicp_yoy"])


@pytest.mark.slow
def test_first_release_and_matrix_warn_when_withheld(tmp_path):
    rows = [
        obs("GDPC1", Q3, 100.0, utc(2026, 11, 2), tier="C"),
        obs("GDPC1", Q3, 101.0, utc(2026, 11, 20)),
        obs("GDPC1", Q4, 99.0, utc(2026, 11, 2), tier="C"),
        # captured as withdrawn: nothing to withhold
        obs("GDPC1", date(2009, 1, 1), None, utc(2026, 11, 2), tier="C", status="withdrawn"),
    ]
    span = (date(2026, 1, 1), date(2026, 12, 31))
    with make_store(tmp_path, "s", rows) as store:
        with pytest.warns(read.TierCWithheldWarning, match="2 periods"):
            assert values(read.first_release(store, "us_gdp_real")) == []
        with pytest.warns(read.TierCWithheldWarning, match="1 period "):
            m = read.vintage_matrix(store, "us_gdp_real", *span)
        assert m.column("period").to_pylist() == ["2008Q3"]
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # nothing captured yet at that date
            read.first_release(store, "us_gdp_real", as_of=utc(2026, 11, 1))
            read.vintage_matrix(store, "us_gdp_real", *span, as_of=utc(2026, 11, 1))
