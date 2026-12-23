from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from macro_data.adapters.base import FetchRequest, ParseError
from macro_data.adapters.sdmx import EcbRtdAdapter, SdmxAdapter, period_of
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_observations
from macro_data.catalog import load_catalog
from macro_data.http import RateLimitedClient
from macro_data.read import _first_per_period
from macro_data.timing import load_rules

FIX = Path(__file__).parent / "fixtures" / "sdmx"
CAT = load_catalog()
RULES = load_rules()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def result(source, key, name, kind="data", at=None, payload=None):
    return FetchResult(
        source_code=source,
        request_key=key,
        kind=kind,
        payload=payload if payload is not None else (FIX / name).read_bytes(),
        content_type="text/csv",
        fetched_at=at or utc(2026, 12, 20),
        status="ok",
    )


def test_period_of():
    assert period_of("2026-11") == (date(2026, 11, 1), "2026-11", "M")
    assert period_of("2026-Q3") == (date(2026, 7, 1), "2026Q3", "Q")
    assert period_of("2026-12-18") == (date(2026, 12, 18), "2026-12-18", "D")
    assert period_of("2026") == (date(2026, 1, 1), "2026", "A")
    with pytest.raises(ParseError):
        period_of("Nov 2026")


def test_ecb_hicp_parse():
    t = SdmxAdapter("ecb").parse(result("ecb", "HICP/M.U2.N.000000.4D0.ANR", "ecb_hicp.csv"))
    rows = t.to_pylist()
    assert len(rows) == 3 and all(r["frequency"] == "M" and r["source_code"] == "ecb" for r in rows)
    assert all(r["vintage_day"] is None for r in rows)


def test_eurostat_parse():
    key = "prc_hicp_minr/M.RCH_A.TOTAL.EA"
    rows = SdmxAdapter("eurostat").parse(result("eurostat", key, "eurostat_hicp.csv")).to_pylist()
    assert len(rows) == 3 and rows[0]["provider_key"] == key


def test_bundesbank_bbsis_parse():
    key = "BBSIS/D.I.ZST.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A"
    rows = SdmxAdapter("bundesbank").parse(result("bundesbank", key, "bundesbank_bund10y.csv"))
    rows = rows.to_pylist()
    assert [r["period"] for r in rows] == ["2026-12-16", "2026-12-17", "2026-12-18"]
    assert rows[-1]["value"] == 3.25 and rows[-1]["frequency"] == "D"


def test_rtd_history_vintages():
    t = (
        EcbRtdAdapter()
        .parse(result("ecb_rtd", "M.S0.N.P_C_OV.A", "rtd_hicp_history.csv", kind="history"))
        .to_pylist()
    )
    nov = [r for r in t if r["period"] == "2000-11"]
    assert [r["vintage_day"] for r in nov][:2] == [date(2001, 1, 3), date(2003, 3, 5)]
    assert nov[0]["value"] == 2.87632 and nov[0]["status"] == "ok"


def test_rtd_delete_is_withdrawn():
    head = (FIX / "rtd_hicp_history.csv").read_text().splitlines()[0]
    cols = head.split(",")
    row = dict.fromkeys(cols, "")
    row.update(
        TIME_PERIOD="2000-11", OBS_VALUE="", ACTION="Delete", VALID_FROM="2010-01-05T14:30:00Z"
    )
    payload = (head + "\n" + ",".join(row[c] for c in cols) + "\n").encode()
    (r,) = (
        EcbRtdAdapter()
        .parse(result("ecb_rtd", "M.S0.N.P_C_OV.A", "", kind="history", payload=payload))
        .to_pylist()
    )
    assert r["status"] == "withdrawn" and r["value"] is None


@pytest.mark.parametrize(
    "payload",
    [
        b"<html>error</html>",
        b"KEY,TIME,VALUE\nx,2026-11,1\n",
        b"TIME_PERIOD,OBS_VALUE\n2026-11,abc\n",
    ],
)
def test_sdmx_unexpected_layout_raises(payload):
    with pytest.raises(ParseError):
        SdmxAdapter("ecb").parse(result("ecb", "HICP/X", "", payload=payload))


def test_rtd_layout_raises_without_history_columns():
    with pytest.raises(ParseError):
        EcbRtdAdapter().parse(result("ecb_rtd", "X", "ecb_hicp.csv", kind="history"))


