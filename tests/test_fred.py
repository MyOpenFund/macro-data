import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from macro_data.adapters.base import FetchRequest, MissingKeyError, ParseError
from macro_data.adapters.fred import FredAdapter
from macro_data.archive import FetchResult
from macro_data.http import RateLimitedClient

FIX = Path(__file__).parent / "fixtures" / "alfred"


def result(name_or_bytes, kind="observations", key="CPILFESL"):
    payload = (
        name_or_bytes if isinstance(name_or_bytes, bytes) else (FIX / name_or_bytes).read_bytes()
    )
    return FetchResult(
        source_code="alfred",
        request_key=key,
        kind=kind,
        payload=payload,
        content_type="application/json",
        fetched_at=datetime(2026, 12, 18, tzinfo=UTC),
        status="ok",
    )


ADAPTER = FredAdapter(api_key="dummy", frequency={"CPILFESL": "M"})


def test_parse_observations_vintages():
    t = ADAPTER.parse(result("cpilfesl_observations.json")).to_pylist()
    sep = [r for r in t if r["period"] == "2008-09"]
    assert [r["vintage_day"] for r in sep] == [
        date(2008, 10, 16),
        date(2009, 2, 20),
        date(2013, 2, 21),
    ]
    assert [r["value"] for r in sep] == [216.995, 217.021, 216.951]
    assert sep[0]["vintage_end"] == date(2009, 2, 19) and sep[-1]["vintage_end"] is None
    assert all(r["period_start"] == date(2008, 9, 1) for r in sep)


def test_dot_value_withdrawn():
    t = ADAPTER.parse(result("cpilfesl_observations.json")).to_pylist()
    oct_ = [r for r in t if r["period"] == "2008-10"]
    assert oct_[0]["value"] is None and oct_[0]["status"] == "withdrawn"


def test_copyright_note_restricted():
    t = ADAPTER.parse(result("series_meta_copyright.json", kind="meta")).to_pylist()
    assert t[0]["redistribution"] == "restricted" and t[0]["frequency"] == "M"
    doc = json.loads((FIX / "series_meta_copyright.json").read_text())
    doc["seriess"][0]["notes"] = "Not copyrighted; uncopyrighted source."
    t = ADAPTER.parse(result(json.dumps(doc).encode(), kind="meta")).to_pylist()
    assert t[0]["redistribution"] == "open"


def test_missing_key_message(monkeypatch):
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    with pytest.raises(MissingKeyError, match="FRED_API_KEY.*api_key.html"):
        list(FredAdapter().fetch(FetchRequest("meta", ("CPILFESL",))))


@pytest.mark.parametrize(
    "payload",
    [
        b"<html>maintenance</html>",
        b'{"observation": []}',
        b'{"observations": [{"date": "2008-09-01", "val": "1"}]}',
        b'{"observations": [{"date": "2008-09-01", "value": "n/a",'
        b' "realtime_start": "2008-10-16"}]}',
        b'{"observations": [{"date": "09/2008", "value": "1", "realtime_start": "2008-10-16"}]}',
    ],
)
def test_fred_unexpected_layout_raises(payload):
    with pytest.raises(ParseError):
        ADAPTER.parse(result(payload))


def test_unknown_frequency_raises():
    with pytest.raises(ParseError):
        FredAdapter(api_key="k").parse(result("cpilfesl_observations.json"))


def test_fetch_pages_and_redacts_key(monkeypatch):
    monkeypatch.setattr("macro_data.adapters.fred.PAGE_LIMIT", 2)
    offsets = []

    def handler(req):
        assert req.url.params["api_key"] == "secret-key"
        offsets.append(req.url.params["offset"])
        return httpx.Response(200, json={"count": 5, "observations": []})

    cl = RateLimitedClient(
        "alfred", rate_per_min=6000, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    pages = list(FredAdapter("secret-key", cl).fetch(FetchRequest("observations", ("X",))))
    assert offsets == ["0", "2", "4"]
    assert [p.request["page"] for p in pages] == ["0", "1", "2"]
    assert {p.request["pages"] for p in pages} == {"3"}
    assert len({p.request["fetch_group"] for p in pages}) == 1
    assert all(p.request["api_key"] == "<redacted>" for p in pages)


@pytest.mark.live
def test_live_cpilfesl():
    a = FredAdapter(os.environ["FRED_API_KEY"], frequency={"CPILFESL": "M"})
    pages = list(a.fetch(FetchRequest("observations", ("CPILFESL",))))
    t = a.parse(pages[0]).to_pylist()
    sep = [r for r in t if r["period"] == "2008-09"]
    assert len(sep) >= 2
