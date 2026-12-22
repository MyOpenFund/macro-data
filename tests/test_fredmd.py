import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data.adapters.base import RAW_OBS_SCHEMA, ParseError
from macro_data.adapters.fredmd import (
    FredMdAdapter,
    generated_entries,
    transform_codes,
    vintage_label,
)
from macro_data.archive import FetchResult

FIX = Path(__file__).parent / "fixtures" / "fredmd"
A = FredMdAdapter()


def result(name, kind="vintage", payload=None):
    return FetchResult(
        source_code="fredmd",
        request_key=name,
        kind=kind,
        payload=payload if payload is not None else (FIX / name).read_bytes(),
        content_type="text/csv",
        fetched_at=datetime(2026, 12, 18, tzinfo=UTC),
        status="ok",
    )


def test_index_lists_irregular_names():
    urls = A.list_files(result("index.html", kind="index"))
    names = [u.rsplit("/", 1)[1] for u in urls]
    assert names == [
        "2026-11-md.csv",
        "2026-rev-08-md.csv",
        "2026-11-qd.csv",
        "historical_fred-md.zip",
    ]
    assert all(u.startswith("https://www.stlouisfed.org/") for u in urls)


# Links of the official page on 2026-12-21, as written there.
FRBSTL = "/-/media/project/frbstl/stlouisfed/research/fred-md"
MD_APPENDIX = "fred-md_appendix0324.zip?sc_lang=en&amp;hash=C8B84CF979313F21D9034FE68134E8EF"
QD_APPENDIX = "fred-qd_appendix0324.zip?sc_lang=en&amp;hash=B237B1AB6F9AC21A5686190C60DE22AA"
QD_HISTORY = "historical-vintages-of-fred-qd-2018-05-to-2025-12.zip"
PAGE_LINKS = (
    MD_APPENDIX,
    "historical_fred-md.zip?sc_lang=en&amp;hash=8A23C5FAF7A0D743A353D77DF4704028",
    "historical-vintages-of-fred-md-2015-01-to-2025-12.zip",
    QD_APPENDIX,
    QD_HISTORY,
    "fred-databases_code.zip?sc_lang=en&amp;hash=82A2EEE1EF3498C0820EB2212531D895",
    "monthly/2026-11-md.csv",
    "quarterly/2026-rev-08-qd.csv",
)