def test_bundesbank_request_headers():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx.Response(200, content=(FIX / "bundesbank_bund10y.csv").read_bytes())

    cl = RateLimitedClient("bundesbank", rate_per_min=6000, transport=httpx.MockTransport(handler))
    (r,) = SdmxAdapter("bundesbank", cl).fetch(FetchRequest("data", ("BBSIS/D.X",)))
    assert "sdmx.data+csv" in seen["accept"] and seen["accept-language"] == "en"
    assert r.request_key == "BBSIS/D.X" and r.kind == "data"


def test_eurostat_no_vintage_capture_is_tier_b(tmp_path):
    archive = RawArchive(tmp_path / "a")
    key = "prc_hicp_minr/M.RCH_A.TOTAL.EA"
    first = (FIX / "eurostat_hicp.csv").read_bytes()
    archive.put(result("eurostat", key, "", at=utc(2027, 1, 5), payload=first))
    newer = (
        first
        + first.splitlines()[-1].replace(b"2026-12", b"2027-01").replace(b",2.0,", b",2.2,")
        + b"\n"
    )
    archive.put(result("eurostat", key, "", at=utc(2027, 2, 4), payload=newer))
    res = build_observations(
        archive,
        CAT,
        RULES,
        {"eurostat": SdmxAdapter("eurostat")},
        source_code="eurostat",
        rule_version=1,
        now=utc(2027, 3, 1),
    )
    tiers = {r["period"]: r["pit_tier"] for r in res.table.to_pylist()}
    assert set(tiers.values()) <= {"B", "C"}
    assert all(t == "C" for p, t in tiers.items() if p != "2027-01")  # first capture: backfill


