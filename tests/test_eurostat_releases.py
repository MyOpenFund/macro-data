from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.adapters.eurostat_releases import (
    INDEX_SCHEMA,
    RELEASE_FLAGS_SCHEMA,
    EurostatReleasesAdapter,
    classify,
    ea_composition,
    read_release,
    reference_period,
)
from macro_data.archive import FetchResult
from macro_data.http import USER_AGENT, RateLimitedClient

FIX = Path(__file__).parent / "fixtures" / "eurostat_releases"
A = EurostatReleasesAdapter()


def text(code):
    return (FIX / f"{code}-EN.txt").read_text(encoding="utf-8")


def result(kind, code, payload=None, name=None):
    if payload is None:
        payload = (FIX / (name or f"{code}.html")).read_bytes()
    return FetchResult(
        source_code="eurostat_releases",
        request_key=code,
        kind=kind,
        payload=payload,
        content_type="text/html",
        fetched_at=datetime(2026, 12, 20, tzinfo=UTC),
        status="ok",
    )


def values(rows):
    return {r["provider_key"]: r for r in rows}


def check_rows(rows, code, day, period, freq, expected):
    by_key = values(rows)
    assert {k: by_key[k]["value"] for k in by_key} == expected
    for r in rows:
        assert r["source_code"] == "eurostat_releases"
        assert r["period"] == period and r["frequency"] == freq
        assert r["vintage_day"] == day and r["vintage_label"] == code
        assert r["status"] == "ok"


# --- HICP flash: one test per format era ---------------------------------------------------


def test_parse_flash_hicp_pdf_2015():
    rel = read_release("2-02032015-bp", text("2-02032015-bp"))
    assert rel.release_type == "hicp_flash" and rel.revision_notice is None
    check_rows(
        rel.rows,
        "2-02032015-bp",
        date(2015, 3, 2),
        "2015-02",
        "M",
        {"hicp_flash:headline": -0.3, "hicp_flash:core": 0.6},
    )
    assert rel.rows[0]["period_start"] == date(2015, 2, 1)


def test_parse_flash_hicp_pdf_2019_single_month():
    rel = read_release("2-01022019-ap", text("2-01022019-ap"))
    check_rows(
        rel.rows,
        "2-01022019-ap",
        date(2019, 2, 1),
        "2019-01",
        "M",
        {"hicp_flash:headline": 1.4, "hicp_flash:core": 1.1},
    )


def test_parse_flash_hicp_pdf_2019_header_split_over_lines():
    # May to August 2019: one month or year per line, a month cut in two ("Fe b")
    t = text("2-04062019-ap")
    assert "\nFe b" in t
    rel = read_release("2-04062019-ap", t)
    check_rows(
        rel.rows,
        "2-04062019-ap",
        date(2019, 6, 4),
        "2019-05",
        "M",
        {"hicp_flash:headline": 1.2, "hicp_flash:core": 0.8},
    )


def test_parse_flash_hicp_pdf_2021_without_date_line():
    # the PDF prints no release date: the day is the one in the release code
    rel = read_release("2-31032021-ap", text("2-31032021-ap"))
    check_rows(
        rel.rows,
        "2-31032021-ap",
        date(2021, 3, 31),
        "2021-03",
        "M",
        {"hicp_flash:headline": 1.3, "hicp_flash:core": 0.9},
    )
    with pytest.raises(ParseError, match="no release date line"):
        read_release("2-31032022-ap", text("2-31032021-ap"))  # only the PDF checked by hand


def test_parse_flash_hicp_pdf_2020_month_before_value():
    rel = read_release("2-29052020-ap", text("2-29052020-ap"))
    check_rows(
        rel.rows,
        "2-29052020-ap",
        date(2020, 5, 29),
        "2020-05",
        "M",
        {"hicp_flash:headline": 0.1, "hicp_flash:core": 0.9},
    )


