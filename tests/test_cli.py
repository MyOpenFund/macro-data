import json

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
