from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data.adapters.fred import FredAdapter
from macro_data.archive import FetchResult, RawArchive
from macro_data.catalog import CatalogEntry, Segment
from macro_data.catalog.user import (
    USER_CATALOG_ENV,
    UserCatalogError,
    adhoc_entry,
    adhoc_series_id,
    append_user,
    check_shadowed,
    load_user,
)
from macro_data.pipeline import catalog_table, full_catalog

FIX = Path(__file__).parent / "fixtures" / "alfred"


def meta_row(**over) -> dict:
    r = FetchResult(
        source_code="alfred",
        request_key="GACDFSA066MSFRBPHI",
        kind="meta",
        payload=(FIX / "series_meta_copyright.json").read_bytes(),
        content_type="application/json",
        fetched_at=datetime(2026, 12, 18, tzinfo=UTC),
        status="ok",
    )
    row = FredAdapter(api_key="dummy").parse(r).to_pylist()[0]
    row.update(over)
    return row


def adhoc(code: str) -> CatalogEntry:
    return adhoc_entry(meta_row(provider_key=code, title=f"title {code}"))


def test_adhoc_id_sanitised():
    assert adhoc_series_id("t10y2y") == "xx_fred_t10y2y"
    assert adhoc_series_id("BAMLH0A0HYM2.X") == "xx_fred_bamlh0a0hym2_x"
    assert adhoc_series_id(" UnRate ") == "xx_fred_unrate"


def test_adhoc_entry_from_meta():
    e = adhoc_entry(meta_row())
    assert e.series_id == "xx_fred_gacdfsa066msfrbphi"
    assert (e.area, e.concept, e.pit_tier) == ("xx", "fred", "A")
    assert e.title.startswith("Current General Activity")
    assert (e.unit, e.frequency, e.seasonal_adjustment) == ("Index", "M", "SA")
    assert [(s.source_code, s.provider_key) for s in e.segments] == [
        ("alfred", "GACDFSA066MSFRBPHI")
    ]
    assert e.segments[0].vintage_from is None and e.segments[0].vintage_to is None
    assert e.release_id is None and e.surprise_methods == () and e.headline_transform is None


def test_adhoc_entry_without_unit():
    assert adhoc_entry(meta_row(unit=None)).unit == "unstated"


def test_adhoc_unmapped_frequency():
    with pytest.raises(UserCatalogError, match="BW"):
        adhoc_entry(meta_row(frequency="BW"))


def test_append_idempotent_and_preserves_bytes(tmp_path):
    path = tmp_path / "user_catalog.toml"
    original = b"# my catalogue\n"
    path.write_bytes(original)
    a, b = adhoc("AAA"), adhoc("BBB")
    assert append_user(path, a, added=date(2026, 12, 21), fred_title="title AAA") is True
    assert append_user(path, b, added=date(2026, 12, 21), fred_title="title BBB") is True
    assert append_user(path, a, added=date(2026, 12, 22), fred_title="title AAA") is False
    assert path.read_bytes().startswith(original)
    assert b"# added 2026-12-21 from FRED: title AAA" in path.read_bytes()
    assert [e.series_id for e in load_user(path)] == ["xx_fred_aaa", "xx_fred_bbb"]
    assert load_user(path)[0] == a


def test_append_creates_file(tmp_path):
    path = tmp_path / "new.toml"
    assert append_user(path, adhoc("AAA"), added=date(2026, 12, 21), fred_title='a "q" b')
    assert [e.title for e in load_user(path)] == ["title AAA"]


def test_missing_user_file_is_empty(tmp_path):
    assert load_user(tmp_path / "absent.toml") == []


def test_malformed_user_file(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text('[[series]]\nseries_id = "xx_fred_a"\n')
    with pytest.raises(UserCatalogError, match=str(path)):
        load_user(path)
    path.write_text("not = = toml")
    with pytest.raises(UserCatalogError, match=str(path)):
        load_user(path)


def test_shadowed_user_entry_is_error():
    base = list(full_catalog(None, user_paths=[]).entries.values())
    user = [adhoc("CPIAUCSL")]
    with pytest.raises(UserCatalogError, match="us_cpi_sa_index") as exc:
        check_shadowed(base, user, source=Path("u.toml"))
    assert "user_entry_shadowed" in str(exc.value)
    assert "fresh local home" in str(exc.value)


def test_shadowed_by_series_id_is_error():
    base = list(full_catalog(None, user_paths=[]).entries.values())
    e = adhoc("ZZZ")
    clash = CatalogEntry(
        **{
            **e.__dict__,
            "series_id": "us_cpi_sa_index",
            "segments": (Segment("alfred", "ZZZ", None, None),),
        }
    )
    with pytest.raises(UserCatalogError, match="us_cpi_sa_index"):
        check_shadowed(base, [clash], source=Path("u.toml"))


def test_full_catalog_reads_env(tmp_path, monkeypatch):
    path = tmp_path / "u.toml"
    append_user(path, adhoc("AAA"), added=date(2026, 12, 21), fred_title="t")
    monkeypatch.setenv(USER_CATALOG_ENV, str(path))
    assert "xx_fred_aaa" in full_catalog(None).entries
    monkeypatch.delenv(USER_CATALOG_ENV)
    assert "xx_fred_aaa" not in full_catalog(None).entries


def test_full_catalog_shadow_raises(tmp_path):
    path = tmp_path / "u.toml"
    append_user(path, adhoc("CPIAUCSL"), added=date(2026, 12, 21), fred_title="t")
    with pytest.raises(UserCatalogError):
        full_catalog(None, user_paths=[path])


def test_catalog_sync_adds_user_rows(tmp_path):
    path = tmp_path / "u.toml"
    append_user(path, adhoc("AAA"), added=date(2026, 12, 21), fred_title="t")
    archive = RawArchive(tmp_path / "a")
    now = datetime(2026, 12, 21, tzinfo=UTC)
    base = catalog_table(archive, full_catalog(archive, user_paths=[]), now=now)
    with_user = catalog_table(archive, full_catalog(archive, user_paths=[path]), now=now)
    assert with_user.num_rows == base.num_rows + 1
    row = [r for r in with_user.to_pylist() if r["series_id"] == "xx_fred_aaa"][0]
    assert (row["source_code"], row["provider_key"], row["area"]) == ("alfred", "AAA", "xx")


def test_cli_shadowed_exit_1(tmp_path, monkeypatch, capsys):
    from macro_data.cli import main

    path = tmp_path / "u.toml"
    append_user(path, adhoc("CPIAUCSL"), added=date(2026, 12, 21), fred_title="t")
    monkeypatch.setenv(USER_CATALOG_ENV, str(path))
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    monkeypatch.setenv("MACRO_DATA_LANDING", str(tmp_path / "landing"))
    assert main(["catalog", "sync"]) == 1
    err = capsys.readouterr().err
    assert "user_entry_shadowed" in err and "us_cpi_sa_index" in err
