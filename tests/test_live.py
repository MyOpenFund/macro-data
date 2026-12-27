"""Live reads refuse what they cannot say truthfully."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from open_data_store.reader import Store
from test_standalone_pull import router, utc

from macro_data import read
from macro_data.live import LiveUnsupported, live_calendar, live_series, live_surprises
from macro_data.standalone import init_local, pull

CAL = Path(__file__).parent / "fixtures" / "calendars"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "dummy-key")
    for n in ("MACRO_DATA_USER_CATALOG", "MACRO_DATA_CONTACT_EMAIL"):
        monkeypatch.delenv(n, raising=False)


def never(req):
    raise AssertionError(f"no request expected: {req.url}")


NEVER = httpx.MockTransport(never)


def test_a_past_as_of_reads_the_vintage_of_that_day():
    got = live_series("CPILFESL", as_of=utc(2009, 3, 1), transport=router())
    assert got.status == "ok"
    rows = {r["period"]: r["value"] for r in got.table.to_pylist()}
    assert rows["2008-09"] == 217.021
    assert all(t <= utc(2009, 3, 1) for t in got.table["known_at"].to_pylist())


def test_a_future_as_of_reads_as_now():
    later = datetime.now(UTC) + timedelta(days=400)
    a = live_series("CPILFESL", as_of=later, transport=router()).table
    assert a.to_pylist() == live_series("CPILFESL", transport=router()).table.to_pylist()


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"code": "us_ust_par_10y"}, "through a store only"),
        ({"code": "us_gdp_real", "as_of": utc(1985, 1, 1)}, "philly_rtdsm"),
        ({"code": "de_bund_yield_10y", "as_of": utc(2020, 1, 1)}, "only today's values"),
        ({"code": "ea_hicp_yoy", "view": "first_release"}, "eurostat_releases"),
        ({"code": "ea_ip_index", "view": "first_release"}, "not known live"),
    ],
)
def test_refused_before_any_request(kw, why):
    with pytest.raises(LiveUnsupported, match=why):
        live_series(kw.pop("code"), **kw, transport=NEVER)


def test_tier_c_is_withheld_and_counted_unless_asked():
    said = live_series("ea_hicp_core_yoy", transport=router())
    codes = [f.code for s in said.steps for f in s.findings]
    assert said.table.num_rows == 0 and "tier_c_withheld" in codes
    asked = live_series("ea_hicp_core_yoy", allow_tier_c=True, transport=router())
    assert set(asked.table["pit_tier"].to_pylist()) == {"C"}
    with pytest.raises(ValueError, match="first_release"):
        live_series("CPILFESL", view="first_release", allow_tier_c=True, transport=NEVER)


def test_surprises_equal_those_of_a_store(tmp_path):
    from macro_data.catalog import load_catalog
    from macro_data.surprises import NAIVE_V2, compute_surprises

    t = router()
    p = init_local(tmp_path / "home")
    pull("CPILFESL", profile=p, write=True, transport=t)
    with Store.open(p.store_config) as store:
        want = compute_surprises(
            store, load_catalog(), series_ids=["us_cpi_core_sa_index"], methods=(NAIVE_V2,)
        ).table
    got = live_surprises("CPILFESL", transport=t).table
    assert got.schema.names == want.schema.names and got.to_pylist() == want.to_pylist()
    past = live_surprises("CPILFESL", as_of=utc(2009, 3, 1), transport=t).table
    assert past.to_pylist() == [r for r in want.to_pylist() if r["known_at"] <= utc(2009, 3, 1)]


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("ea_hicp_yoy", "eurostat_releases"),
        ("ea_ip_index", "not known live"),
        ("us_cpi_nsa_index", "no naive surprise"),
    ],
)
def test_surprises_refused(code, why):
    with pytest.raises(LiveUnsupported, match=why):
        live_surprises(code, transport=NEVER)


def calendars(down=()):
    def answer(req):
        host = req.url.host
        if host in down:
            return httpx.Response(404)
        if "bls.gov" in host:
            return httpx.Response(200, content=(CAL / "bls.ics").read_bytes())
        if "bea.gov" in host:
            return httpx.Response(200, content=(CAL / "bea.ics").read_bytes())
        name = {"2": "economy", "3": "population", "4": "industry"}[req.url.params["theme"]]
        return httpx.Response(200, content=(CAL / f"eurostat_{name}.ics").read_bytes())

    return httpx.MockTransport(answer)


ALWAYS = (date(1990, 1, 1), date(2040, 1, 1))


def test_calendar_says_what_it_covers_and_what_is_missing(monkeypatch):
    got = live_calendar(*ALWAYS, transport=calendars())
    assert got.missing == {"bls_calendar": "no_contact"}
    assert {r["source_code"] for r in got.coverage.to_pylist()} == {
        "bea_calendar",
        "eurostat_calendar",
    }
    assert all(c["captured_at"] for c in got.coverage.to_pylist())
    basis = {(r["source_code"], r["time_basis"]) for r in got.table.to_pylist()}
    assert basis == {("bea_calendar", "calendar"), ("eurostat_calendar", "rule")}
    monkeypatch.setenv("MACRO_DATA_CONTACT_EMAIL", "someone@example.org")
    full = live_calendar(*ALWAYS, transport=calendars(down={"www.bea.gov"}))
    assert full.missing == {"bea_calendar": "unreachable"}
    assert "someone@example.org" not in json.dumps(full.table.to_pylist(), default=str)


def test_calendar_range_and_release_are_kept(monkeypatch):
    monkeypatch.setenv("MACRO_DATA_CONTACT_EMAIL", "someone@example.org")
    cpi = live_calendar(*ALWAYS, release_id="bls.cpi", transport=calendars()).table
    days = cpi["valid_date"].to_pylist()
    assert set(cpi["release_id"].to_pylist()) == {"bls.cpi"} and len(days) > 1
    one = live_calendar(days[0], days[0], release_id="bls.cpi", transport=calendars())
    assert one.table["valid_date"].to_pylist() == [days[0]]
    assert one.table.schema.names == [*read.releases.__globals__["MACRO_RELEASES"].schema.names,
                                      "event_status", "time_basis"]  # fmt: skip
    with pytest.raises(ValueError, match="start"):
        live_calendar(days[1], days[0], transport=NEVER)


@pytest.mark.parametrize("read_live", [live_series, live_surprises])
def test_a_missing_fred_key_is_said_before_any_request(monkeypatch, read_live):
    from macro_data.adapters.base import MissingKeyError

    monkeypatch.delenv("FRED_API_KEY")
    with pytest.raises(MissingKeyError, match="FRED_API_KEY"):
        read_live("CPILFESL", transport=NEVER)


def test_a_source_that_fails_is_an_error_not_an_empty_answer():
    got = live_series("CPILFESL", transport=router(fail_observations=True))
    assert got.status == "error" and got.table.num_rows == 0


def test_a_calendar_whose_titles_changed_is_missing_not_silent():
    def answer(req):
        if "bea.gov" in req.url.host:
            body = (CAL / "bea.ics").read_text().replace("GDP (", "Output (")
            return httpx.Response(200, text=body.replace("Personal Income", "Household Income"))
        return httpx.Response(404)

    got = live_calendar(*ALWAYS, transport=httpx.MockTransport(answer))
    assert got.missing["bea_calendar"] == "no_known_event" and got.coverage.num_rows == 0
