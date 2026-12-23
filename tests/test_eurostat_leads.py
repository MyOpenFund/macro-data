# ruff: noqa: E501  (real sentences, kept whole)
"""First published values read in the lead of Eurostat releases (real wordings, 2001-2026)."""

import json
from datetime import UTC, date, datetime

import pytest

from macro_data.adapters.base import RAW_OBS_SCHEMA, FetchRequest, ParseError
from macro_data.adapters.eurostat_leads import read_lead, topic_of
from macro_data.adapters.eurostat_releases import EurostatReleasesAdapter, press_codes
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_observations
from macro_data.catalog import load_catalog
from macro_data.http import RateLimitedClient
from macro_data.timing import load_rules

A = EurostatReleasesAdapter()
IP, RET, UN, HICP, GDP = (
    "industrial_production",
    "retail_trade",
    "unemployment",
    "hicp_flash",
    "gdp",
)

LEADS = [
    # unemployment
    (
        UN,
        date(2003, 3, 4),
        (2003, 1),
        8.6,
        "24/2003 4 March 2003 January 2003 Euro-zone unemployment up to 8.6% EU15 up to 7.9% Euro-zone1 seasonally-adjusted unemployment2 stood at 8.6% in January 2003, compared to 8.5% in December3, Eurostat reports today. It was 8.1% in January 2002.",
    ),
    (
        UN,
        date(2002, 6, 4),
        (2002, 4),
        8.3,
        "Euro-zone 1 seasonally-adjusted unemployment 2 rose to 8.3% in April 2002 from 8.2% in March\u00b3, Eurostat reports today.",
    ),
    (
        UN,
        date(2014, 7, 31),
        (2014, 6),
        11.5,
        "The euro area (EA18) seasonally-adjusted unemployment rate was 11.5% in June 2014, down from 11.6% in May 2014. The EU28 unemployment rate was 10.2% in June 2014.",
    ),
    (
        UN,
        date(2020, 10, 1),
        (2020, 8),
        8.1,
        "In August 2020, the euro area seasonally-adjusted unemployment rate has continued to rise for 5 consecutive months, reaching 8.1%. The same trend",
    ),
    (
        UN,
        date(2025, 5, 2),
        (2025, 3),
        6.2,
        "In March 2025, the euro area seasonally adjusted unemployment rate was 6.2%, stable compared with February 2025 and down from 6.5% in March 2024.",
    ),
    # inflation, flash estimate only
    (
        HICP,
        date(2002, 1, 4),
        (2001, 12),
        2.0,
        "Euro-zone 1 annual inflation 2 is expected to be 2.0 % in December, down from 2.1% in November, according to a flash estimate issued today by Eurostat",
    ),
    (
        HICP,
        date(2009, 7, 31),
        (2009, 7),
        -0.6,
        "Euro area annual inflation is expected to be -0.6% in July 2009 according to a flash estimate issued by Eurostat",
    ),
    # GDP
    (
        GDP,
        date(2002, 9, 6),
        (2002, 4),
        0.3,
        "First estimates for the second quarter of 2002 Euro-zone GDP up by 0.3%, EU15 up by 0.4% +0.6% and +0.7% respectively compared to second quarter 2001 [Graphic in PDF & Word format] Euro-zone 1 GDP grew by 0.3% and EU15 GDP by 0.4% during the second quarter of 2002, compared to the previous quarter, according to",
    ),
    (
        GDP,
        date(2006, 11, 14),
        (2006, 7),
        0.5,
        "GDP grew by 0.5% in the euro area and by 0.6% in the EU25 during the third quarter of 2006, compared to the previous quarter, according to flash estimates.",
    ),
    (
        GDP,
        date(2009, 2, 13),
        (2008, 10),
        -1.5,
        "GDP fell by 1.5% in both the euro area (EA15) and the EU27 during the fourth quarter of 2008, compared with the previous quarter, according to flash estimates",
    ),
    (
        GDP,
        date(2023, 10, 31),
        (2023, 7),
        -0.1,
        "In the third quarter of 2023, seasonally adjusted GDP decreased by 0.1% in the euro area and increased by 0.1% in the EU, compared with the previous quarter, according to a preliminary flash estimate. In the second quarter of 2023, GDP had grown by 0.2% in the euro area",
    ),
    # industrial production
    (
        IP,
        date(2001, 9, 24),
        (2001, 7),
        -1.4,
        "STAT/01/98 24 September 2001 July 2001 Industrial production down 1.4% in euro-zone EU15 down 1.3% Seasonally adjusted industrial production 1 decreased by 1.4% in the euro-zone 2 in July 2001 compared to June 2001, Eurostat estimates today.",
    ),
    (
        IP,
        date(2003, 7, 17),
        (2003, 5),
        -0.9,
        "17 July 2003 May 2003 compared to April 2003 Industrial production down by 0.9% in euro-zone EU15 down by 1.1% Seasonally adjusted industrial production 1 decreased by 0.9% in the euro-zone 2 in May 2003 compared to April 2003, Eurostat",
    ),
    (
        IP,
        date(2006, 3, 17),
        (2006, 1),
        0.0,
        "Seasonally adjusted industrial production remained stable in the euro-zone in January 2006 compared to December 2005. Production grew by 0.2% in December",
    ),
    (
        IP,
        date(2014, 4, 14),
        (2014, 2),
        0.2,
        "In February 2014 compared with January, seasonally adjusted industrial production rose by 0.2% in the euro area (EA18) and by 0.4% in the EU28. In January industrial production",
    ),
    (
        IP,
        date(2020, 5, 13),
        (2020, 3),
        -11.3,
        "In March 2020, the COVID-19 containment measures widely introduced by Member States had a significant impact on industrial production, as the seasonally adjusted industrial production fell by 11.3% in the euro area and by 10.4% in the EU, compared with February 2020",
    ),
    (
        IP,
        date(2020, 6, 12),
        (2020, 4),
        -17.1,
        "Industrial production down by 17.1% in euro area and 17.3% in EU Down by 28.0% and 27.2% compared with April 2019 In April 2020, the COVID-19 containment measures widely introduced by Member States continued to have a significant impact on industrial production. The seasonally adjusted industrial production fell by 17.1% in the euro area and by 17.3% in the EU, compared with March 2020, according to estimates",
    ),
    # retail trade: the yearly change first, the monthly one in the next sentence
    (
        RET,
        date(2001, 12, 5),
        (2001, 9),
        0.3,
        "In September 2001, as compared to September 2000, the volume of retail trade 1 gained 1.8% in the euro-zone 2 and 2.6% in the EU15 , Eurostat, estimates today. Compared to August 2001, sales 3 increased by 0.3% both in the euro-zone and in the EU15 . Annual",
    ),
    (
        RET,
        date(2005, 3, 4),
        (2005, 1),
        0.3,
        "4 March 2005 January 2005 compared to January 2004 Volume of retail trade down by 0.6% in euro-zone In January 2005, compared to January 2004, the volume of retail trade fell by 0.6% in the euro-zone but increased by 0.9% in the EU25, according to first estimates. Compared to December 200 43, the retail sales index increased by 0.3% in the euro- zone and by 0.1% in the EU25.",
    ),
    (
        RET,
        date(2005, 8, 3),
        (2005, 6),
        0.4,
        "In June 2005, compared to June 2004, the volume of retail trade grew by 0.9% in the euro-zone and by 1.7% in the EU25, Compared to May 200 53, the retail sales index rose by 0.4% in the euro-zone and by 0.5% in the EU25.",
    ),
    (
        RET,
        date(2007, 7, 4),
        (2007, 5),
        -0.5,
        "In May 2007, compared to May 2006, the volume of retail trade grew by 0.4% in the euro area (EA13) and by 1.8% in the EU27. Compared to April 2007, the retail sales index fell by 0.5% and 0.1% respectively.",
    ),
    (
        RET,
        date(2018, 7, 3),
        (2018, 5),
        0.0,
        "In May 2018 compared with April 2018, the seasonally adjusted volume of retail trade did not change in the euro area (EA19) and increased by 0.3% in the EU28",
    ),
    (
        RET,
        date(2022, 9, 5),
        (2022, 7),
        0.3,
        "In July 2022, the seasonally adjusted volume of retail trade increased by 0.3% in the both the euro area and in the EU, compared with June 2022",
    ),
]


