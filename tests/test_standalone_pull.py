import json
import os
import tempfile
from datetime import UTC, date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fred_mock import is_vintagedates, vintagedates
from open_data_store.reader import Store

from macro_data import read
from macro_data.catalog.user import load_user
from macro_data.standalone import LocalProfile, PullResult, init_local, pull

FIX = Path(__file__).parent / "fixtures"
OBS = (FIX / "alfred" / "cpilfesl_observations.json").read_bytes()
META = json.loads((FIX / "alfred" / "series_meta_copyright.json").read_text())
EUROSTAT = (FIX / "sdmx" / "eurostat_hicp.csv").read_bytes()
RTD = (FIX / "sdmx" / "rtd_hicp_history.csv").read_bytes()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def router(seen=None, *, eurostat=EUROSTAT, fail_observations=False):
    def handler(req):
        if seen is not None:
            seen.append(str(req.url))
        path = req.url.path
        if is_vintagedates(req):
            return vintagedates(OBS)
        if path.endswith("/series/observations"):
            if fail_observations:
                raise httpx.ConnectError("down", request=req)
            return httpx.Response(200, content=OBS)
        if path.endswith("/series"):
            doc = json.loads(json.dumps(META))
            sid = req.url.params["series_id"]
            doc["seriess"][-1].update(id=sid, title=f"Title of {sid}")
            return httpx.Response(200, json=doc)
        if "/eurostat/" in path:
            return httpx.Response(200, content=eurostat)
        if "ecb.europa.eu" in req.url.host:
            return httpx.Response(200, content=RTD)
        raise AssertionError(f"unexpected {req.url}")

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "dummy-key")
    for n in (
        "MACRO_DATA_USER_CATALOG",
        "MACRO_DATA_BACKUP_DIR",
        "MACRO_DATA_REPORTS",
        "MACRO_DATA_ADAPTERS",
    ):
        monkeypatch.delenv(n, raising=False)


def codes(res: PullResult) -> list[str]:
    return [f.code for s in res.steps for f in s.findings]


@pytest.mark.slow
def test_pull_no_store_asof():
    res = pull("CPILFESL", as_of=utc(2009, 3, 1), transport=router())
    assert res.status == "ok", [s.to_dict() for s in res.steps]
    assert res.series_id == "us_cpi_core_sa_index"
    rows = {r["period"]: r for r in res.table.to_pylist()}
    assert rows["2008-09"]["value"] == 217.021  # the vintage of 2009-02-20, not 2013's
    assert set(res.table.column_names) >= {"period", "value", "known_at", "pit_tier"}


@pytest.mark.slow
def test_pull_no_store_matches_store_read(tmp_path):
    p = init_local(tmp_path / "home")
    t = router()
    stored = pull("CPILFESL", as_of=utc(2009, 3, 1), profile=p, write=True, transport=t)
    with Store.open(p.store_config) as store:
        direct = read.series_asof(store, "us_cpi_core_sa_index", utc(2009, 3, 1))
    live = pull("CPILFESL", as_of=utc(2009, 3, 1), transport=t)
    assert live.table.to_pylist() == direct.to_pylist() == stored.table.to_pylist()


@pytest.mark.slow
def test_pull_adhoc_known_at_end_of_day_chicago():
    res = pull("T10YIE", transport=router())
    assert res.series_id == "xx_fred_t10yie" and res.status == "ok"
    chicago = ZoneInfo("America/Chicago")
    for r in res.table.to_pylist():
        local = r["known_at"].astimezone(chicago)
        assert local.time() == time(23, 59, 59) and r["known_at_basis"] == "date_end_of_day"


@pytest.mark.slow
def test_pull_curated_by_id_and_by_key_identical():
    a = pull("us_cpi_core_sa_index", transport=router()).table.to_pylist()
    b = pull("cpilfesl", transport=router()).table.to_pylist()
    assert a == b and {r["known_at_basis"] for r in a} == {"release_rule"}


