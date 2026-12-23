import json

import pyarrow as pa
import pytest

from macro_data.cli import main


def test_usage_error_exit_codes(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MACRO_DATA_ARCHIVE", raising=False)
    assert main(["build", "--source", "alfred"]) == 1
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    assert main(["build", "--source", "nope"]) == 1
    with pytest.raises(SystemExit) as exc:
        main(["frobnicate"])
    assert exc.value.code == 2


def test_adapter_allow_list(monkeypatch, tmp_path):
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "fredmd")
    assert main(["report", "--source", "alfred"]) == 1


def test_exit_codes_and_report_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.setenv("MACRO_DATA_REPORTS", str(tmp_path / "r"))
    monkeypatch.delenv("MACRO_DATA_ADAPTERS", raising=False)
    assert main(["report", "--source", "alfred"]) == 0  # empty archive: nothing to build
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok" and out["steps"][0]["step"] == "build"
    assert len(list((tmp_path / "r").glob("*.json"))) == 1
    monkeypatch.setenv("MACRO_DATA_LANDING", str(tmp_path / "landing"))
    assert main(["build", "--source", "alfred"]) == 0
    assert not (tmp_path / "landing").exists()  # dry run


def test_fetch_without_key_is_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.delenv("MACRO_DATA_ADAPTERS", raising=False)
    assert main(["fetch", "--source", "alfred", "--keys", "CPILFESL", "--write"]) == 1
    assert "FRED_API_KEY" in capsys.readouterr().out


def test_every_source_has_a_dry_run(monkeypatch, tmp_path, capsys):
    from macro_data.cli import SOURCES_WITH_ADAPTER

    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.setenv("MACRO_DATA_LANDING", str(tmp_path / "landing"))
    monkeypatch.delenv("MACRO_DATA_ADAPTERS", raising=False)
    for source in SOURCES_WITH_ADAPTER:
        if source == "fredmd":
            continue  # its dry run lists the index page over the network
        assert main(["fetch", "--source", source]) == 0, source
        assert main(["build", "--source", source]) == 0, source
    assert not (tmp_path / "landing").exists()


def test_fetch_defaults_reach_the_provider():
    import argparse

    from macro_data.catalog import load_catalog
    from macro_data.cli import DEFAULT_FETCH, _years

    cat = load_catalog()
    args = argparse.Namespace(keys=None)
    for source in ("bls_calendar", "bea_calendar", "eurostat_calendar", "ecb", "philly_spf"):
        assert all(r.keys for r in DEFAULT_FETCH[source](args, cat)), source
    years = _years(args)
    assert len(years) == 2 and int(years[1]) == int(years[0]) + 1


def _daily_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.setenv("MACRO_DATA_LANDING", str(tmp_path / "landing"))
    monkeypatch.setenv("MACRO_DATA_REPORTS", str(tmp_path / "r"))
    monkeypatch.setenv("OPEN_DATA_STORE_DATA_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("OPEN_DATA_STORE_CATALOG", str(tmp_path / "store.ducklake"))
    monkeypatch.delenv("NTFY_URL", raising=False)


def test_daily_wiring(monkeypatch, tmp_path, capsys):
    from macro_data import cli
    from macro_data.pipeline import StepResult

    _daily_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "bls_calendar,alfred")
    monkeypatch.delenv("MACRO_DATA_CONTACT_EMAIL", raising=False)
    calls = []
    monkeypatch.setattr(
        cli, "cmd_catalog_sync", lambda a, r: calls.append(("catalog", a.if_changed)) or []
    )
    monkeypatch.setattr(cli, "cmd_fetch", lambda a, r: calls.append(("fetch", a.source)) or [])
    monkeypatch.setattr(cli, "cmd_build", lambda a, r: [StepResult("build")])
    monkeypatch.setattr(
        cli,
        "cmd_publish",
        lambda a, r: calls.append(("publish", a.skip_backup)) or [StepResult("publish store")],
    )
    monkeypatch.setattr(cli, "cmd_surprises", lambda a, r: [StepResult("surprises")])
    main(["daily", "--write"])
    assert calls == [
        ("fetch", "alfred"),  # bls_calendar skipped: no contact
        ("catalog", True),  # after the fetches (new FRED metadata), before the publish
        ("publish", False),
        ("publish", True),  # one pg_dump per run
    ]
    out = json.loads(capsys.readouterr().out)
    skipped = [s for s in out["steps"] if s["step"] == "bls_calendar"]
    assert skipped[0]["findings"][0]["code"] == "skipped"


