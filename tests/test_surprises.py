"""Surprises on a real local store (spec §9, §17 S3–S4)."""

import math
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa
import pytest
from open_data_store.config import StoreConfig
from open_data_store.contracts.standard.sources import SOURCES
from open_data_store.publisher import approve_contract, publish_pending
from open_data_store.reader import Store

from macro_data import read
from macro_data.build import build_catalog_rows
from macro_data.catalog import load_catalog
from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_SERIES, MACRO_SURPRISES, contracts
from macro_data.pipeline import publish
from macro_data.surprises import NAIVE_V1, NOWCAST_V1, SURVEY_V1, MethodSpec, compute_surprises

CAT = load_catalog()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def month(i):  # i = 0 → 2010-01
    return date(2010 + i // 12, i % 12 + 1, 1)


def obs(source, key, sid, start, period, value, known, freq="M", label=None, basis="release_rule"):
    return {
        "valid_date": start,
        "known_at": known,
        "known_at_kind": "published",
        "known_at_basis": basis,
        "rule_version": 1,
        "source_code": source,
        "source_doc_id": None,
        "provider_key": key,
        "series_id": sid,
        "period": period,
        "frequency": freq,
        "value": value,
        "status": "ok",
        "pit_tier": "A",
        "vintage_label": label,
        "curve_id": None,
        "tenor_months": None,
        "fetch_id": "f",
        "observed_at": None,
        "initial_backfill": False,
    }


def released(i):  # first print of month i: the 15th of the next month, 08:30 New York
    nxt = month(i + 1)
    return datetime(nxt.year, nxt.month, 15, 13, 30, tzinfo=UTC)


N = 60
LEVELS = [100.0]
for i in range(1, N):
    LEVELS.append(LEVELS[-1] * (1 + 0.002 + 0.001 * math.sin(i)))


def cpi_rows(extra=()):
    rows = []
    for i in range(N):
        p = month(i)
        rows.append(
            obs("alfred", "CPIAUCSL", "us_cpi_sa_index", p, f"{p:%Y-%m}", LEVELS[i], released(i))
        )
        # a small revision of every period ten days after its first print
        rows.append(
            obs(
                "alfred",
                "CPIAUCSL",
                "us_cpi_sa_index",
                p,
                f"{p:%Y-%m}",
                LEVELS[i] * 1.0005,
                released(i) + timedelta(days=10),
            )
        )
        # Cleveland nowcast of month i: one value the day before the release, one after
        r = released(i)
        eve = datetime(r.year, r.month, r.day, tzinfo=UTC) - timedelta(hours=1)
        rows.append(
            obs(
                "cleveland_nowcast",
                "cleveland:cpi:mom",
                "us_nowcast_cpi_mom",
                p,
                f"{p:%Y-%m}",
                0.25,
                eve,
                basis="date_end_of_day",
            )
        )
        rows.append(
            obs(
                "cleveland_nowcast",
                "cleveland:cpi:mom",
                "us_nowcast_cpi_mom",
                p,
                f"{p:%Y-%m}",
                9.99,
                r + timedelta(hours=10),
                basis="date_end_of_day",
            )
        )
    return rows + list(extra)


def _q_after(start):
    m = start.month + 3
    return date(start.year + (m > 12), (m - 1) % 12 + 1, 1)


def gdp_rows():
    rows = []
    lvl = 15000.0
    for k in range(8):
        start = date(2012 + k // 4, 3 * (k % 4) + 1, 1)
        rel = datetime(
            start.year + (start.month + 3 > 12),
            (start.month + 3 - 1) % 12 + 1,
            28,
            12,
            30,
            tzinfo=UTC,
        )
        rows.append(
            obs(
                "alfred",
                "GDPC1",
                "us_gdp_real",
                start,
                f"{start.year}Q{k % 4 + 1}",
                lvl,
                rel,
                freq="Q",
            )
        )
        lvl *= 1.006
        label = f"{start.year}Q{k % 4 + 1}"
        spf_known = rel - timedelta(days=60)
        prev = date(start.year - (start.month == 1), (start.month - 4) % 12 + 1, 1)
        rows.append(
            obs(
                "philly_spf",
                "spf:RGDP:2",
                "us_spf_rgdp_h2",
                start,
                label,
                lvl,
                spf_known,
                freq="Q",
                label=label,
                basis="release_calendar",
            )
        )
        rows.append(
            obs(
                "philly_spf",
                "spf:RGDP:1",
                "us_spf_rgdp_h1",
                prev,
                "x",
                lvl / 1.005,
                spf_known,
                freq="Q",
                label=label,
                basis="release_calendar",
            )
        )
    return rows


def make_store(tmp_path, name, rows):
    cfg = StoreConfig(data_root=tmp_path / name, catalog=str(tmp_path / f"{name}.ducklake"))
    for c in [*contracts(), SOURCES]:
        approve_contract(cfg, c, "test")
    series = build_catalog_rows(
        CAT, valid_from=date(2026, 1, 1), known_at=utc(2026, 12, 1), rule_version=1
    )
    t = pa.Table.from_pylist(rows, schema=MACRO_OBSERVATIONS.schema)
    assert (
        publish(
            {MACRO_SERIES: series, MACRO_OBSERVATIONS: t},
            landing=cfg.landing,
            run_id=name,
            write=True,
        ).status
        == "ok"
    )
    rep = publish_pending(cfg, run_id=name)
    assert rep.exit_code == 0, rep.to_json()
    return Store.open(cfg)


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("s")
    with make_store(tmp, "base", cpi_rows() + gdp_rows()) as store:
        base = compute_surprises(store, CAT, series_ids=["us_cpi_sa_index", "us_gdp_real"])
    # the same store plus revisions known only after every release (truncation invariance)
    late = [
        obs(
            "alfred",
            "CPIAUCSL",
            "us_cpi_sa_index",
            month(i),
            f"{month(i):%Y-%m}",
            LEVELS[i] * 1.2,
            utc(2026, 6, 1),
        )
        for i in range(N)
    ]
    with make_store(tmp, "late", cpi_rows(late) + gdp_rows()) as store:
        injected = compute_surprises(store, CAT, series_ids=["us_cpi_sa_index", "us_gdp_real"])
    return base, injected


def rows(res, method, sid="us_cpi_sa_index"):
    return [r for r in res.table.to_pylist() if r["method"] == method and r["series_id"] == sid]


@pytest.mark.slow
def test_mom_actual_within_one_vintage(results):
    base, _ = results
    r = next(x for x in rows(base, "nowcast") if x["reference_period"] == "2011-03")
    i = 14  # 2011-03
    # first print of March over February as known at March's release (February revised by then)
    expected = (LEVELS[i] / (LEVELS[i - 1] * 1.0005) - 1) * 100
    assert r["actual"] == pytest.approx(expected)


@pytest.mark.slow
def test_nowcast_previous_business_day(results):
    base, _ = results
    assert {r["expected"] for r in rows(base, "nowcast")} == {0.25}  # never the post-release 9.99


def test_naive_uses_only_pre_release_vintage(results):
    base, injected = results
    a = [(r["reference_period"], r["expected"]) for r in rows(base, "naive")]
    b = [(r["reference_period"], r["expected"]) for r in rows(injected, "naive")]
    assert a and a == b


def test_expectation_strictly_before_release(results):
    base, _ = results
    assert all(r["expectation_known_at"] < r["released_at"] for r in base.table.to_pylist())


def test_surprise_known_at_max_inputs(results):
    base, _ = results
    for r in base.table.to_pylist():
        assert r["known_at"] == r["released_at"]  # the release is the latest input


def test_std_null_under_24(results):
    base, _ = results
    nc = sorted(rows(base, "nowcast"), key=lambda r: r["released_at"])
    assert all(r["surprise_std"] is None for r in nc[:24])
    assert all(r["surprise_std"] is not None for r in nc[25:])


def test_survey_quarterly_only(results):
    base, _ = results
    assert rows(base, "survey") == []  # CPI is monthly
    gdp = rows(base, "survey", "us_gdp_real")
    assert gdp and all(r["round"] == "advance" for r in gdp)
    assert gdp[0]["expected"] == pytest.approx(((1.005) ** 4 - 1) * 100)


@pytest.mark.slow
def test_new_params_new_version_old_rows_kept(tmp_path):
    with make_store(tmp_path, "v", cpi_rows()) as store:
        v2 = MethodSpec("naive", 2, {"max_p": 2, "window_years": 5})
        res = compute_surprises(store, CAT, series_ids=["us_cpi_sa_index"], methods=[NAIVE_V1, v2])
    keys = {(r["reference_period"], r["method_version"]) for r in res.table.to_pylist()}
    assert any(v == 1 for _, v in keys) and any(v == 2 for _, v in keys)
    assert res.table.schema == MACRO_SURPRISES.schema


@pytest.mark.slow
def test_read_surprises(tmp_path):
    with make_store(tmp_path, "r", cpi_rows()) as store:
        res = compute_surprises(store, CAT, series_ids=["us_cpi_sa_index"], methods=[NOWCAST_V1])
    cfg = StoreConfig(data_root=tmp_path / "r", catalog=str(tmp_path / "r.ducklake"))
    assert (
        publish({MACRO_SURPRISES: res.table}, landing=cfg.landing, run_id="s", write=True).status
        == "ok"
    )
    assert publish_pending(cfg, run_id="s2").exit_code == 0
    with Store.open(cfg) as store:
        t = read.surprises(store, series_id="us_cpi_sa_index", method="nowcast", as_of=released(20))
        assert t.num_rows and all(r["released_at"] <= released(20) for r in t.to_pylist())
        assert t.schema.metadata[b"metadata_basis"] == b"latest"
    _ = SURVEY_V1


def test_read_the_latest_method_version_only(tmp_path):
    v2 = MethodSpec("naive", 2, {"max_p": 2, "window_years": 5})
    with make_store(tmp_path, "m", cpi_rows()) as store:
        res = compute_surprises(store, CAT, series_ids=["us_cpi_sa_index"], methods=[NAIVE_V1, v2])
    cfg = StoreConfig(data_root=tmp_path / "m", catalog=str(tmp_path / "m.ducklake"))
    step = publish({MACRO_SURPRISES: res.table}, landing=cfg.landing, run_id="s", write=True)
    assert step.status == "ok" and publish_pending(cfg, run_id="s2").exit_code == 0
    kw = {"series_id": "us_cpi_sa_index", "method": "naive", "as_of": datetime.now(UTC)}
    with Store.open(cfg) as store:
        every = read.surprises(store, **kw)["method_version"].to_pylist()
        newest = read.surprises(store, **kw, latest_method_version=True)
    assert set(every) == {1, 2} and set(newest["method_version"].to_pylist()) == {2}


def test_published_surprises_are_never_restated(results):
    from macro_data.surprises import new_rows_only

    base, _ = results
    t = base.table
    assert new_rows_only(t, t).num_rows == 0
    assert new_rows_only(t, t.slice(0, 5)).num_rows == t.num_rows - 5


def test_params_record_min_history(results):
    base, _ = results
    import json

    assert json.loads(base.table.to_pylist()[0]["params_json"])["min_history"] == 24


@pytest.mark.slow
def test_series_missing_from_store_is_a_finding(tmp_path):
    import dataclasses

    from macro_data.catalog import Catalog

    base = CAT.entries["us_cpi_sa_index"]
    extra = dataclasses.replace(
        base,
        series_id="us_cpi_not_synced",
        segments=tuple(dataclasses.replace(s, provider_key="NOTSYNCED") for s in base.segments),
    )
    cat = Catalog([*CAT.entries.values(), extra])
    with make_store(tmp_path, "m", cpi_rows()) as store:
        res = compute_surprises(store, cat, series_ids=["us_cpi_not_synced", "nope"])
    codes = {(f.code, f.provider_key) for f in res.findings}
    assert ("series_not_in_store", "us_cpi_not_synced") in codes
    assert ("unknown_series", "nope") in codes
    assert res.table.num_rows == 0


def test_store_without_catalogue_is_a_finding():
    class Empty:
        def is_published(self, table):
            return False

    res = compute_surprises(Empty(), CAT)
    assert [f.code for f in res.findings] == ["catalog_not_published"]
    assert res.table.num_rows == 0


def test_missing_data_codes_degrade():
    from macro_data.pipeline import DEGRADING

    assert {"catalog_not_published", "series_not_in_store"} <= DEGRADING


@pytest.mark.slow
def test_catalog_unchanged_after_a_store_round_trip(tmp_path):
    from macro_data.cli import catalog_rows_equal

    rebuilt = build_catalog_rows(
        CAT, valid_from=date(2026, 12, 20), known_at=utc(2026, 12, 20), rule_version=1
    ).to_pylist()
    with make_store(tmp_path, "c", cpi_rows()) as store:
        stored = store.read_asof(MACRO_SERIES.table_name, utc(2026, 12, 20)).to_pylist()
    assert catalog_rows_equal(rebuilt, stored)
    bumped = [dict(r, rule_version=2) for r in rebuilt]
    assert not catalog_rows_equal(bumped, stored)