@pytest.mark.parametrize(("topic", "day", "period", "value", "text"), LEADS)
def test_real_wordings(topic, day, period, value, text):
    assert read_lead(topic, text, day) == (date(*period, 1), value)


@pytest.mark.parametrize(
    ("topic", "text"),
    [
        # only the yearly change is stated: never taken for the monthly one
        (
            RET,
            "In July 2006, compared to July 2005, the volume of retail trade grew by 2.5% in the euro area and by 3.0% in the EU25.",
        ),
        # cut by the feed before the zone is named
        (
            RET,
            "In January 2024, compared with December 2023, the seasonally adjusted retail trade volume increased by 0.1% in",
        ),
        (
            RET,
            "In March 2005, compared to March 2004, the volume of retail trade grew by 1.4% in the euro-zone and by 2.1% in the EU25. Compared to February 2005, the retail sales index rose by 0.3% in both th...",
        ),
        # the EU before the euro area
        (
            IP,
            "In May 2020 compared with April 2020, industrial production rose by 1.0% in the EU and by 2.0% in the euro area",
        ),
        (UN, "The EU27 unemployment rate was 9.7% in April 2010, unchanged compared with March."),
        (
            GDP,
            "GDP rose by 0.3% in the euro area during the third quarter of 2015, compared with the third quarter of 2014",
        ),
        (HICP, "Euro area annual inflation was 2.4% in July 2006, down from 2.5% in June."),
    ],
)
def test_never_a_guess(topic, text):
    with pytest.raises(ParseError):
        read_lead(topic, text, date(2024, 3, 6))