def test_parse_flash_hicp_pdf_2023_monthly_rate_column():
    # the last column is the monthly rate (-0.8e for core): the annual rate is the one before
    rel = read_release("2-01022023-ap", text("2-01022023-ap"))
    check_rows(
        rel.rows,
        "2-01022023-ap",
        date(2023, 2, 1),
        "2023-01",
        "M",
        {"hicp_flash:headline": 8.5, "hicp_flash:core": 5.2},
    )


def test_parse_flash_hicp_html_2024():
    rows = A.parse(result("release_page", "2-01032024-ap")).to_pylist()
    check_rows(
        rows,
        "2-01032024-ap",
        date(2024, 3, 1),
        "2024-02",
        "M",
        {"hicp_flash:headline": 2.6, "hicp_flash:core": 3.1},
    )


def test_parse_flash_hicp_html_2026():
    table = A.parse(result("release_page", "2-01122026-ap"))
    assert table.schema == RAW_OBS_SCHEMA
    check_rows(
        table.to_pylist(),
        "2-01122026-ap",
        date(2026, 12, 1),
        "2026-11",
        "M",
        {"hicp_flash:headline": 3.7, "hicp_flash:core": 2.4},
    )


# --- GDP preliminary flash (t+30) and flash (t+45) ---------------------------------------


def test_parse_gdp_flash_pdf_2015_t45():
    rel = read_release("2-13022015-ap", text("2-13022015-ap"))
    assert rel.release_type == "gdp_flash"
    check_rows(
        rel.rows,
        "2-13022015-ap",
        date(2015, 2, 13),
        "2014Q4",
        "Q",
        {"gdp_flash:qoq": 0.3, "gdp_flash:yoy": 0.9},
    )
    assert rel.rows[0]["period_start"] == date(2014, 10, 1)


def test_parse_gdp_flash_takes_the_composition_of_the_period():
    # 2015 table has EA18 and EA19 rows; 2014Q4 belongs to EA18. Make them differ to prove it.
    doctored = text("2-13022015-ap").replace(
        "EA19 0.3 0.1 0.2 0.3 1.1 0.8 0.8 0.9", "EA19 0.3 0.1 0.2 0.5 1.1 0.8 0.8 1.4"
    )
    rows = values(read_release("2-13022015-ap", doctored).rows)
    assert rows["gdp_flash:qoq"]["value"] == 0.3 and rows["gdp_flash:yoy"]["value"] == 0.9


def test_parse_gdp_flash_pdf_2019_preliminary():
    rel = read_release("2-31012019-ap", text("2-31012019-ap"))
    assert rel.release_type == "gdp_preliminary_flash"
    check_rows(
        rel.rows,
        "2-31012019-ap",
        date(2019, 1, 31),
        "2018Q4",
        "Q",
        {"gdp_flash:qoq": 0.2, "gdp_flash:yoy": 1.2},
    )


def test_parse_gdp_flash_pdf_2020_euro_area_row_without_composition():
    rel = read_release("2-30042020-bp", text("2-30042020-bp"))
    assert rel.release_type == "gdp_preliminary_flash"
    check_rows(
        rel.rows,
        "2-30042020-bp",
        date(2020, 4, 30),
        "2020Q1",
        "Q",
        {"gdp_flash:qoq": -3.8, "gdp_flash:yoy": -3.3},
    )


def test_parse_gdp_flash_pdf_2019_t45_skips_employment_table():
    # the employment table (EA19 ... 0.3 ... 1.2) comes first; GDP is 0.2 q/q
    rel = read_release("2-14022019-ap", text("2-14022019-ap"))
    assert rel.release_type == "gdp_flash"
    check_rows(
        rel.rows,
        "2-14022019-ap",
        date(2019, 2, 14),
        "2018Q4",
        "Q",
        {"gdp_flash:qoq": 0.2, "gdp_flash:yoy": 1.2},
    )