def zipped(**members: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, payload in members.items():
            z.writestr(name, payload)
    return out.getvalue()


def test_index_skips_the_appendix_zips():
    html = "".join(f'<a href="{FRBSTL}/{name}">x</a>' for name in PAGE_LINKS).encode()
    urls = A.list_files(result("index", kind="index", payload=html))
    assert [u.split("/fred-md/", 1)[1].split("?")[0] for u in urls] == [
        "historical_fred-md.zip",
        "historical-vintages-of-fred-md-2015-01-to-2025-12.zip",
        "historical-vintages-of-fred-qd-2018-05-to-2025-12.zip",
        "monthly/2026-11-md.csv",
        "quarterly/2026-rev-08-qd.csv",
    ]


def test_an_appendix_already_archived_holds_no_observation():
    # an earlier fetch may have archived it: the archive is immutable, the build must pass it
    csv = b"id,tcode,fred,description,gsi\n1,5,RPI,Real Personal Income,M_14386177\n"
    payload = zipped(**{"FRED-MD Appendix/FRED-MD_updated_appendix.csv": csv})
    t = A.parse(result(MD_APPENDIX.replace("&amp;", "&"), payload=payload))
    assert t.num_rows == 0 and t.schema.equals(RAW_OBS_SCHEMA)


@pytest.mark.parametrize(
    "name,label",
    [
        ("Historical FRED-MD Vintages Final/1999-08.csv", "1999-08"),
        ("2017-03.csv", "2017-03"),
        ("FRED-MD-2025m05.csv", "2025-05"),
        ("FRED-MD_2024m03.csv", "2024-03"),
        ("FRED-QD_2018m05.csv", "2018-05"),
        ("FRED-QD_2019m1.csv", "2019-01"),
        ("FRED-QD_2025m12.csv", "2025-12"),
        ("2026-rev-08-qd.csv", "2026-08"),
        ("FRED-QD_2025m13.csv", None),
        ("FRED-QD_2025m123.csv", None),
        ("FRED-QD_2025m0.csv", None),
        ("fred-qd_appendix0324.zip", None),
        ("current.csv", None),
    ],
)
def test_vintage_label_of_the_official_names(name, label):
    assert vintage_label(name) == label


def test_history_zip_member_names():
    csv = (FIX / "2026-11-qd.csv").read_bytes()
    payload = zipped(**{"FRED-QD_2018m05.csv": csv, "FRED-QD_2019m1.csv": csv})
    rows = A.parse(result(QD_HISTORY, payload=payload)).to_pylist()
    assert {r["vintage_label"] for r in rows} == {"2018-05", "2019-01"}
    assert {r["provider_key"].split(":")[0] for r in rows} == {"qd"}


def test_parse_vintage_month_label():
    rows = A.parse(result("2026-rev-08-md.csv")).to_pylist()
    assert {r["vintage_label"] for r in rows} == {"2026-08"}
    rpi = [r for r in rows if r["provider_key"] == "md:RPI"]
    assert [r["period"] for r in rpi] == ["1959-01", "1959-02"]  # empty cell skipped
    assert rpi[0]["value"] == 2583.56 and rpi[0]["period_start"] == date(1959, 1, 1)
    assert all(r["vintage_day"] is None and r["source_code"] == "fredmd" for r in rows)


def test_qd_quarter_periods():
    rows = A.parse(result("2026-11-qd.csv")).to_pylist()
    gdp = [r for r in rows if r["provider_key"] == "qd:GDPC1"]
    assert [(r["period"], r["period_start"]) for r in gdp] == [
        ("1959Q1", date(1959, 1, 1)),
        ("1959Q2", date(1959, 4, 1)),
    ]
    assert gdp[0]["frequency"] == "Q"


def test_transform_row_read():
    assert transform_codes(result("2026-rev-08-md.csv")) == {"RPI": 5, "INDPRO": 5, "UNRATE": 2}
    assert transform_codes(result("2026-11-qd.csv")) == {"GDPC1": 5, "UNRATE": 2}


def test_zip_members_read():
    rows = A.parse(result("historical_fred-md.zip")).to_pylist()
    assert {r["vintage_label"] for r in rows} == {"2015-01", "2015-02"}
    first = [r for r in rows if r["provider_key"] == "md:RPI" and r["period"] == "1959-01"]
    assert sorted(r["value"] for r in first) == [2580.0, 2583.56]


def test_generated_entries():
    entries = generated_entries(result("2026-11-qd.csv"))
    ids = {e.series_id: e for e in entries}
    assert set(ids) == {"us_fredqd_gdpc1", "us_fredqd_unrate"}
    e = ids["us_fredqd_gdpc1"]
    assert e.pit_tier == "A" and e.transform_code == 5 and e.frequency == "Q"
    assert e.segments[0].source_code == "fredmd" and e.segments[0].provider_key == "qd:GDPC1"


@pytest.mark.parametrize(
    "text",
    [
        b"date,RPI\nTransform:,5\n1/1/1959,1\n",  # first header renamed
        b"sasdate,RPI\n1/1/1959,1\n",  # no transform row
        b"sasdate,RPI\nTransform:,5\n1959-01-01,1\n",  # new date format
        b"sasdate,RPI\nTransform:,5\n1/1/1959,abc\n",  # not a number
        b"sasdate,RPI\nTransform:,5\n1/1/1959,1,2\n",  # ragged row
        b"",
    ],
)
def test_fredmd_unexpected_layout_raises(text):
    with pytest.raises(ParseError):
        A.parse(result("2026-08-md.csv", payload=text))


def test_unlabelled_file_name_raises():
    with pytest.raises(ParseError):
        A.parse(result("current.csv", payload=(FIX / "2026-rev-08-md.csv").read_bytes()))


def test_nan_cell_skipped():
    text = b"sasdate,RPI\nTransform:,5\n1/1/1959,NaN\n2/1/1959,1\n"
    rows = A.parse(result("2026-08-md.csv", payload=text)).to_pylist()
    assert [r["period"] for r in rows] == ["1959-02"]
