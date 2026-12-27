"""What a read has to say, kept per call; and the release calendar as a user asks for it."""

import threading
import warnings
from datetime import date

import pyarrow as pa
import pytest
from open_data_store.config import StoreConfig
from open_data_store.contracts.standard.sources import SOURCES
from open_data_store.publisher import approve_contract, publish_pending
from open_data_store.reader import Store
from test_read import ROWS, make_store, obs, utc

from macro_data import read
from macro_data.contracts import MACRO_FETCH_LOG, MACRO_RELEASES, contracts
from macro_data.pipeline import publish

C_ROW = obs("GDPC1", date(2007, 1, 1), 90.0, utc(2010, 1, 1), tier="C")


def test_findings_are_returned_instead_of_warned(tmp_path):
    with make_store(tmp_path, "s", [*ROWS, C_ROW]) as store:
        with pytest.warns(read.TierCWithheldWarning):  # a direct caller still gets the warning
            read.series_asof(store, "us_gdp_real", utc(2011, 1, 1))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with read.collect_findings() as said:
                read.series_asof(store, "us_gdp_real", utc(2011, 1, 1))
    assert [f.code for f in said] == ["tier_c_withheld"] and "1 period" in said[0].detail


def test_concurrent_reads_keep_their_own_findings():
    ready, out = threading.Barrier(8), {}

    def one(i):
        with read.collect_findings() as said:
            ready.wait()
            for k in range(200):
                read._say(f"{i}:{k}", read.TierCWithheldWarning, 1)
        out[i] = [f.detail for f in said]

    threads = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert out == {i: [f"{i}:{k}" for k in range(200)] for i in range(8)}


def event(day, known, *, released=False, rule=1, at=None):
    at = at or utc(day.year, day.month, day.day, 13, 30)
    return {
        "valid_date": day, "known_at": known, "known_at_kind": "collected",
        "known_at_basis": "fetch_time", "rule_version": rule, "source_code": "bls_calendar",
        "source_doc_id": None, "release_id": "bls.cpi", "release_name": "Consumer Price Index",
        "reference_period": "unstated", "round": "single", "scheduled_at": at,
        "released_at": at if released else None,
    }  # fmt: skip


def calendar_store(tmp_path, events):
    cfg = StoreConfig(data_root=tmp_path / "c", catalog=str(tmp_path / "c.ducklake"))
    for c in [*contracts(), SOURCES]:
        approve_contract(cfg, c, "test")
    log = {
        "valid_date": date(2026, 1, 5), "known_at": utc(2026, 1, 5), "known_at_kind": "collected",
        "known_at_basis": "fetch_time", "rule_version": 1, "source_code": "bls_calendar",
        "source_doc_id": None, "fetch_id": "f", "provider_key": None, "request": "{}",
        "status": "ok", "payload_bytes": 1, "archive_ref": None, "payload_sha256": None,
    }  # fmt: skip
    tables = {
        MACRO_RELEASES: pa.Table.from_pylist(events, schema=MACRO_RELEASES.schema),
        MACRO_FETCH_LOG: pa.Table.from_pylist([log], schema=MACRO_FETCH_LOG.schema),
    }
    step = publish(tables, landing=cfg.landing, run_id="c", write=True)
    assert step.status == "ok", step
    assert publish_pending(cfg).exit_code == 0
    return Store.open(cfg)


JAN, FEB, MOVED = date(2026, 1, 13), date(2026, 2, 11), date(2026, 2, 13)
SEEN = utc(2026, 1, 5)


def year(store, **kw):
    t = read.releases(store, date(2026, 1, 1), date(2026, 12, 31), **kw)
    return [(r["valid_date"], r["event_status"]) for r in t.to_pylist()]


