import json
from pathlib import Path

import httpx
import pytest

from macro_data.http import HttpError
from macro_data.standalone import UnknownSeries, resolve

FIX = Path(__file__).parent / "fixtures" / "alfred"


def meta_transport(seen=None):
    base = json.loads((FIX / "series_meta_copyright.json").read_text())

    def handler(req):
        sid = req.url.params["series_id"]
        if seen is not None:
            seen.append(sid)
        doc = json.loads(json.dumps(base))
        doc["seriess"][-1]["id"] = sid
        doc["seriess"][-1]["title"] = f"Title of {sid}"
        return httpx.Response(200, json=doc)

    return httpx.MockTransport(handler)


def failing_transport():
    def handler(req):
        raise AssertionError(f"unexpected HTTP call {req.url}")

    return httpx.MockTransport(handler)


def error_transport(message):
    return httpx.MockTransport(
        lambda req: httpx.Response(400, json={"error_code": 400, "error_message": message})
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "dummy")
    monkeypatch.delenv("MACRO_DATA_USER_CATALOG", raising=False)


def test_resolve_series_id():
    assert resolve("us_cpi_sa_index", transport=failing_transport()).series_id == "us_cpi_sa_index"


def test_resolve_fred_key_of_curated():
    e = resolve("cpiaucsl", transport=failing_transport())
    assert e.series_id == "us_cpi_sa_index" and e.release_id == "bls.cpi"


def test_resolve_adhoc():
    e = resolve("T10YIE", transport=meta_transport())
    assert e.series_id == "xx_fred_t10yie" and e.title == "Title of T10YIE"


def test_resolve_messy_input():
    seen = []
    e = resolve(" t10Yie ", transport=meta_transport(seen))
    assert e.series_id == "xx_fred_t10yie" and seen == ["T10YIE"]


def test_resolve_unknown_code():
    with pytest.raises(UnknownSeries, match="unknown_fred_series"):
        resolve("NOPE", transport=error_transport("Bad Request.  The series does not exist."))


def test_resolve_bad_key():
    msg = "Bad Request.  The value for variable api_key is not registered."
    with pytest.raises(HttpError) as exc:
        resolve("T10YIE", transport=error_transport(msg))
    assert not isinstance(exc.value, UnknownSeries)
    assert "not registered" in exc.value.detail


def test_resolve_no_fetch_meta():
    with pytest.raises(UnknownSeries):
        resolve("T10YIE", fetch_meta=False)


def test_resolve_user_catalog_entry(tmp_path, monkeypatch):
    from datetime import date

    from macro_data.catalog.user import append_user

    e = resolve("T10YIE", transport=meta_transport())
    path = tmp_path / "u.toml"
    append_user(path, e, added=date(2026, 12, 21), fred_title=e.title)
    monkeypatch.setenv("MACRO_DATA_USER_CATALOG", str(path))
    assert resolve("t10yie", transport=failing_transport()) == e
    assert resolve("xx_fred_t10yie", transport=failing_transport()) == e


def test_resolve_fredmd_id_needs_archive(tmp_path):
    from datetime import UTC, datetime

    from macro_data.archive import FetchResult, RawArchive
    from macro_data.pipeline import full_catalog

    archive = RawArchive(tmp_path / "a")
    archive.put(
        FetchResult(
            source_code="fredmd",
            request_key="2026-11-qd.csv",
            kind="vintage",
            payload=(Path(__file__).parent / "fixtures" / "fredmd" / "2026-11-qd.csv").read_bytes(),
            content_type="text/csv",
            fetched_at=datetime(2026, 12, 18, tzinfo=UTC),
            status="ok",
        )
    )
    with pytest.raises(UnknownSeries):
        resolve("us_fredqd_gdpc1", fetch_meta=False)
    e = resolve("us_fredqd_gdpc1", catalog=full_catalog(archive), fetch_meta=False)
    assert e.series_id == "us_fredqd_gdpc1"