def test_parse_gdp_flash_pdf_2023_euro_area_19_and_20():
    doctored = text("2-31012023-ap").replace(
        "Euro area 20 0.6 0.9 0.3 0.1 5.5 4.4 2.4 1.9",
        "Euro area 20 0.6 0.9 0.3 0.2 5.5 4.4 2.4 2.0",
    )
    for t in (text("2-31012023-ap"), doctored):
        rel = read_release("2-31012023-ap", t)
        check_rows(
            rel.rows,
            "2-31012023-ap",
            date(2023, 1, 31),
            "2022Q4",
            "Q",
            {"gdp_flash:qoq": 0.1, "gdp_flash:yoy": 1.9},
        )


def test_parse_gdp_flash_html_2024():
    rows = A.parse(result("release_page", "2-30042024-bp")).to_pylist()
    check_rows(
        rows,
        "2-30042024-bp",
        date(2024, 4, 30),
        "2024Q1",
        "Q",
        {"gdp_flash:qoq": 0.3, "gdp_flash:yoy": 0.4},
    )


def test_parse_gdp_flash_html_2026():
    rows = A.parse(result("release_page", "2-30102026-ap")).to_pylist()
    check_rows(
        rows,
        "2-30102026-ap",
        date(2026, 10, 30),
        "2026Q3",
        "Q",
        {"gdp_flash:qoq": 0.4, "gdp_flash:yoy": 1.3},
    )


def test_parse_gdp_flash_html_t45_skips_employment_table():
    rows = A.parse(result("release_page", "2-14112025-ap")).to_pylist()
    check_rows(
        rows,
        "2-14112025-ap",
        date(2025, 11, 14),
        "2025Q3",
        "Q",
        {"gdp_flash:qoq": 0.2, "gdp_flash:yoy": 1.4},
    )


# --- helpers --------------------------------------------------------------------------------


def test_reference_period_from_text():
    assert reference_period(
        "Euro area1 annual inflation2 is expected to be -0.6% in January 2015, down from"
    ) == (date(2015, 1, 1), "2015-01", "M")
    assert reference_period("annual inflation is expected to be 3.7% in\nNovember 2026, down") == (
        date(2026, 11, 1),
        "2026-11",
        "M",
    )
    assert reference_period("Preliminary flash estimate for the fourth quarter of 2018") == (
        date(2018, 10, 1),
        "2018Q4",
        "Q",
    )
    assert reference_period("In the first quarter 2021, seasonally adjusted GDP") == (
        date(2021, 1, 1),
        "2021Q1",
        "Q",
    )
    assert reference_period("during the fourth \nquarter of 2014, compared")[1] == "2014Q4"
    # 2020: the month comes before the value
    covid = (
        "Flash estimate - May 2020 Euro area annual inflation down to 0.1% In May 2020, a month "
        "still marked with COVID-19 containment measures, euro area annual inflation is expected "
        "to be 0.1%, down from 0.3% in April according to a flash estimate"
    )
    assert reference_period(covid)[1] == "2020-05"
    assert reference_period(covid.replace("Flash estimate - May 2020 ", ""))[1] == "2020-05"
    with pytest.raises(ParseError):
        reference_period("annual inflation is expected to be 0.1%, down from 0.3% in April")
    # 2024 HTML subtitle names the year-ago quarter first
    assert (
        reference_period(
            "+0.4% and +0.5% respectively compared with the first quarter of 2023 Overview "
            "In the first quarter of 2024, seasonally adjusted GDP increased by 0.3%"
        )[1]
        == "2024Q1"
    )
    with pytest.raises(ParseError):
        reference_period("Euro area unemployment at 6.4%")


def test_gdp_lead_check_reads_the_flash_sentence_only():
    # 2022 wording "increased by 0.6% both in the euro area"; the y/y sentence (3.9%) is not q/q
    t = _swap(
        "2-31012019-ap",
        "GDP rose by 0.2% in the euro area (EA19) and by 0.3% in the EU28",
        "GDP increased by 0.2% both in the euro area and in the EU28",
    )
    assert values(read_release("2-31012019-ap", t).rows)["gdp_flash:qoq"]["value"] == 0.2
    with pytest.raises(ParseError):
        read_release("2-31012019-ap", t.replace("increased by 0.2% both", "increased by 0.3% both"))


