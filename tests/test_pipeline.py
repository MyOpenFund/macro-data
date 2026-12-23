import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fred_mock import is_vintagedates, vintagedates
from open_data_store.config import StoreConfig
from open_data_store.publisher import PublishReport, approve_contract, publish_pending
from open_data_store.reader import Store

from macro_data.adapters.base import FetchRequest
from macro_data.adapters.fred import FredAdapter
from macro_data.archive import RawArchive
from macro_data.catalog import CatalogEntry, Segment, load_catalog
from macro_data.contracts import MACRO_FETCH_LOG, MACRO_OBSERVATIONS, contracts
from macro_data.daily import verdict
from macro_data.http import RateLimitedClient
from macro_data.pipeline import (
    StepResult,
    backfill,
    build,
    fetch,
    full_catalog,
    publish,
    verify,
)
from macro_data.timing import load_rules

KEYS = ("AAA", "BBB", "CCC", "DDD")
T0 = datetime(2026, 12, 1, tzinfo=UTC)
CAT = load_catalog(
    [],
    generated=[
        CatalogEntry(
            series_id=f"us_test_{k.lower()}",
            title=k,
            area="us",
            concept="c",
            unit="u",
            frequency="M",
            segments=(Segment("alfred", k, None, None),),
            pit_tier="A",
            release_id="bls.cpi",
        )
        for k in KEYS
    ],
)
OBS = {
    "count": 2,
    "observations": [
        {
            "date": "2008-09-01",
            "value": "1.5",
            "realtime_start": "2008-10-16",
            "realtime_end": "2009-02-19",
        },
        {
            "date": "2008-09-01",
            "value": "1.6",
            "realtime_start": "2009-02-20",
            "realtime_end": "9999-12-31",
        },
    ],
}