def test_rtd_known_at_bulletin_date(tmp_path):
    archive = RawArchive(tmp_path / "a")
    archive.put(result("ecb_rtd", "M.S0.N.P_C_OV.A", "rtd_hicp_history.csv", kind="history"))
    res = build_observations(
        archive,
        CAT,
        RULES,
        {"ecb_rtd": EcbRtdAdapter()},
        source_code="ecb_rtd",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    nov = [r for r in res.table.to_pylist() if r["period"] == "2000-11"]
    assert nov[0]["known_at_basis"] == "bulletin_date" and nov[0]["pit_tier"] == "A"
    # 2001-01-03 end of day in Frankfurt (CET) = 22:59:59 UTC
    assert nov[0]["known_at"] == utc(2001, 1, 3, 22, 59, 59)
    assert nov[0]["series_id"] == "ea_hicp_yoy"


def _rtd(name=None, payload=None):
    return result("ecb_rtd", "M.S0.N.P_C_OV.A", name or "", kind="history", payload=payload)


def test_rtd_delete_dated_by_valid_to():
    t = EcbRtdAdapter().parse(_rtd("rtd_hicp_delete.csv")).to_pylist()
    assert [(r["vintage_day"], r["status"]) for r in t] == [
        (date(2015, 12, 2), "ok"),
        (date(2016, 3, 9), "withdrawn"),
        (date(2016, 4, 20), "ok"),
        (date(2017, 7, 19), "withdrawn"),
    ]
    assert t[1]["vintage_label"] == "2016-03-09T14:30:00Z"


def test_rtd_build_delete_restore(tmp_path):
    archive = RawArchive(tmp_path / "a")
    archive.put(_rtd("rtd_hicp_delete.csv"))
    res = build_observations(
        archive,
        CAT,
        RULES,
        {"ecb_rtd": EcbRtdAdapter()},
        source_code="ecb_rtd",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    rows = sorted(res.table.to_pylist(), key=lambda r: r["known_at"])
    assert [r["status"] for r in rows] == ["ok", "withdrawn", "ok", "withdrawn"]
    # end of each Bulletin day in Frankfurt
    assert rows[1]["known_at"] == utc(2016, 3, 9, 22, 59, 59)
    assert rows[3]["known_at"] == utc(2017, 7, 19, 21, 59, 59)


def _one_row(**kw):
    head = (FIX / "rtd_hicp_history.csv").read_text().splitlines()[0]
    cols = head.split(",")
    row = dict.fromkeys(cols, "")
    row.update(TIME_PERIOD="1991-01", **kw)
    return (head + "\n" + ",".join(row[c] for c in cols) + "\n").encode()


def test_rtd_replace_without_valid_from_raises():
    payload = _one_row(OBS_VALUE="3.9", ACTION="Replace", VALID_TO="2016-03-09T14:30:00Z")
    with pytest.raises(ParseError, match="VALID_FROM"):
        EcbRtdAdapter().parse(_rtd(payload=payload))


def test_rtd_row_without_dates_raises():
    with pytest.raises(ParseError, match="VALID_FROM"):
        EcbRtdAdapter().parse(_rtd(payload=_one_row(ACTION="Delete")))


def test_rtd_delete_then_same_day_replace_is_no_withdrawal():
    head = (FIX / "rtd_hicp_history.csv").read_text().splitlines()[0]
    cols = head.split(",")

    def line(**kw):
        row = dict.fromkeys(cols, "")
        row.update(TIME_PERIOD="1995-Q1", **kw)
        return ",".join(row[c] for c in cols)

    payload = (
        "\n".join(
            [
                head,
                line(OBS_VALUE="1.0", ACTION="Replace", VALID_FROM="2020-12-09T14:30:00Z"),
                # the live pattern: deleted and reloaded one second later the same day
                line(ACTION="Delete", VALID_TO="2021-01-20T14:30:00Z"),
                line(OBS_VALUE="1.1", ACTION="Replace", VALID_FROM="2021-01-20T14:30:01Z"),
                # a deletion with no same-day reload stays a withdrawal
                line(ACTION="Delete", VALID_TO="2022-05-04T13:30:00Z"),
            ]
        ).encode()
        + b"\n"
    )
    t = EcbRtdAdapter().parse(_rtd(payload=payload)).to_pylist()
    assert [(r["vintage_day"], r["status"], r["value"]) for r in t] == [
        (date(2020, 12, 9), "ok", 1.0),
        (date(2021, 1, 20), "ok", 1.1),
        (date(2022, 5, 4), "withdrawn", None),
    ]


def test_rtd_vintage_of_several_new_months_gives_as_many_first_releases(tmp_path):
    # decision of 2026-12-23: every new month of an ECB vintage is a first release, at the
    # vintage's date, although the older ones may have been revised by then
    head = (FIX / "rtd_hicp_history.csv").read_text().splitlines()[0]
    cols = head.split(",")

    def line(period, value, day):
        row = dict.fromkeys(cols, "")
        row.update(TIME_PERIOD=period, OBS_VALUE=value, ACTION="Replace")
        row["VALID_FROM"] = f"{day}T14:30:00Z"
        return ",".join(row[c] for c in cols)

    lines = [
        head,
        line("2015-01", "0.1", "2015-03-11"),  # the first vintage: only its latest month
        line("2015-02", "0.2", "2015-03-11"),
        line("2015-02", "0.25", "2015-06-10"),  # a revision, then three new months
        line("2015-03", "0.3", "2015-06-10"),
        line("2015-04", "0.4", "2015-06-10"),
        line("2015-05", "0.5", "2015-06-10"),
    ]
    archive = RawArchive(tmp_path / "a")
    archive.put(_rtd(payload=("\n".join(lines) + "\n").encode()))
    res = build_observations(
        archive,
        CAT,
        RULES,
        {"ecb_rtd": EcbRtdAdapter()},
        source_code="ecb_rtd",
        rule_version=1,
        now=utc(2026, 12, 31),
    )
    june = utc(2015, 6, 10, 21, 59, 59)
    rows = res.table.to_pylist()
    assert {r["period"] for r in rows if r["initial_backfill"]} == {"2015-01"}
    batch = {r["period"]: r["value"] for r in rows if r["known_at"] == june}
    assert batch == {"2015-02": 0.25, "2015-03": 0.3, "2015-04": 0.4, "2015-05": 0.5}
    first = _first_per_period(rows)  # what ``read.first_release`` keeps of one source
    assert {f"{d:%Y-%m}": (r["value"], r["known_at"]) for d, r in first.items()} == {
        "2015-02": (0.2, utc(2015, 3, 11, 22, 59, 59)),
        "2015-03": (0.3, june),
        "2015-04": (0.4, june),
        "2015-05": (0.5, june),
    }
