from pathlib import Path

import pytest
from open_data_store.reader import Store

from macro_data.standalone import LocalProfile, approve_all, init_local

LAYOUT = ("archive", "store", "catalog.ducklake", "user_catalog.toml", "macro-data.env")


@pytest.mark.slow
def test_init_fresh(tmp_path):
    home = tmp_path / "macro"
    p = init_local(home)
    for name in LAYOUT:
        assert (home / name).exists(), name
    assert p.home == home.resolve()
    assert p.archive == home.resolve() / "archive"
    assert p.user_catalog == home.resolve() / "user_catalog.toml"
    assert p.store_config.catalog == str(home.resolve() / "catalog.ducklake")
    assert approve_all(p.store_config) == {"approved": 0, "already_approved": 6}
    with Store.open(p.store_config):
        pass


@pytest.mark.slow
def test_approve_all_counts_fresh_store(tmp_path):
    from open_data_store.config import StoreConfig

    cfg = StoreConfig(data_root=tmp_path / "s", catalog=str(tmp_path / "c.ducklake"))
    assert approve_all(cfg) == {"approved": 6, "already_approved": 0}
    assert approve_all(cfg) == {"approved": 0, "already_approved": 6}


def test_init_rerun_idempotent(tmp_path):
    home = tmp_path / "macro"
    init_local(home)
    (home / "user_catalog.toml").write_text("# mine\n")
    env = (home / "macro-data.env").read_bytes()
    init_local(home)
    assert (home / "user_catalog.toml").read_text() == "# mine\n"
    assert (home / "macro-data.env").read_bytes() == env


def test_init_foreign_files_kept(tmp_path):
    home = tmp_path / "macro"
    home.mkdir()
    (home / "notes.txt").write_text("keep")
    init_local(home)
    assert (home / "notes.txt").read_text() == "keep"


def test_env_file_absolute_no_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "sekret")
    p = init_local(tmp_path / "macro")
    text = (tmp_path / "macro" / "macro-data.env").read_text()
    lines = [x for x in text.splitlines() if x and not x.startswith("#")]
    assert len(lines) == 4 and all(x.startswith("export ") for x in lines)
    for x in lines:
        value = x.split("=", 1)[1].strip("'")
        assert Path(value).is_absolute()
    assert "sekret" not in text
    assert p.env_lines() == lines
    names = {x.split()[1].split("=")[0] for x in lines}
    assert names == {
        "OPEN_DATA_STORE_DATA_ROOT",
        "OPEN_DATA_STORE_CATALOG",
        "MACRO_DATA_ARCHIVE",
        "MACRO_DATA_USER_CATALOG",
    }


def test_profile_from_env(tmp_path, monkeypatch):
    p = init_local(tmp_path / "macro")
    for line in p.env_lines():
        name, value = line.removeprefix("export ").split("=", 1)
        monkeypatch.setenv(name, value.strip("'"))
    q = LocalProfile.from_env()
    assert (q.archive, q.user_catalog, q.store_config.catalog) == (
        p.archive,
        p.user_catalog,
        p.store_config.catalog,
    )


def test_profile_from_env_missing(monkeypatch):
    for n in ("OPEN_DATA_STORE_DATA_ROOT", "OPEN_DATA_STORE_CATALOG", "MACRO_DATA_ARCHIVE"):
        monkeypatch.delenv(n, raising=False)
    with pytest.raises(ValueError, match="MACRO_DATA_ARCHIVE") as exc:
        LocalProfile.from_env()
    assert "init --local" in str(exc.value)


def test_cli_init_local(tmp_path, capsys):
    import json

    from macro_data.cli import main

    assert main(["init", "--local", str(tmp_path / "m")]) == 0
    out, err = capsys.readouterr()
    doc = json.loads(out)
    assert doc["command"] == "init" and doc["steps"][0]["counts"]["approved"] == 6
    assert "source " in err and "macro-data.env" in err


def test_cli_init_requires_local(capsys):
    from macro_data.cli import main

    assert main(["init"]) == 1