def test_ea_composition():
    assert ea_composition(date(2014, 10, 1)) == 18
    assert ea_composition(date(2015, 1, 1)) == 19
    assert ea_composition(date(2022, 10, 1)) == 19
    assert ea_composition(date(2023, 1, 1)) == 20
    assert ea_composition(date(2025, 12, 1)) == 20
    assert ea_composition(date(2026, 1, 1)) == 21
    with pytest.raises(ParseError):
        ea_composition(date(2013, 12, 1))


def _swap(code, old, new):
    t = text(code)
    assert old in t, old
    return t.replace(old, new)


@pytest.mark.parametrize(
    "code,doc",
    [
        # core row gone
        (
            "2-02032015-bp",
            lambda: _swap("2-02032015-bp", "> energy, food, alcohol & tobacco", "> core"),
        ),
        # one value too many in the headline row
        (
            "2-02032015-bp",
            lambda: _swap("2-02032015-bp", "-0.6p -0.3e", "-0.6p -0.3e 0.1"),
        ),
        # table headline disagrees with the lead sentence
        ("2-02032015-bp", lambda: _swap("2-02032015-bp", "-0.6p -0.3e", "-0.6p -0.4e")),
        # table's last month is not the reference month
        ("2-02032015-bp", lambda: _swap("2-02032015-bp", "Jan 2015 Feb 2015", "Jan 2015 Mar 2015")),
        # header line unrecognisable
        ("2-01022019-ap", lambda: _swap("2-01022019-ap", "2019 Jan 2019", "2019 January")),
        # release date unreadable
        ("2-01022019-ap", lambda: _swap("2-01022019-ap", "22/2019", "No. 22")),
        # split header: a month missing, or a last month that is not the reference month
        ("2-04062019-ap", lambda: _swap("2-04062019-ap", "Fe b", "")),
        ("2-04062019-ap", lambda: _swap("2-04062019-ap", "Fe b", "Total")),
        (
            "2-04062019-ap",
            lambda: _swap("2-04062019-ap", "in May 2019, down", "in June 2019, down"),
        ),
        ("2-29052020-ap", lambda: _swap("2-29052020-ap", "29 May 2020", "30 Ma y 2020")),
        ("2-29052020-ap", lambda: _swap("2-29052020-ap", "86/2020  -  29 May 2020", "30/05/2020")),
        # split header with a stray line
        (
            "2-04062019-ap",
            lambda: _swap("2-04062019-ap", "\nAll-items HICP", "\nTotal\nAll-items HICP"),
        ),
        # euro area row unreadable: the row of a following table is not taken instead
        (
            "2-30042020-bp",
            lambda: (
                _swap("2-30042020-bp", "EA 0.1 0.3 0.1 -3.8 ", "EA 0.1 0.3 0.1 -3.8p ")
                + "EA 0.2 0.2 0.3 -3.8 1.2 1.1 1.1 0.3\n"
            ),
        ),
        # release date contradicts the code
        ("2-01022019-ap", lambda: _swap("2-01022019-ap", "1 February 2019", "2 February 2019")),
        # GDP table without a euro area row of the period's composition
        ("2-13022015-ap", lambda: _swap("2-13022015-ap", "EA18 0.3", "EA17 0.3")),
        # GDP q/q in the table contradicts the lead sentence
        (
            "2-31012019-ap",
            lambda: _swap("2-31012019-ap", "EA19 0.4 0.4 0.2 0.2", "EA19 0.4 0.4 0.2 0.3"),
        ),
        # quarter header does not end with the reference quarter
        ("2-31012023-ap", lambda: _swap("2-31012023-ap", "2022Q3 2022Q4 \n", "2022Q3 2023Q1 \n")),
        # GDP table anchor gone
        ("2-31012019-ap", lambda: _swap("2-31012019-ap", "Growth rates of GDP in volume", "GDP")),
        # a regular (t+65) GDP estimate is not a flash
        (
            "2-31012019-ap",
            lambda: _swap(
                "2-31012019-ap",
                "according to a preliminary flash estimate",
                "according to an estimate",
            ),
        ),
        ("2-31012019-ap", lambda: "Euro area unemployment at 6.4%"),
    ],
)
def test_unknown_layout_raises(code, doc):
    with pytest.raises(ParseError):
        read_release(code, doc())