def test_topic_of():
    assert topic_of("Euro-zone unemployment stable at 8.5%") == UN
    assert topic_of("Volume of retail trade down by 1.6% in euro-zone") == RET
    assert topic_of("Industrial production up by 0.2%") == IP
    assert topic_of("Euro area and EU27 GDP up by 0.1%") == GDP
    flash = "Euro area annual inflation is expected to be 0.5% in March 2014 according to a flash"
    assert topic_of("Euro area annual inflation down to 0.5%", flash) == HICP
    for other in (
        "Euro area annual inflation down to 0.5%",
        "Government debt up to 88.7% of GDP in euro area",
        "G20 GDP growth slows to +0.7% in the fourth quarter of 2011",
        "Industrial producer prices up by 0.1% in euro-zone",
        "Regional unemployment rates in 2009 ranged from 2.1% to 27.8%",
    ):
        assert topic_of(other) is None, other


# --- feed and press corner ------------------------------------------------------------------------

UN_LEAD = "The euro area (EA18) seasonally-adjusted unemployment rate was {} in {}. The EU28"


def feed(*entries, at=datetime(2026, 12, 20, tzinfo=UTC)):
    body = "".join(
        f'<entry><title>{t}</title><link href="https://x/product?code={c}"/>'
        f"<published>{p}</published><summary>{s}</summary></entry>"
        for c, p, t, s in entries
    )
    payload = f'<feed xmlns="http://www.w3.org/2005/Atom">{body}</feed>'.encode()
    return FetchResult(
        "eurostat_releases", "index:1", "index", payload, "x", at, "ok", {"page": "1"}
    )


def press(ref, title, body, day):
    doc = {"refCd": ref, "eventDate": day}
    doc["docuLanguageResource"] = {"title": title, "htmlContent": body}
    at = datetime(2026, 12, 20, tzinfo=UTC)
    raw = json.dumps(doc).encode()
    return FetchResult("eurostat_releases", ref, "press", raw, "application/json", at, "ok", {})


PRESS = press(
    "STAT/03/24",
    "January 2003 <br>Euro-zone unemployment up to 8.6%",
    "<p>4 March 2003</p><p>Euro-zone<sup>1</sup> seasonally-adjusted unemployment<sup>2</sup> "
    "stood at 8.6% in January&nbsp;2003, compared to 8.5% in December.</p>",
    "2003-03-04",
)
FEED = feed(
    ("3-31072014-bp", "2014-07-31T09:00:00+02:00", "Euro area unemployment rate at 11.5%", UN_LEAD.format("11.5%", "June 2014")),
    # put back online after the release time: dated the next day
    ("3-30032007-bp", "2007-04-02T12:40:00+02:00", "Euro area unemployment down to 7.3%", UN_LEAD.format("7.3%", "February 2007")),
    # corrected in place: the first value is lost
    ("4-13022025-ap", "2025-02-13T11:00:00+01:00", "Industrial production down by 1.1% in the euro area", "(CORRIGENDUM 2025-03-05) In December 2024, compared with November 2024, industrial production decreased by 1.1% in the euro area"),
    # cut lead: the whole release is fetched
    ("4-06032024-ap", "2024-03-06T11:00:00+01:00", "Volume of retail trade up by 0.1% in the euro area", "In January 2024, compared with December 2023, the retail trade volume increased by 0.1% in"),
    # HICP and GDP are read from their tables since 2015, from the lead before
    ("2-30012015-bp", "2015-01-30T11:00:00+01:00", "Euro area annual inflation down to -0.6%", "Euro area annual inflation is expected to be -0.6% in January 2015, down"),
    ("2-31032014-ap", "2014-03-31T09:00:00+02:00", "Euro area annual inflation down to 0.5%", "Euro area annual inflation is expected to be 0.5% in March 2014, down"),
    # no text before 2005: the press corner has it
    ("3-04032003-ap", "2003-03-03T23:00:00+01:00", "Euro-zone unemployment up to 8.6%", "Euro-zone unemployment up to 8.6%"),
    ("2-14112014-cp", "2014-11-14T11:00:00+01:00", "Government debt", "Government debt"),
)  # fmt: skip


