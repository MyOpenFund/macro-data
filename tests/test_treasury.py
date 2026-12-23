from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from macro_data.adapters.base import FetchRequest, ParseError
from macro_data.adapters.treasury import TreasuryAdapter, tenor_label, tenor_months
from macro_data.archive import FetchResult

FIX = Path(__file__).parent / "fixtures" / "treasury"
A = TreasuryAdapter()


def result(name, kind="par", payload=None, key=None):
    return FetchResult(
        source_code="treasury",
        request_key=key or f"{kind}:2025",
        kind=kind,
        payload=payload if payload is not None else (FIX / name).read_bytes(),
        content_type="application/xml",
        fetched_at=datetime(2026, 12, 20, tzinfo=UTC),
        status="ok",
    )


def test_treasury_par_parse():
    rows = A.parse(result("par_2025.xml")).to_pylist()
    day = [r for r in rows if r["period_start"] == date(2025, 1, 2)]
    by_key = {r["provider_key"]: r for r in day}
    assert by_key["par:10y"]["value"] == 4.57 and by_key["par:1m"]["value"] == 4.45
    assert (
        by_key["par:10y"]["tenor_months"] == 120 and by_key["par:10y"]["curve_id"] == "us_ust_par"
    )
    assert "par:30y" in by_key and not any("DISPLAY" in k for k in by_key)
    assert by_key["par:10y"]["observed_at"] == datetime(2025, 1, 2, 20, 30, tzinfo=UTC)


def test_real_curve():
    rows = A.parse(result("real_2025.xml", kind="real")).to_pylist()
    keys = sorted({r["provider_key"] for r in rows})
    assert keys == ["real:10y", "real:20y", "real:30y", "real:5y", "real:7y"]
    assert all(r["curve_id"] == "us_ust_real" for r in rows)


def test_real_curve_entry_with_a_record_id():
    # from 11 June 2025 the official real-yield entries carry a record id, which is no tenor
    rows = A.parse(result("real_2025_june.xml", kind="real")).to_pylist()
    days = {r["period"]: {} for r in rows}
    for r in rows:
        days[r["period"]][r["provider_key"]] = r["value"]
    keys = ["real:10y", "real:20y", "real:30y", "real:5y", "real:7y"]
    assert {d: sorted(v) for d, v in days.items()} == {"2025-06-10": keys, "2025-06-11": keys}
    assert days["2025-06-11"]["real:5y"] == 1.72


def test_missing_tenor_is_absent_not_zero():
    rows = A.parse(result("par_1990.xml", key="par:1990")).to_pylist()
    keys = {r["provider_key"] for r in rows}
    assert "par:1m" not in keys and "par:20y" not in keys  # no 1-month bill or 20y in 1990
    assert all(r["value"] != 0 for r in rows)


def test_tenors():
    assert tenor_months("BC_1_5MONTH", "BC_") == 1.5 and tenor_label(1.5) == "1_5m"
    assert tenor_months("TC_30YEAR", "TC_") == 360 and tenor_label(360) == "30y"


@pytest.mark.parametrize(
    "payload",
    [
        b"<html>maintenance</html>",
        b"not xml at all",
        (FIX / "par_2025.xml").read_bytes().replace(b"BC_10YEAR", b"BC_10YR"),
        (FIX / "par_2025.xml").read_bytes().replace(b"NEW_DATE", b"RECORD_DATE"),
        (FIX / "par_2025.xml").read_bytes().replace(b">4.57<", b">n/a<"),
    ],
)
def test_treasury_unexpected_layout_raises(payload):
    with pytest.raises(ParseError):
        A.parse(result("x", payload=payload))


def test_years_before_a_curve_exists_are_not_requested():
    # the real curve starts in 2003 and the site answers 404 before: a 1990-2026 load asks
    # both curves for the same years, and one 404 stops the source
    asked = []

    class Http:
        def get(self, url, params):
            asked.append((params["data"], params["field_tdr_date_value"]))
            return httpx.Response(200, content=b"<feed/>")

    adapter = TreasuryAdapter(client=Http())
    years = ("1990", "2002", "2003")
    par = [r.request_key for r in adapter.fetch(FetchRequest("par", years))]
    real = [r.request_key for r in adapter.fetch(FetchRequest("real", years))]
    assert par == ["par:1990", "par:2002", "par:2003"]
    assert real == ["real:2003"]
    assert [y for d, y in asked if "real" in d] == ["2003"]