@pytest.mark.slow
def test_pull_views():
    t = router()
    first = pull("CPILFESL", view="first_release", transport=t).table.to_pylist()
    periods = [r["period"] for r in first]
    assert len(periods) == len(set(periods))
    sep = [r for r in first if r["period"] == "2008-09"][0]
    assert sep["value"] == 216.995
    vm = pull(
        "CPILFESL", view="vintages", vintages=(date(2008, 10, 1), date(2013, 12, 31)), transport=t
    ).table
    assert vm.column_names[0] == "period" and len(vm.column_names) > 1
    with pytest.raises(ValueError, match="vintages"):
        pull("CPILFESL", view="vintages", transport=t)
    with pytest.raises(ValueError, match="view"):
        pull("CPILFESL", view="nope", transport=t)


@pytest.mark.slow
def test_pull_asof_before_first_vintage_empty():
    res = pull("CPILFESL", as_of=utc(1990, 1, 1), transport=router())
    assert res.status == "ok" and res.table.num_rows == 0


def _snapshot(*dirs: Path) -> dict:
    out = {}
    for d in dirs:
        for root, _dirs, files in os.walk(d):
            for f in files:
                p = Path(root) / f
                out[str(p)] = p.stat().st_mtime_ns
    return out


@pytest.mark.slow
def test_pull_no_store_writes_nothing_outside_tmp(tmp_path, monkeypatch, private_tmp):
    sentinel = tmp_path / "sentinel"
    for n in ("root", "archive", "home", "cwd"):
        (sentinel / n).mkdir(parents=True)
        (sentinel / n / "keep.txt").write_text(n)
    monkeypatch.setenv("OPEN_DATA_STORE_DATA_ROOT", str(sentinel / "root"))
    monkeypatch.setenv("OPEN_DATA_STORE_CATALOG", str(sentinel / "root" / "c.ducklake"))
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(sentinel / "archive"))
    monkeypatch.setenv("HOME", str(sentinel / "home"))
    monkeypatch.chdir(sentinel / "cwd")
    # DuckDB caches its ducklake extension under HOME/.duckdb once per machine: the one
    # write outside the temporary directory (README), excluded here
    before = {k: v for k, v in _snapshot(sentinel).items() if "/.duckdb/" not in k}
    tmp_before = set(os.listdir(tempfile.gettempdir()))
    res = pull("CPILFESL", transport=router())
    assert res.status == "ok"
    assert {k: v for k, v in _snapshot(sentinel).items() if "/.duckdb/" not in k} == before
    assert set(os.listdir(tempfile.gettempdir())) - tmp_before == set()


@pytest.mark.slow
def test_pull_network_failure_cleans_up(private_tmp):
    tmp_before = set(os.listdir(tempfile.gettempdir()))
    res = pull("CPILFESL", transport=router(fail_observations=True))
    assert res.status == "error" and "fetch_failed" in codes(res)
    assert res.table.num_rows == 0
    assert set(os.listdir(tempfile.gettempdir())) - tmp_before == set()


@pytest.mark.slow
def test_pull_write_two_codes_then_repeat(tmp_path):
    p = init_local(tmp_path / "home")
    t = router()
    for code in ("T10YIE", "T5YIE", "T10YIE"):
        res = pull(code, profile=p, write=True, transport=t)
        assert res.status == "ok", (code, [s.to_dict() for s in res.steps])
    assert [e.series_id for e in load_user(p.user_catalog)] == ["xx_fred_t10yie", "xx_fred_t5yie"]
    with Store.open(p.store_config) as store:
        for sid in ("xx_fred_t10yie", "xx_fred_t5yie"):
            assert read.series_asof(store, sid, datetime.now(UTC)).num_rows > 0


@pytest.mark.slow
def test_pull_write_uses_environment(tmp_path, monkeypatch):
    p = init_local(tmp_path / "home")
    for line in p.env_lines():
        name, value = line.removeprefix("export ").split("=", 1)
        monkeypatch.setenv(name, value.strip("'"))
    assert pull("T10YIE", write=True, transport=router()).status == "ok"
    assert [e.series_id for e in load_user(p.user_catalog)] == ["xx_fred_t10yie"]


def test_pull_write_adhoc_without_user_catalog(tmp_path):
    p = init_local(tmp_path / "home")
    q = LocalProfile(home=p.home, archive=p.archive, store_config=p.store_config, user_catalog=None)
    seen = []
    with pytest.raises(ValueError, match="init --local"):
        pull("T10YIE", profile=q, write=True, transport=router(seen))
    assert not any("observations" in u for u in seen)