def test_feed_page_gives_the_values_of_its_leads():
    t = A.observations(FEED)
    assert t.schema.equals(RAW_OBS_SCHEMA)
    got = {
        r["vintage_label"]: (r["provider_key"], r["period"], r["value"], r["vintage_day"])
        for r in t.to_pylist()
    }
    assert got == {
        "3-31072014-bp": ("unemployment:rate", "2014-06", 11.5, date(2014, 7, 31)),
        "3-30032007-bp": ("unemployment:rate", "2007-02", 7.3, date(2007, 4, 3)),
        "2-31032014-ap": ("hicp_flash:headline", "2014-03", 0.5, date(2014, 3, 31)),
    }
    flags = A.parse_flags(FEED).to_pylist()
    assert [(f["release_code"], f["flag"]) for f in flags] == [
        ("4-13022025-ap", "revised_in_place")
    ]
    types = {r["release_code"]: r["release_type"] for r in A.parse(FEED).to_pylist()}
    assert types["4-06032024-ap"] == "retail_trade"  # to fetch
    assert types["4-13022025-ap"] is None and types["3-31072014-bp"] is None
    assert types["2-30012015-bp"] == "hicp_flash"


def test_press_release():
    (r,) = A.parse(PRESS).to_pylist()
    assert (r["provider_key"], r["period"], r["value"]) == ("unemployment:rate", "2003-01", 8.6)
    assert r["vintage_day"] == date(2003, 3, 4) and r["vintage_label"] == "STAT/03/24"


@pytest.mark.parametrize(
    "bad",
    [
        press("STAT/03/24", "Agriculture in the EU", "text", "2003-03-04"),
        press("STAT/03/24", "Euro-zone unemployment up to 8.6%", "no figure", "2003-03-04"),
        FetchResult("eurostat_releases", "STAT/03/25", "press", PRESS.payload, "", PRESS.fetched_at, "ok", {}),
        FetchResult("eurostat_releases", "STAT/03/24", "press", b"<html>", "", PRESS.fetched_at, "ok", {}),
    ],
)  # fmt: skip
def test_press_document_refused(bad):
    with pytest.raises(ParseError):
        A.parse(bad)


def test_whole_release_read_when_the_feed_cuts_its_lead():
    page = (
        b'<html><head><meta property="article:published_time" content="2024-03-06T11:00:00+01:00">'
        b'</head><body><div class="component-euind-content"><p>Down by 1.0% in the euro area compared with January 2023</p><h2>Overview</h2><p>In January 2024, compared with '
        b"December 2023, the seasonally adjusted retail trade volume increased by 0.1% in the euro "
        b"area and remained stable in the EU, according to first estimates from Eurostat.</p></div>"
        b"</body></html>"
    )
    at = datetime(2026, 12, 20, tzinfo=UTC)
    r = FetchResult("eurostat_releases", "4-06032024-ap", "release_page", page, "", at, "ok", {})
    (row,) = A.parse(r).to_pylist()
    assert (row["provider_key"], row["period"], row["value"]) == (
        "retail_trade:mom",
        "2024-01",
        0.1,
    )


def test_press_codes_and_fetch():
    import httpx

    codes = press_codes()
    assert len(codes) == len(set(codes)) == 176 and codes[0].startswith("STAT/01/")
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"ok": 1})

    a = EurostatReleasesAdapter(
        RateLimitedClient(
            "eurostat_releases", rate_per_min=6000, transport=httpx.MockTransport(handler)
        )
    )
    (res,) = a.fetch(FetchRequest("press", ("STAT/03/24",)))
    assert res.kind == "press" and res.request_key == "STAT/03/24"
    assert seen == [{"reference": "STAT/03/24", "language": "en"}]
    with pytest.raises(ValueError):
        list(a.fetch(FetchRequest("press", ("IP/05/635",))))