@pytest.mark.parametrize(
    "kind,payload",
    [
        ("release_page", b"<html><body><p>Maintenance</p></body></html>"),
        ("release_page", b""),
        ("release_pdf", b"<html>not a pdf</html>"),
        ("index", b"<html/>"),
        ("index", b"not xml"),
        ("other", b""),
    ],
)
def test_unknown_payload_raises(kind, payload):
    with pytest.raises(ParseError):
        A.parse(result(kind, "2-01122026-ap", payload=payload))


def test_html_without_euro_indicator_content_raises():
    # a PDF-era landing page is a pointer to the PDF, never parsed as a release
    with pytest.raises(ParseError):
        A.parse(result("release_page", "2-30012015-bp", name="landing_2-30012015-bp.html"))


def test_html_table_tampered_raises():
    page = (FIX / "2-01122026-ap.html").read_text(encoding="utf-8")
    bad = page.replace("energy, food, alcohol &amp; tobacco", "energy, food").replace(
        "energy, food, alcohol & tobacco", "energy, food"
    )
    assert bad != page
    with pytest.raises(ParseError):
        A.parse(result("release_page", "2-01122026-ap", payload=bad.encode()))


def test_revised_release_flagged_not_emitted():
    rel = read_release("2-30012015-bp", text("2-30012015-bp"))
    assert rel.rows == [] and rel.release_type == "hicp_flash"
    assert rel.revision_notice.startswith("This News Release has been revised")
    pypdf = pytest.importorskip("pypdf")
    assert pypdf
    res = result(
        "release_pdf", "2-30012015-bp", payload=(FIX / "2-30012015-bp-EN.pdf").read_bytes()
    )
    assert A.parse(res).num_rows == 0
    flags = A.parse_flags(res)
    assert flags.schema == RELEASE_FLAGS_SCHEMA
    (flag,) = flags.to_pylist()
    assert flag["release_code"] == "2-30012015-bp" and flag["flag"] == "revised_in_place"
    assert flag["release_day"] == date(2015, 1, 30) and "inversion" in flag["detail"]


def test_clean_release_has_no_flag():
    assert A.parse_flags(result("release_page", "2-01122026-ap")).num_rows == 0


def test_index_feed_lists_codes():
    table = A.parse(result("index", "index:1", name="feed_page1.xml"))
    assert table.schema == INDEX_SCHEMA
    rows = {r["release_code"]: r for r in table.to_pylist()}
    assert len(rows) == 16
    assert rows["2-01122026-ap"]["published"] == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert rows["2-30072024-ap"]["published"] == datetime(2024, 7, 30, 9, tzinfo=UTC)
    types = {c: r["release_type"] for c, r in rows.items()}
    assert types == {
        "4-18122026-ap": None,
        "4-020102015-ap": None,  # irregular code (9 digits) kept as published
        "2-01122026-ap": "hicp_flash",
        "2-30102026-ap": "gdp_preliminary_flash",
        "2-14112025-ap": "gdp_flash",
        "2-05122025-ap": None,  # regular estimate (t+65)
        "2-14082024-ap": "gdp_flash",  # summary hides the wording: day of month decides
        "2-30072024-ap": "gdp_preliminary_flash",
        "2-06092024-ap": None,
        "2-14082020-ap": "gdp_flash",
        "2-31072020-bp": "gdp_preliminary_flash",
        "02-02062015-bp": "hicp_flash",
        "2-13022015-ap": "gdp_flash",
        "2-30012015-bp": "hicp_flash",
        "2-22012015-ap": None,
        "1-21052015-ap": None,
    }