def test_a_release_is_scheduled_then_released_or_unconfirmed(tmp_path):
    events = [
        event(JAN, SEEN),
        event(JAN, utc(2026, 1, 13, 13, 30), released=True),
        event(FEB, SEEN),
        event(MOVED, utc(2026, 1, 20)),  # the calendar moved February's release
    ]
    with calendar_store(tmp_path, events) as store:
        assert year(store, as_of=utc(2026, 1, 1)) == []  # not captured yet
        assert year(store, as_of=utc(2026, 1, 6)) == [(JAN, "scheduled"), (FEB, "scheduled")]
        after = year(store, as_of=utc(2026, 2, 12))
        assert after == [(JAN, "released"), (FEB, "unconfirmed"), (MOVED, "scheduled")]
        assert year(store, release_id="bea.gdp") == []
        one = read.releases(store, JAN, JAN, release_id="bls.cpi", as_of=utc(2026, 1, 14))
        assert one["time_basis"].to_pylist() == ["calendar"]
        cover = read.calendar_coverage(store).to_pylist()
    assert cover == [
        {
            "source_code": "bls_calendar", "release_ids": ["bls.cpi"], "first_day": JAN,
            "last_day": MOVED, "captured_at": SEEN,
        }
    ]  # fmt: skip


def test_a_rule_bump_does_not_double_the_calendar(tmp_path):
    with calendar_store(tmp_path, [event(JAN, SEEN), event(JAN, SEEN, rule=2)]) as store:
        t = read.releases(store, JAN, JAN, as_of=utc(2026, 1, 6))
    assert t["rule_version"].to_pylist() == [2]


def test_an_empty_store_has_the_same_columns(tmp_path):
    with make_store(tmp_path, "s", ROWS) as store:
        t = read.releases(store, JAN, FEB)
        assert t.num_rows == 0 and {"event_status", "time_basis"} <= set(t.column_names)
        assert read.calendar_coverage(store).num_rows == 0


def test_holds_tells_loaded_from_listed(tmp_path):
    with make_store(tmp_path, "full", [C_ROW]) as store:  # a tier-C row counts
        assert read.holds(store, "us_gdp_real")
    with make_store(tmp_path, "none", []) as store:
        assert not read.holds(store, "us_gdp_real")


def _hicp(source, key, month, value, known, *, backfill=False):
    row = obs(key, month, value, known, source=source)
    return row | {
        "series_id": "ea_hicp_yoy", "period": month.isoformat()[:7], "frequency": "M",
        "initial_backfill": backfill,
    }  # fmt: skip


def test_first_releases_without_their_own_source_are_said_and_not_held(tmp_path):
    from macro_data.catalog import load_catalog

    cat = load_catalog()
    keys = {s.source_code: s.provider_key for s in cat.entries["ea_hicp_yoy"].segments}
    jan, feb = date(2024, 1, 1), date(2024, 2, 1)
    ecb = [
        _hicp("ecb_rtd", keys["ecb_rtd"], jan, 2.8, utc(2024, 3, 6), backfill=True),
        _hicp("ecb_rtd", keys["ecb_rtd"], feb, 2.6, utc(2024, 4, 10)),
    ]
    with make_store(tmp_path, "ecb", ecb, cat=cat) as store:
        assert read.holds(store, "ea_hicp_yoy")
        assert not read.holds(store, "ea_hicp_yoy", "first_release")
        with read.collect_findings() as said:
            read.first_release(store, "ea_hicp_yoy")
        with pytest.warns(read.FirstReleaseSourceMissingWarning):
            read.first_release(store, "ea_hicp_yoy")
    codes = {f.code: f.detail for f in said}
    assert "eurostat_releases" in codes["first_release_source_missing"]
    assert "1 older period " in codes["first_release_unknown"]
    flash = _hicp("eurostat_releases", keys["eurostat_releases"], feb, 2.7, utc(2024, 3, 1))
    with make_store(tmp_path, "both", [*ecb, flash], cat=cat) as store:
        assert read.holds(store, "ea_hicp_yoy", "first_release")
        assert not read.holds(store, "ea_hicp_yoy", "surprises", method="naive")