def adapter(fail_on=None, calls=None, obs=None):
    obs = obs or OBS

    def handler(req):
        sid = req.url.params["series_id"]
        if is_vintagedates(req):  # the first request of every series fetch
            if calls is not None:
                calls.append(sid)
            if sid == fail_on:
                return httpx.Response(503)
            return vintagedates(obs)
        return httpx.Response(200, json=obs)

    cl = RateLimitedClient(
        "alfred", rate_per_min=60000, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    return FredAdapter("dummy", cl, frequency={k: "M" for k in KEYS})


@pytest.fixture
def archive(tmp_path):
    return RawArchive(tmp_path / "archive")


def built(archive):
    return build(archive, CAT, load_rules(), {"alfred": adapter()}, source_code="alfred")


def test_dry_run_writes_nothing(archive, tmp_path):
    res = fetch(adapter(), [FetchRequest("observations", KEYS)], archive, write=False)
    # one vintagedates answer and one observations page per series
    assert res.status == "ok" and res.counts["fetched"] == 8
    assert not archive.root.exists() or not any(archive.root.rglob("*.bin"))
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    b = built(archive)
    landing = tmp_path / "landing"
    p = publish(
        {MACRO_OBSERVATIONS: b.tables["macro_observations"]},
        landing=landing,
        run_id="r",
        write=False,
    )
    assert p.status == "ok" and p.counts["macro_observations_v1"] == 8
    assert not landing.exists()


def test_publish_writes_landing_batches(archive, tmp_path):
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    b = built(archive)
    # the fetch log has a row per archived answer, vintagedates included
    assert b.status == "ok" and b.counts == {"observations": 8, "fetch_log": 8}
    landing = tmp_path / "landing"
    tables = {
        MACRO_OBSERVATIONS: b.tables["macro_observations"],
        MACRO_FETCH_LOG: b.tables["macro_fetch_log"],
    }
    p = publish(tables, landing=landing, run_id="r", write=True)
    assert p.status == "ok"
    dirs = sorted(d.name for d in landing.iterdir())
    assert dirs == ["macro_fetch_log_v1", "macro_observations_v1", "sources_v1"]
    again = publish(tables, landing=landing, run_id="r2", write=True)
    assert again.batches[1:] == p.batches[1:]  # same rows, same batch ids (sources restamped)


def test_backfill_resumes_after_failure(archive):
    calls = []
    first = backfill(adapter(fail_on="CCC", calls=calls), list(KEYS), archive)
    assert first.status == "error"
    assert calls[:2] == ["AAA", "BBB"] and "DDD" not in calls
    calls.clear()
    second = backfill(adapter(calls=calls), list(KEYS), archive)
    assert second.status == "ok" and calls == ["CCC", "DDD"]
    assert second.counts["skipped_done"] == 2


def test_parse_error_is_error(archive):
    def handler(req):
        if is_vintagedates(req):
            return vintagedates(OBS)
        return httpx.Response(200, content=b'{"count": 1, "obs": []}')

    cl = RateLimitedClient("alfred", rate_per_min=60000, transport=httpx.MockTransport(handler))
    a = FredAdapter("k", cl, frequency={"AAA": "M"})
    res = fetch(a, [FetchRequest("observations", ("AAA",))], archive)
    assert res.status == "error" and res.findings[0].code == "parse_error"
    assert list(archive.iter("alfred"))  # the bad payload stays archived for diagnosis


def test_end_to_end_local_store(archive, tmp_path):
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    b = built(archive)
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    for c in contracts():
        approve_contract(cfg, c, "test")
    from open_data_store.contracts.standard.sources import SOURCES

    approve_contract(cfg, SOURCES, "test")
    tables = {
        MACRO_OBSERVATIONS: b.tables["macro_observations"],
        MACRO_FETCH_LOG: b.tables["macro_fetch_log"],
    }
    publish(tables, landing=cfg.landing, run_id="r", write=True)
    rep = publish_pending(cfg, run_id="p1")
    assert rep.exit_code == 0, rep.to_json()
    with Store.open(cfg) as store:
        early = store.read_asof(
            "macro_observations", datetime(2009, 1, 1, tzinfo=UTC), filters={"provider_key": "AAA"}
        ).to_pylist()
        assert [(r["valid_date"], r["value"]) for r in early] == [(date(2008, 9, 1), 1.5)]
        late = store.read_asof("macro_observations", filters={"provider_key": "AAA"}).to_pylist()
        assert [r["value"] for r in late] == [1.6]
        v = verify(b.tables["macro_observations"], store, source_code="alfred")
        assert v.status == "ok", v.to_dict()
    # a rerun over the same archive republishes identical rows: no conflict
    publish(tables, landing=cfg.landing, run_id="r2", write=True)
    rep2 = publish_pending(cfg, run_id="p2")
    assert rep2.exit_code == 0, rep2.to_json()


def test_report_json_serialisable(archive):
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    json.dumps(built(archive).to_dict())


def test_verify_ignores_older_rule_versions(archive, tmp_path):
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    old = built(archive).tables["macro_observations"]
    new = build(
        archive, CAT, load_rules(), {"alfred": adapter()}, source_code="alfred", rule_version=2
    ).tables["macro_observations"]
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    from open_data_store.contracts.standard.sources import SOURCES

    for c in [*contracts(), SOURCES]:
        approve_contract(cfg, c, "test")
    publish({MACRO_OBSERVATIONS: old}, landing=cfg.landing, run_id="a", write=True)
    publish({MACRO_OBSERVATIONS: new}, landing=cfg.landing, run_id="b", write=True)
    assert publish_pending(cfg, run_id="p").exit_code == 0
    with Store.open(cfg) as store:
        assert verify(new, store, source_code="alfred").status == "ok"


def test_fetch_log_independent_of_parser(archive):
    from macro_data.archive import FetchResult
    from macro_data.pipeline import build_fetch_log

    archive.put(
        FetchResult(
            "alfred", "NEWID", "observations", b"{}", "j", datetime(2026, 12, 1, tzinfo=UTC), "ok"
        )
    )
    a = build_fetch_log(archive, adapter(), source_code="alfred").to_pylist()
    b = build_fetch_log(archive, FredAdapter("k", frequency={"NEWID": "M"}), source_code="alfred")
    assert a == b.to_pylist() and a[0]["status"] == "ok" and a[0]["payload_bytes"] == 2


def test_bad_payload_superseded_by_later_good_fetch(archive):
    from macro_data.archive import FetchResult

    archive.put(
        FetchResult(
            "alfred", "AAA", "observations", b"<html>", "t", datetime(2026, 12, 1, tzinfo=UTC), "ok"
        )
    )
    with pytest.raises(Exception, match="not JSON"):
        build_observations_only(archive)
    fetch(adapter(), [FetchRequest("observations", ("AAA",))], archive)
    res = built(archive)
    assert res.status == "degraded"
    assert "superseded_bad_payload" in [f.code for f in res.findings]
    assert res.counts["observations"] == 2


def build_observations_only(archive):
    from macro_data.build import build_observations

    return build_observations(
        archive, CAT, load_rules(), {"alfred": adapter()}, source_code="alfred", rule_version=1
    )


def test_fredmd_history_zip_builds_as_its_files_do(archive, tmp_path):
    """A zip is read file by file; the rows are those of the same files archived one by one."""
    import io
    import zipfile

    from macro_data.adapters.fredmd import FredMdAdapter
    from macro_data.archive import FetchResult

    def csv(*rows):
        return ("sasdate,AAA,BBB\nTransform:,1,1\n" + "\n".join(rows) + "\n").encode()

    files = {
        "2020-01-md.csv": csv("11/1/2019,1.0,5.0", "12/1/2019,2.0,"),
        "2020-02-md.csv": csv("11/1/2019,1.0,5.0", "12/1/2019,2.5,6.0"),
        "2020-03-md.csv": csv("12/1/2019,2.5,6.0", "1/1/2020,3.0,7.0"),
        "2020-03-qd.csv": csv("12/1/2019,9.0,8.0"),
    }
    at = datetime(2026, 12, 1, tzinfo=UTC)

    def file(name, payload):
        return FetchResult("fredmd", name, "vintage", payload, "", at, "ok", {})

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, payload in files.items():
            z.writestr(name, payload)
    zipped = RawArchive(tmp_path / "zip")
    zipped.put(file("historical-vintages-of-fred-md.zip", buffer.getvalue()))
    for name, payload in files.items():
        archive.put(file(name, payload))

    def rows(ar):
        res = build(
            ar, full_catalog(ar), load_rules(), {"fredmd": FredMdAdapter()}, source_code="fredmd"
        )
        drop = {"fetch_id"}
        return [
            {k: v for k, v in r.items() if k not in drop}
            for r in res.tables["macro_observations"].to_pylist()
        ]

    got = rows(zipped)
    assert got == rows(archive)
    aaa = [(r["period"], r["value"], r["status"]) for r in got if r["provider_key"] == "md:AAA"]
    assert aaa == [
        ("2019-11", 1.0, "ok"),
        ("2019-11", None, "withdrawn"),
        ("2019-12", 2.0, "ok"),
        ("2019-12", 2.5, "ok"),
        ("2020-01", 3.0, "ok"),
    ]


def test_fredmd_dropped_mnemonic_keeps_entry(archive):
    from macro_data.archive import FetchResult
    from macro_data.pipeline import full_catalog

    old = b"sasdate,RPI,INDPRO\nTransform:,5,5\n1/1/1959,1,2\n"
    new = b"sasdate,INDPRO\nTransform:,5\n1/1/1959,2\n"
    t = datetime(2026, 12, 1, tzinfo=UTC)
    archive.put(FetchResult("fredmd", "2026-08-md.csv", "vintage", old, "t", t, "ok"))
    archive.put(FetchResult("fredmd", "2026-09-md.csv", "vintage", new, "t", t, "ok"))
    archive.put(FetchResult("fredmd", "2026-10-md.csv", "vintage", b"<html>", "t", t, "ok"))
    cat = full_catalog(archive)
    assert {"us_fredmd_rpi", "us_fredmd_indpro"} <= set(cat.entries)


def test_published_sources_not_restamped(archive, tmp_path):
    from macro_data.sources import sources

    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    tables = {MACRO_OBSERVATIONS: built(archive).tables["macro_observations"]}
    published = {s.code: s for s in sources()}
    landing = tmp_path / "landing"
    publish(tables, landing=landing, run_id="r", write=True, published_sources=published)
    assert sorted(d.name for d in landing.iterdir()) == ["macro_observations_v1"]


def test_contracts_partitioned_by_source():
    assert all(c.partition_by == ("source_code",) for c in contracts())


def test_publish_store_backup_failure_is_error(monkeypatch, tmp_path):
    import macro_data.backup as backup
    import macro_data.pipeline as pipeline

    def boom(catalog, directory, **kw):
        raise backup.BackupError("pg_dump failed")

    called = []
    monkeypatch.setattr(backup, "dump_catalog", boom)
    monkeypatch.setattr(pipeline, "publish_pending", lambda *a, **k: called.append(1))
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    res = pipeline.publish_store(cfg, "r", backup_dir=tmp_path / "dumps")
    assert res.status == "error"
    assert [f.code for f in res.findings] == ["backup_failed"]
    assert called == []


def test_make_adapter_transport():
    from macro_data.adapters.registry import make_adapter

    seen = []

    def handler(req):
        seen.append(req.url.path)
        return vintagedates(OBS) if is_vintagedates(req) else httpx.Response(200, json=OBS)

    a = make_adapter("alfred", CAT, transport=httpx.MockTransport(handler))
    a._key = "dummy"
    list(a.fetch(FetchRequest("observations", ("AAA",))))
    assert any(p.endswith("series/observations") for p in seen)


def test_make_adapter_unknown_source():
    from macro_data.adapters.registry import UnknownSource, make_adapter

    with pytest.raises(UnknownSource):
        make_adapter("nope", CAT)


@pytest.mark.parametrize(
    "source,rate",
    [("alfred", None), ("ecb", 30), ("eurostat", 10), ("bundesbank", 20), ("ecb_rtd", 10)],
)
def test_make_adapter_transport_rate(source, rate):
    from macro_data.adapters import fred
    from macro_data.adapters.registry import make_adapter

    a = make_adapter(source, CAT, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    expected = fred.RATE_PER_MIN if rate is None else rate
    assert a._client.interval == pytest.approx(60.0 / expected)


def test_publish_store_reports_fatal(monkeypatch, tmp_path):
    import macro_data.pipeline as pipeline

    class Rep:
        exit_code = 1
        fatal = "Could not set lock on file"

    monkeypatch.setattr(pipeline, "publish_pending", lambda *a, **k: Rep())
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    res = pipeline.publish_store(cfg, "r", backup_dir=None)
    assert res.status == "error"
    assert [(f.code, f.detail) for f in res.findings] == [
        ("publish_failed", "Could not set lock on file")
    ]


def test_publish_store_names_every_refused_batch(archive, tmp_path):
    import macro_data.pipeline as pipeline

    # the publisher itself refuses these batches: their contracts are not approved
    fetch(adapter(), [FetchRequest("observations", KEYS)], archive)
    tables = built(archive).tables
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    by_name = {c.name: c for c in contracts()}
    landed = publish(
        {by_name[n]: t for n, t in tables.items()}, landing=cfg.landing, run_id="r", write=True
    )
    res = pipeline.publish_store(cfg, "p", backup_dir=None)
    assert res.status == "degraded" and res.counts == {"exit_code": 3}  # as before
    assert sorted((f.code, f.provider_key) for f in res.findings) == [
        ("batch_refused", "macro_fetch_log"),
        ("batch_refused", "macro_observations"),
        ("batch_refused", "sources"),
    ]
    assert sorted(f.detail for f in res.findings) == sorted(
        f"batch {b}: contract_not_approved" for b in landed.batches
    )
    # a refused batch is never silenced by an earlier report: it degrades the day every time
    assert verdict([res], [], {(f.code, f.provider_key, f.detail) for f in res.findings}) == (
        "degraded"
    )


def test_publish_store_names_every_batch_left_in_error(monkeypatch, tmp_path):
    # open-data-store 0.5 leaves a batch of an unknown contract in landing/, under ``errors``
    import macro_data.pipeline as pipeline

    class Rep:
        exit_code = 1
        fatal = None
        quarantined = ()
        errors = [
            {"batch_id": "b1", "error": "unknown_contract:macro_x_v1 (no installed package)"},
            {"batch_id": "b2", "error": "cannot open postgres:password=hunter2secret"},
        ]

    monkeypatch.setattr(pipeline, "publish_pending", lambda *a, **k: Rep())
    cfg = StoreConfig(
        data_root=tmp_path / "store", catalog="postgres:dbname=x password=hunter2secret"
    )
    res = pipeline.publish_store(cfg, "p", backup_dir=None)
    assert res.status == "error" and res.counts == {"exit_code": 1}
    assert [(f.code, f.provider_key) for f in res.findings] == [
        ("batch_error", "b1"),
        ("batch_error", "b2"),
    ]
    assert res.findings[0].detail == "unknown_contract:macro_x_v1 (no installed package)"
    assert "hunter2secret" not in res.findings[1].detail


def test_publish_store_refused_batch_without_a_readable_manifest(monkeypatch, tmp_path):
    import macro_data.pipeline as pipeline

    rep = PublishReport(run_id="p", started_at="2026-12-21T20:55:28+00:00")
    rep.quarantined = [
        {"batch_id": "0" * 32, "contract": None, "reasons": ["manifest_invalid"]},
        {
            "batch_id": "1" * 32,
            "contract": "macro_releases",
            "reasons": ["conflicting_republish:35", "x"],
        },
    ]
    monkeypatch.setattr(pipeline, "publish_pending", lambda *a, **k: rep)
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    res = pipeline.publish_store(cfg, "p", backup_dir=None)
    assert res.status == "degraded"
    assert [(f.provider_key, f.detail) for f in res.findings] == [
        ("unknown contract", f"batch {'0' * 32}: manifest_invalid"),
        ("macro_releases", f"batch {'1' * 32}: conflicting_republish:35; x"),
    ]


# --- the daily fetch asks only for what is new ----------------------------------------------------


def _days_later(days):
    return datetime.now(UTC) + timedelta(days=days)


def _new(archive, *, now, calls=None, obs=None, **kw):
    from macro_data.pipeline import fetch_new_vintages

    return fetch_new_vintages(adapter(calls=calls, obs=obs), KEYS, archive, now=now, **kw)


def test_a_series_without_a_new_vintage_is_not_fetched_again(archive):
    first = _new(archive, now=_days_later(0))
    assert first.counts == {"fetched": 8, "unchanged": 0}  # nothing archived yet: everything
    files = len(list(archive.root.rglob("*")))
    calls = []
    again = _new(archive, now=_days_later(1), calls=calls)
    assert again.status == "ok" and again.counts == {"fetched": 0, "unchanged": 4}
    assert calls == list(KEYS)  # one small request per series
    assert len(list(archive.root.rglob("*"))) == files


def test_a_new_vintage_is_fetched(archive):
    _new(archive, now=_days_later(0))
    more = json.loads(json.dumps(OBS))
    more["observations"].append(dict(more["observations"][-1], realtime_start="2026-12-20"))
    res = _new(archive, now=_days_later(1), obs=more)
    assert res.counts == {"fetched": 8, "unchanged": 0}


def test_a_series_is_fetched_whole_when_the_archive_cannot_stand_for_today(archive):
    _new(archive, now=_days_later(0))
    # FRED may rewrite the past without a new vintage date
    assert _new(archive, now=_days_later(31)).counts["fetched"] == 8
    # a date can be listed before its observations are served
    assert _new(archive, now=_days_later(1), settle_days=100_000).counts["fetched"] == 8


def test_an_unreadable_archived_fetch_does_not_stand_for_today(archive):
    from macro_data.archive import FetchResult

    _new(archive, now=_days_later(0))
    bad = FetchResult(
        "alfred", KEYS[0], "observations", b"<html>", "text/html", _days_later(0), "ok", {}
    )
    archive.put(bad)
    assert _new(archive, now=_days_later(1)).counts == {"fetched": 2, "unchanged": 3}


def test_a_lost_payload_file_is_fetched_again(archive):
    _new(archive, now=_days_later(0))
    for path in (archive.root / "alfred" / KEYS[0] / "observations").glob("*.bin"):
        path.unlink()
    assert _new(archive, now=_days_later(1)).counts == {"fetched": 2, "unchanged": 3}


def test_a_refused_key_stops_the_fetch_of_new_vintages(archive):
    from macro_data.pipeline import fetch_new_vintages

    res = fetch_new_vintages(adapter(fail_on=KEYS[1]), KEYS, archive)
    assert res.status == "error" and [f.code for f in res.findings] == ["fetch_failed"]
    assert res.counts["fetched"] == 2


def test_cli_daily_fetch_skips_and_full_fetch_does_not(archive, monkeypatch):
    from argparse import Namespace

    from macro_data import cli

    seen = []
    monkeypatch.setattr(cli, "_archive", lambda: archive)
    monkeypatch.setattr(cli, "make_adapter", lambda *a: adapter())
    monkeypatch.setattr(
        cli, "fetch_new_vintages", lambda a, keys, ar: seen.append("new") or StepResult("fetch")
    )
    monkeypatch.setattr(
        cli, "fetch", lambda a, reqs, ar, write: seen.append("all") or StepResult("fetch")
    )
    base = dict(source="alfred", write=True, keys=None, series_file=None, kind=None)
    cli.cmd_fetch(Namespace(**base), "r")
    cli.cmd_fetch(Namespace(**base, full=True), "r")
    cli.cmd_fetch(Namespace(**{**base, "keys": ["CPIAUCSL"]}), "r")
    cli.cmd_fetch(Namespace(**{**base, "kind": "meta"}), "r")
    assert seen == ["new", "all", "all", "all"]
