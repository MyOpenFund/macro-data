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
        if req.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json={"count": 1, "vintage_dates": ["2001-01-01"]})
        offsets.append(req.url.params["offset"])
        return httpx.Response(200, json={"count": 5, "observations": []})

    cl = RateLimitedClient(
        "alfred", rate_per_min=6000, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    out = list(FredAdapter("secret-key", cl).fetch(FetchRequest("observations", ("X",))))
    pages = [p for p in out if p.kind == "observations"]
    assert offsets == ["0", "2", "4"]
    assert [p.request["page"] for p in pages] == ["0", "1", "2"]
    assert {p.request["pages"] for p in pages} == {"3"}
    assert len({p.request["fetch_group"] for p in pages}) == 1
    assert all(p.request["api_key"] == "<redacted>" for p in out)


@pytest.mark.live
def test_live_cpilfesl():
    a = FredAdapter(os.environ["FRED_API_KEY"], frequency={"CPILFESL": "M"})
    pages = list(a.fetch(FetchRequest("observations", ("CPILFESL",))))
    t = a.parse(pages[0]).to_pylist()
    sep = [r for r in t if r["period"] == "2008-09"]
    assert len(sep) >= 2


def _dates(n, start=date(2000, 1, 3)):
    from datetime import timedelta

    return [(start + timedelta(days=2 * i)).isoformat() for i in range(n)]


def test_vintage_windows_boundaries():
    from macro_data.adapters.fred import vintage_windows

    dates = [date.fromisoformat(d) for d in _dates(4500)]
    w = vintage_windows(dates, 2000)
    assert len(w) == 3
    assert w[0][0] == "1776-07-04" and w[-1][1] == "9999-12-31"
    assert w[1][0] == dates[2000].isoformat() and w[2][0] == dates[4000].isoformat()
    # window k ends the day before window k+1's first vintage date
    assert w[0][1] == date.fromordinal(dates[2000].toordinal() - 1).isoformat()
    assert w[1][1] == date.fromordinal(dates[4000].toordinal() - 1).isoformat()
    assert vintage_windows(dates[:2000], 2000) == [("1776-07-04", "9999-12-31")]
    assert vintage_windows([], 2000) == [("1776-07-04", "9999-12-31")]


def _windowed_client(n_dates, seen, *, page_limit_obs=None):
    dates = _dates(n_dates)

    def handler(req):
        p = dict(req.url.params)
        seen.append((req.url.path.rsplit("/", 1)[-1], p))
        if req.url.path.endswith("/series/vintagedates"):
            off, lim = int(p.get("offset", "0")), int(p["limit"])
            return httpx.Response(
                200, json={"count": len(dates), "vintage_dates": dates[off : off + lim]}
            )
        return httpx.Response(200, json={"count": 0, "observations": []})

    return RateLimitedClient(
        "alfred", rate_per_min=60000, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )


def test_fetch_windows_requests():
    seen = []
    a = FredAdapter("k", _windowed_client(4500, seen), frequency={"X": "D"})
    out = list(a.fetch(FetchRequest("observations", ("X",))))
    obs = [p for name, p in seen if name == "observations"]
    assert [(p["realtime_start"], p["realtime_end"]) for p in obs] == [
        (r.request["realtime_start"], r.request["realtime_end"])
        for r in out
        if r.kind == "observations"
    ]
    assert len(obs) == 3 and obs[0]["realtime_start"] == "1776-07-04"
    assert obs[-1]["realtime_end"] == "9999-12-31"
    pages = [r for r in out if r.kind == "observations"]
    assert len({r.request["fetch_group"] for r in pages}) == 1
    assert [r.request["window"] for r in pages] == ["0", "1", "2"]
    assert {r.request["windows"] for r in pages} == {"3"}
    assert pages[1].request["window_start"] == obs[1]["realtime_start"]
    assert [r.kind for r in out].count("vintagedates") == 1
    assert all(r.request["api_key"] == "<redacted>" for r in out)


def test_fetch_short_series_single_window():
    seen = []
    a = FredAdapter("k", _windowed_client(1500, seen), frequency={"X": "D"})
    out = list(a.fetch(FetchRequest("observations", ("X",))))
    obs = [p for name, p in seen if name == "observations"]
    assert len(obs) == 1
    assert (obs[0]["realtime_start"], obs[0]["realtime_end"]) == ("1776-07-04", "9999-12-31")
    assert [r.request["windows"] for r in out if r.kind == "observations"] == ["1"]


def test_vintagedates_paged(monkeypatch):
    monkeypatch.setattr("macro_data.adapters.fred.VINTAGEDATES_LIMIT", 10000)
    seen = []
    a = FredAdapter("k", _windowed_client(12000, seen), frequency={"X": "D"})
    out = list(a.fetch(FetchRequest("observations", ("X",))))
    vd = [p for name, p in seen if name == "vintagedates"]
    assert [p.get("offset", "0") for p in vd] == ["0", "10000"]
    from macro_data.adapters.fred import VINTAGES_PER_WINDOW

    windows = -(-12000 // VINTAGES_PER_WINDOW)
    assert len([p for name, p in seen if name == "observations"]) == windows
    assert [r.kind for r in out].count("vintagedates") == 2


def test_complete_needs_every_window():
    from macro_data.build import _complete

    def page(window, windows, page="0", pages="1"):
        req = {"fetch_group": "g", "page": page, "pages": pages}
        if windows is not None:
            req.update(window=str(window), windows=str(windows), window_start="x")
        return FetchResult(
            "alfred",
            "X",
            "observations",
            b"{}",
            "j",
            datetime(2026, 12, 1, tzinfo=UTC),
            "ok",
            request=req,
        )

    assert _complete([page(0, 3), page(1, 3), page(2, 3)])
    assert not _complete([page(0, 3), page(2, 3)])
    assert not _complete([page(0, 2, "0", "2"), page(1, 2)])
    assert _complete([page(0, 2, "0", "2"), page(0, 2, "1", "2"), page(1, 2)])
    assert _complete([page(None, None)])  # an archived fetch from before windows


def test_windows_keep_a_margin_under_fred_limit():
    # FRED counted 2,001 vintage dates in a window its own vintagedates list sized at 2,000
    # (DGS10, live 2026-12-21): windows hold at most VINTAGES_PER_WINDOW < the limit
    from macro_data.adapters.fred import MAX_VINTAGES_PER_REQUEST, VINTAGES_PER_WINDOW

    assert VINTAGES_PER_WINDOW < MAX_VINTAGES_PER_REQUEST
    seen = []
    a = FredAdapter("k", _windowed_client(4000, seen), frequency={"X": "D"})
    list(a.fetch(FetchRequest("observations", ("X",))))
    assert len([p for name, p in seen if name == "observations"]) == 3