def test_classify():
    # full (mid-month) HICP release, and HICP flash whose summary is a methodology notice
    assert (
        classify(
            "Annual inflation up to 2.9% in the euro area",
            "The euro area annual inflation rate was 2.9% in July 2026",
            date(2026, 8, 19),
        )
        is None
    )
    notice = "As of 4 February 2026, several methodological changes will take effect in the HICP."
    assert (
        classify("Euro area annual inflation down to 2.0%", notice, date(2026, 1, 7))
        == "hicp_flash"
    )
    assert classify("Euro area annual inflation down to 1.7%", notice, date(2026, 1, 19)) is None
    assert classify("GDP per capita in the EU", "", date(2015, 5, 21)) is None
    assert (
        classify(
            "Tax-to-GDP ratio up to 40.2% in EU", "The overall tax-to-GDP ratio", date(2018, 11, 28)
        )
        is None
    )
    assert (
        classify(
            "Preliminary flash estimate for the second quarter of 2020: GDP down by 12.1%",
            "",
            date(2020, 7, 31),
        )
        == "gdp_preliminary_flash"
    )


def _client(handler):
    return RateLimitedClient(
        "eurostat_releases",
        rate_per_min=6000,
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )


def test_fetch_pdf_era_release_archives_the_english_pdf():
    landing = (FIX / "landing_2-30012015-bp.html").read_bytes()
    pdf = b"%PDF-1.4 fake"
    seen = []

    def handler(req):
        seen.append(req)
        if "product" in req.url.path:
            return httpx.Response(200, content=landing, headers={"content-type": "text/html"})
        return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})

    a = EurostatReleasesAdapter(_client(handler))
    (res,) = list(a.fetch(FetchRequest("release", ("2-30012015-bp",))))
    assert res.kind == "release_pdf" and res.request_key == "2-30012015-bp"
    assert res.payload == pdf and res.source_code == "eurostat_releases"
    assert seen[0].url.params["code"] == "2-30012015-bp"
    assert str(seen[1].url).startswith(
        "https://ec.europa.eu/eurostat/documents/2995521/6581740/2-30012015-BP-EN.pdf/"
    )
    assert res.request["url"] == str(seen[1].url)
    assert all(r.headers["user-agent"] == USER_AGENT for r in seen)


def test_fetch_finds_the_pdf_of_a_code_with_a_leading_zero():
    # feed code 02-02062015-bp, document 2-02062015-BP-EN.pdf
    link = "/eurostat/documents/2995521/6857619/2-02062015-BP-EN.pdf/64610a27?t=1433172385000"

    def handler(req):
        if "product" in req.url.path:
            return httpx.Response(200, content=f'<a href="{link}"></a>'.encode())
        return httpx.Response(200, content=b"%PDF-1.4 fake")

    a = EurostatReleasesAdapter(_client(handler))
    (res,) = list(a.fetch(FetchRequest("release", ("02-02062015-bp",))))
    assert res.kind == "release_pdf" and res.request_key == "02-02062015-bp"
    assert res.request["url"] == f"https://ec.europa.eu{link}"


def test_fetch_html_era_release_archives_the_page():
    page = (FIX / "2-01122026-ap.html").read_bytes()

    def handler(req):
        return httpx.Response(200, content=page, headers={"content-type": "text/html"})

    a = EurostatReleasesAdapter(_client(handler))
    (res,) = list(a.fetch(FetchRequest("release", ("2-01122026-ap",))))
    assert res.kind == "release_page" and res.payload == page


def test_fetch_index_page_params():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(
            200, content=b"<feed/>", headers={"content-type": "application/atom+xml"}
        )

    a = EurostatReleasesAdapter(_client(handler), page_size=100)
    (res,) = list(a.fetch(FetchRequest("index", ("3",))))
    assert res.kind == "index" and res.request_key == "index:3"
    params = seen[0].url.params
    assert params["p_p_resource_id"] == "atom"
    assert (
        params["_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_pageNumber"] == "3"
    )
    assert (
        params["_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_pageSize"] == "100"
    )