def test_build_dates_leads(tmp_path):
    archive = RawArchive(tmp_path)
    archive.put(PRESS)
    archive.put(FEED)
    res = build_observations(
        archive,
        load_catalog(),
        load_rules(),
        {"eurostat_releases": A},
        source_code="eurostat_releases",
        rule_version=1,
        now=datetime(2026, 12, 23, tzinfo=UTC),
    )
    got = {
        (r["series_id"], r["period"]): (r["known_at"], r["known_at_basis"])
        for r in res.table.to_pylist()
    }
    assert got == {
        # 11:00 Luxembourg from 2005 on, whatever hour the feed says; the end of the day before
        ("ea_unemployment_rate", "2014-06"): (datetime(2014, 7, 31, 9, tzinfo=UTC), "release_rule"),
        ("ea_unemployment_rate", "2007-02"): (datetime(2007, 4, 3, 9, tzinfo=UTC), "release_rule"),
        ("ea_hicp_yoy", "2014-03"): (datetime(2014, 3, 31, 9, tzinfo=UTC), "release_rule"),
        ("ea_unemployment_rate", "2003-01"): (
            datetime(2003, 3, 4, 22, 59, 59, tzinfo=UTC),
            "date_end_of_day",
        ),
    }
    assert [f.code for f in res.findings] == ["revised_in_place"]


@pytest.mark.parametrize(
    "move", ["edged down", "was down", "slipped", "rebounded", "rose by about"]
)
@pytest.mark.parametrize("subject", ["industrial production", "the volume of retail trade"])
def test_an_unknown_verb_never_gives_the_figure_of_the_month_before(subject, move):
    topic = "industrial_production" if "ind" in subject else "retail_trade"
    text = (
        f"In October 2026, compared with September 2026, seasonally adjusted {subject} {move} by "
        f"0.4% in the euro area and by 0.3% in the EU, according to first estimates. In September "
        f"2026, {subject} grew by 0.6% in the euro area and by 0.5% in the EU."
    )
    with pytest.raises(ParseError):
        read_lead(topic, text, date(2026, 12, 7))


def test_only_a_sentence_on_the_euro_area_gives_unemployment():
    text = "The Union's unemployment rate was 6.0% in October 2026. "
    with pytest.raises(ParseError):
        read_lead("unemployment", text, date(2026, 12, 1))
    euro = "The euro area unemployment rate was 6.3% in October 2026."
    assert read_lead("unemployment", text + euro, date(2026, 12, 1)) == (date(2026, 10, 1), 6.3)


@pytest.mark.parametrize(
    ("topic", "text"),
    [
        (
            "industrial_production",
            "In October 2026, output slipped. This compared with September 2026, when industrial "
            "production rose by 0.6% in the euro area.",
        ),
        (
            "industrial_production",
            "In October 2026, compared with October 2025, industrial production rose by 1.2% in "
            "the euro area. Compared with September 2026, industrial production in capital goods "
            "rose by 0.9% in the euro area.",
        ),
        (
            "unemployment",
            "In the euro area, the youth unemployment rate was 14.4% in October 2026.",
        ),
    ],
)
def test_a_neighbouring_figure_is_refused(topic, text):
    with pytest.raises(ParseError):
        read_lead(topic, text, date(2026, 12, 7))


def test_the_first_rate_of_the_text_wins():
    text = (
        "In October 2026, the euro area seasonally adjusted unemployment rate was 6.4%, stable. "
        "Elsewhere in the euro area, unemployment was 10.4% in October 2026."
    )
    assert read_lead("unemployment", text, date(2026, 12, 1)) == (date(2026, 10, 1), 6.4)


def test_a_period_too_old_for_its_release_is_refused():
    text = "The euro area unemployment rate was 6.3% in October 2025."
    with pytest.raises(ParseError, match="not one a release"):
        read_lead("unemployment", text, date(2026, 12, 1))


def test_two_gdp_flashes_with_their_own_wording():
    assert topic_of("Euro area GDP and EU27 up by 0.8%") == "gdp"
    assert topic_of("Flash estimates for the first quarter of 2003 Euro-zone and EU15 GDP stable")
    text = (
        "GDP recorded 0.0% growth in the euro-zone 1 and in the EU15 during the first quarter of "
        "2003, compared to the previous quarter, according to flash 2 estimates published today."
    )
    assert read_lead("gdp", text, date(2003, 5, 15)) == (date(2003, 1, 1), 0.0)