def test_daily_uses_the_exemptions_of_the_catalogue(monkeypatch, tmp_path, capsys):
    import dataclasses
    from datetime import date

    from macro_data import catalog, daily

    _daily_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "")
    got = {}

    def spy(now, **kw):
        got.update(kw)
        return daily.DailyReport(started_at=now)

    monkeypatch.setattr(daily, "run_daily", spy)
    packaged = catalog.load_catalog()
    ex = catalog.ReleaseCheckExemption(date(2028, 1, 1), "late source")
    entry = dataclasses.replace(packaged.entries["ea_esi"], release_check_exemption=ex)
    others = [e for s, e in packaged.entries.items() if s != "ea_esi"]
    exempt = catalog.Catalog([*others, entry])
    monkeypatch.setattr(catalog, "load_catalog", lambda *a, **k: exempt)
    main(["daily"])
    assert got["exemption"]("ea_esi") is ex
    assert got["exemption"]("ea_hicp_yoy") is None and got["exemption"]("not_catalogued") is None
    capsys.readouterr()


def test_daily_names_the_series_of_a_release_from_the_catalogue(monkeypatch, tmp_path, capsys):
    from macro_data import daily

    _daily_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "")
    got = {}

    class FakeStore:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def is_published(self, name):
            return True

        def read_asof(self, name):
            return pa.table({"release_id": ["bls.employment_situation", "bls.unknown"]})

    monkeypatch.setattr("open_data_store.reader.Store.open", lambda cfg: FakeStore())
    monkeypatch.setattr(
        daily,
        "run_daily",
        lambda now, **kw: got.update(kw) or daily.DailyReport(started_at=now),
    )
    main(["daily"])
    known, unknown = got["releases"]()
    assert "us_payrolls" in known["series_ids"].split(",") and unknown["series_ids"] == ""
    capsys.readouterr()


def test_daily_check(monkeypatch, tmp_path, capsys):
    _daily_env(monkeypatch, tmp_path)
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.setenv("MACRO_DATA_BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("PATH", str(tmp_path))  # no pg_dump
    assert main(["daily", "--check"]) == 1
    out = json.loads(capsys.readouterr().out)
    failed = {f["provider_key"] for f in out["steps"][0]["findings"] if f["code"] == "check_failed"}
    assert failed == {"FRED_API_KEY", "pg_dump"}
    monkeypatch.setenv("FRED_API_KEY", "x")
    monkeypatch.delenv("MACRO_DATA_BACKUP_DIR")
    assert main(["daily", "--check"]) == 0


def test_catalog_rows_equal():
    from datetime import date

    from macro_data.cli import catalog_rows_equal

    row = {"series_id": "a", "valid_date": date(2026, 1, 1), "known_at": 1, "title": "A"}
    stored = [dict(row), dict(row, valid_date=date(2025, 1, 1), title="old")]
    assert catalog_rows_equal([dict(row, valid_date=date(2026, 12, 20), known_at=2)], stored)
    assert not catalog_rows_equal([dict(row, title="B")], stored)
    assert not catalog_rows_equal([row], [])


def test_daily_failed_dump_never_publishes_without_one(monkeypatch, tmp_path, capsys):
    from macro_data import cli
    from macro_data.build import Finding
    from macro_data.pipeline import StepResult

    _daily_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "alfred")
    skips = []

    def publish(a, r):
        skips.append(a.skip_backup)
        return [
            StepResult(
                "publish store", "error", findings=[Finding("backup_failed", "pg_dump", "x")]
            )
        ]

    monkeypatch.setattr(cli, "cmd_catalog_sync", lambda a, r: [])
    monkeypatch.setattr(cli, "cmd_fetch", lambda a, r: [])
    monkeypatch.setattr(cli, "cmd_build", lambda a, r: [])
    monkeypatch.setattr(cli, "cmd_publish", publish)
    monkeypatch.setattr(cli, "cmd_surprises", lambda a, r: [StepResult("surprises")])
    assert main(["daily", "--write"]) == 1
    assert skips == [False, False]  # the second publish dumps again (and so publishes nothing)


def test_daily_dry_run_anchors_nothing(monkeypatch, tmp_path, capsys):
    from macro_data import cli
    from macro_data.pipeline import StepResult

    _daily_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACRO_DATA_ADAPTERS", "alfred")
    for name in ("cmd_catalog_sync", "cmd_fetch", "cmd_build", "cmd_surprises"):
        monkeypatch.setattr(cli, name, lambda a, r: [])
    monkeypatch.setattr(cli, "cmd_publish", lambda a, r: [StepResult("publish store")])
    main(["daily"])
    (report,) = (tmp_path / "r").glob("daily-*.json")
    assert json.loads(report.read_text())["recorded"] is False


def test_daily_check_refuses_a_catalogue_pg_dump_cannot_read(monkeypatch, tmp_path, capsys):
    _daily_env(monkeypatch, tmp_path)  # a DuckDB file catalogue
    monkeypatch.setenv("FRED_API_KEY", "x")
    monkeypatch.setenv("MACRO_DATA_BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/pg_dump")
    assert main(["daily", "--check"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert any(
        f["code"] == "check_failed" and f["provider_key"] == "pg_dump"
        for f in out["steps"][0]["findings"]
    )