def _fake_now(monkeypatch, module, at):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return at if tz is None else at.astimezone(tz)

    monkeypatch.setattr(module, "datetime", Fixed)


@pytest.mark.slow
def test_pull_capture_source_tier_c_then_b(tmp_path, monkeypatch):
    import macro_data.adapters.sdmx as sdmx

    res = pull("ea_ip_index", transport=router())
    assert res.status != "error", [s.to_dict() for s in res.steps]
    assert res.table.num_rows == 0 and "capture_source_tier_c" in codes(res)
    assert "tier_c_withheld" in codes(res)
    lax = pull("ea_ip_index", allow_tier_c=True, transport=router())
    assert lax.table.num_rows > 0 and {r["pit_tier"] for r in lax.table.to_pylist()} == {"C"}
    fetched = min(r["known_at"] for r in lax.table.to_pylist())
    early = pull(
        "ea_ip_index",
        allow_tier_c=True,
        as_of=fetched.replace(year=fetched.year - 1),
        transport=router(),
    )
    # chantier 1 read rule: with allow_tier_c, tier-C history is returned for any as_of,
    # labelled C and warned (not point-in-time)
    assert {r["pit_tier"] for r in early.table.to_pylist()} == {"C"}
    assert "tier_c" in codes(early)

    p = init_local(tmp_path / "home")
    _fake_now(monkeypatch, sdmx, utc(2026, 12, 1, 12))
    pull("ea_ip_index", profile=p, write=True, transport=router())
    newer = EUROSTAT + EUROSTAT.splitlines()[-1].replace(b"2026-12", b"2027-01") + b"\n"
    if newer.count(b"2027-01") == 0:  # the fixture's last period differs: add one after it
        last = EUROSTAT.splitlines()[-1]
        period = last.split(b",")[6]
        newer = EUROSTAT + last.replace(period, b"2030-01") + b"\n"
    _fake_now(monkeypatch, sdmx, utc(2026, 12, 2, 12))
    second = pull(
        "ea_ip_index", profile=p, write=True, allow_tier_c=True, transport=router(eurostat=newer)
    )
    tiers = {r["period"]: r["pit_tier"] for r in second.table.to_pylist()}
    assert "B" in tiers.values() and "C" in tiers.values()
    assert "capture_source_tier_c" not in codes(second)
    assert "tier_c_withheld" not in codes(second)  # returned, so not withheld


@pytest.mark.slow
def test_pull_segment_skipped():
    res = pull("GDPC1", transport=router())
    assert "segment_skipped" in codes(res)
    msg = [f for s in res.steps for f in s.findings if f.code == "segment_skipped"][0]
    assert "philly_rtdsm" in f"{msg.provider_key} {msg.detail}"
    assert pull("GDPC1", as_of=utc(1990, 6, 1), transport=router()).table.num_rows == 0


@pytest.mark.slow
def test_pull_first_release_source_skipped():
    res = pull("ea_hicp_yoy", transport=router())
    assert res.status != "error", [s.to_dict() for s in res.steps]
    assert "first_release_source_skipped" in codes(res)


def test_pull_unsupported_source():
    with pytest.raises(ValueError, match="macro-data fetch"):
        pull(_treasury_id(), transport=router())


def _treasury_id() -> str:
    from macro_data.pipeline import full_catalog

    cat = full_catalog(None, user_paths=[])
    return next(
        e.series_id
        for e in cat.entries.values()
        if {s.source_code for s in e.segments} == {"treasury"}
    )


@pytest.mark.slow
def test_pull_no_key_anywhere(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "sekret-key-123")
    p = init_local(tmp_path / "home")
    res = pull("T10YIE", profile=p, write=True, transport=router())
    assert res.status == "ok"
    for root, _d, files in os.walk(p.home):
        for f in files:
            assert b"sekret-key-123" not in (Path(root) / f).read_bytes(), f
    assert "sekret-key-123" not in json.dumps([s.to_dict() for s in res.steps], default=str)


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    d = tmp_path / "systmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