@pytest.mark.parametrize(
    "kind,key",
    [("release", "2-01122026-ap/x"), ("release", "../x"), ("index", "a"), ("other", "1")],
)
def test_fetch_rejects_bad_requests(kind, key):
    with pytest.raises(ValueError):
        list(A.fetch(FetchRequest(kind, (key,))))


def test_default_rate_is_low():
    assert EurostatReleasesAdapter(rate_per_min=3)._rate_per_min == 3
    with pytest.raises(ValueError):
        EurostatReleasesAdapter(rate_per_min=0)


def test_build_dates_flash_at_1100_luxembourg_and_surfaces_revisions(tmp_path):
    from macro_data.archive import RawArchive
    from macro_data.build import build_observations
    from macro_data.catalog import load_catalog
    from macro_data.timing import load_rules

    archive = RawArchive(tmp_path / "a")
    archive.put(result("release_page", "2-01032024-ap"))
    pdf = (FIX / "2-30012015-bp-EN.pdf").read_bytes()
    archive.put(result("release_pdf", "2-30012015-bp", payload=pdf))
    res = build_observations(
        archive,
        load_catalog(),
        load_rules(),
        {"eurostat_releases": A},
        source_code="eurostat_releases",
        rule_version=1,
        now=datetime(2026, 12, 31, tzinfo=UTC),
    )
    rows = res.table.to_pylist()
    head = next(r for r in rows if r["provider_key"] == "hicp_flash:headline")
    assert head["series_id"] == "ea_hicp_yoy" and head["period"] == "2024-02"
    # released 2024-03-01 at 11:00 Luxembourg (CET) = 10:00 UTC, rule-based
    assert head["known_at"] == datetime(2024, 3, 1, 10, 0, tzinfo=UTC)
    assert head["known_at_basis"] == "release_rule"
    assert not any(r["vintage_label"] == "2-30012015-bp" for r in rows)
    assert [f.code for f in res.findings] == ["revised_in_place"]


def test_weights_only_corrigendum_keeps_values():
    # 2-03032026-ap: "Corrigendum: The weights of euro area components were corrected …";
    # the rates are unchanged (no `rr` on them): values kept, the correction reported
    r = result("release_page", "2-03032026-ap")
    rows = {x["provider_key"]: x for x in A.parse(r).to_pylist()}
    assert rows["hicp_flash:headline"]["value"] == 1.9
    assert rows["hicp_flash:headline"]["period"] == "2026-02"
    assert rows["hicp_flash:core"]["value"] == 2.4
    (flag,) = A.parse_flags(r).to_pylist()
    assert flag["flag"] == "corrected_weights_only" and "weights" in flag["detail"]


def test_corrigendum_with_a_corrected_rate_still_excluded():
    page = (FIX / "2-03032026-ap.html").read_text(encoding="utf-8")
    i = page.index("719.8rr")
    j = page.index("2.4e", i)
    corrected = page[:j] + "2.5rr" + page[j + len("2.4e") :]  # core rate corrected for error
    r = result("release_page", "2-03032026-ap", payload=corrected.encode())
    assert A.parse(r).num_rows == 0
    assert A.parse_flags(r).to_pylist()[0]["flag"] == "revised_in_place"


def test_weights_statement_far_from_the_notice_does_not_count():
    page = (FIX / "2-03032026-ap.html").read_text(encoding="utf-8")
    page = page.replace(
        "The weights of euro area components were corrected", "Some figures were corrected", 1
    )
    i = page.index("Tables")
    far = " Country weights are corrected every January, as each year. " + "x " * 400
    page = page[:i] + far + page[i:]
    r = result("release_page", "2-03032026-ap", payload=page.encode())
    assert A.parse(r).num_rows == 0
    assert A.parse_flags(r).to_pylist()[0]["flag"] == "revised_in_place"