@pytest.mark.slow
def test_pull_two_sources_publishes_both(private_tmp):
    res = pull("ea_hicp_yoy", as_of=utc(2026, 11, 1), transport=router())
    assert res.status != "error", [s.to_dict() for s in res.steps]
    rows = res.table.to_pylist()
    assert rows and {r["source_code"] for r in rows} == {"ecb_rtd"}
    assert all(r["known_at"] <= utc(2026, 11, 1) for r in rows)
    publish = [s for s in res.steps if s.step == "publish"][0]
    built = sum(s.counts.get("observations", 0) for s in res.steps if s.step.startswith("build"))
    assert sum(v for k, v in publish.counts.items() if "macro_observations" in k) == built


@pytest.mark.slow
def test_pull_no_store_flags_missing_calendar(private_tmp):
    res = pull("CPILFESL", transport=router())
    assert "no_release_calendar" in codes(res) and res.status == "ok"
    assert "no_release_calendar" not in codes(pull("T10YIE", transport=router()))


@pytest.mark.slow
def test_pull_error_table_has_read_columns(private_tmp):
    res = pull("CPILFESL", transport=router(fail_observations=True))
    assert res.status == "error"
    assert {"period", "value", "known_at"} <= set(res.table.column_names)
    vm = pull(
        "CPILFESL",
        view="vintages",
        vintages=(date(2008, 1, 1), date(2009, 1, 1)),
        transport=router(fail_observations=True),
    )
    assert vm.table.column_names == ["period"]


@pytest.mark.slow
def test_pull_write_backup_dir_with_file_catalogue(tmp_path, monkeypatch, private_tmp):
    monkeypatch.setenv("MACRO_DATA_BACKUP_DIR", str(tmp_path / "dumps"))
    p = init_local(tmp_path / "home")
    res = pull("T10YIE", profile=p, write=True, transport=router())
    assert res.status == "ok", [s.to_dict() for s in res.steps]
    assert not (tmp_path / "dumps").exists()


def test_pull_date_as_of_refused(private_tmp):
    with pytest.raises(ValueError, match="as_of"):
        pull("CPILFESL", as_of=date(2020, 1, 1), transport=router())
    with pytest.raises(ValueError, match="as_of"):
        pull("CPILFESL", as_of=datetime(2020, 1, 1), transport=router())


@pytest.mark.slow
def test_pull_build_exception_removes_temp_dir(private_tmp, monkeypatch):
    import macro_data.pipeline as pipeline

    def boom(*a, **k):
        raise RuntimeError("forced")

    monkeypatch.setattr(pipeline, "build_source", boom)
    with pytest.raises(RuntimeError, match="forced"):
        pull("CPILFESL", transport=router())
    assert list(private_tmp.iterdir()) == []


@pytest.mark.slow
def test_pull_no_store_reads_user_catalog_never_writes(tmp_path, monkeypatch, private_tmp):
    from macro_data.catalog.user import append_user
    from macro_data.standalone import resolve

    e = resolve("T10YIE", transport=router())
    path = tmp_path / "u.toml"
    append_user(path, e, added=date(2026, 12, 21), fred_title=e.title)
    before = path.read_bytes()
    monkeypatch.setenv("MACRO_DATA_USER_CATALOG", str(path))
    res = pull("T5YIE", transport=router())
    assert res.status == "ok" and path.read_bytes() == before
    assert pull("xx_fred_t10yie", transport=router()).table.num_rows > 0


@pytest.mark.slow
def test_pull_write_reader_lock_fails_before_fetch(tmp_path, private_tmp):
    import subprocess
    import sys

    p = init_local(tmp_path / "home")
    env = dict(os.environ)
    for line in p.env_lines():
        name, value = line.removeprefix("export ").split("=", 1)
        env[name] = value.strip("'")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\n"
            "from open_data_store.config import StoreConfig\n"
            "from open_data_store.reader import Store\n"
            "with Store.open(StoreConfig.from_env()):\n"
            "    print('held', flush=True); time.sleep(60)\n",
        ],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    seen = []
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(ValueError, match="in use by another process"):
            pull("CPILFESL", profile=p, write=True, transport=router(seen))
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    assert not any("observations" in u for u in seen)
