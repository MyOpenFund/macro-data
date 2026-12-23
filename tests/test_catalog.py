import re
from datetime import date
from pathlib import Path

import pytest

from macro_data.catalog import SERIES_ID_RE, CatalogEntry, Segment, load_catalog

ENTRY = """
[[series]]
series_id = "{sid}"
title = "t"
area = "us"
concept = "c"
unit = "u"
frequency = "Q"
pit_tier = "A"
{segments}
"""
SEG = """
[[series.segment]]
source_code = "{code}"
provider_key = "{key}"
{bounds}
"""


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "c.toml"
    p.write_text(text)
    return p


def entry(sid="us_gdp_real", segments=None):
    segments = segments or [SEG.format(code="alfred", key="GDPC1", bounds="")]
    return ENTRY.format(sid=sid, segments="".join(segments))


def test_load_us_core():
    cat = load_catalog()
    # spec §7 US core list: 14 series (the plan's "15" counted one twice), and the 3 longer ones
    core = [
        e
        for e in cat.entries.values()
        if e.curve_id is None
        and e.area == "us"
        and not e.series_id.startswith(("us_spf_", "us_nowcast_", "us_cleveland_actual_"))
    ]
    assert len(core) == 17
    assert all(re.fullmatch(SERIES_ID_RE, s) for s in cat.entries)
    cpi = cat.entries["us_cpi_core_sa_index"]
    assert cpi.segments == (Segment("alfred", "CPILFESL", None, None),)
    assert cpi.headline_transform == "mom_pct" and cpi.surprise_methods == ("nowcast", "naive")
    assert cpi.release_id == "bls.cpi"


def test_longer_us_series_stay_apart_from_their_modern_sibling():
    # another definition or population: a separate series, never a segment of the modern one
    cat = load_catalog()
    for sid, code, sibling in (
        ("us_cpi_nsa_index", "CPIAUCNS", "us_cpi_sa_index"),
        ("us_ahe_production", "AHETPI", "us_ahe_private"),
        ("us_retail_sales_sic", "RETAIL", "us_retail_sales"),
    ):
        e = cat.entries[sid]
        assert [s.provider_key for s in e.segments] == [code]
        assert len(cat.entries[sibling].segments) == 1
        assert e.pit_tier == "A" and e.release_id == cat.entries[sibling].release_id
        assert e.surprise_methods == ()
    # a monthly change of an unadjusted index is mostly seasonal
    assert cat.entries["us_cpi_nsa_index"].headline_transform == "yoy"
    # discontinued in 2001, still readable today
    assert cat.entries["us_retail_sales_sic"].segments[0].covers(date(2026, 12, 23))


def test_duplicate_series_id_refused(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        load_catalog([write(tmp_path, entry() + entry())])


def test_provider_series_in_two_entries_refused(tmp_path):
    with pytest.raises(ValueError, match="GDPC1"):
        load_catalog([write(tmp_path, entry() + entry(sid="us_gdp_other"))])


def test_overlapping_segments_refused(tmp_path):
    segs = [
        SEG.format(code="philly_rtdsm", key="ROUTPUT", bounds="vintage_to = 1997-06-30"),
        SEG.format(code="alfred", key="GDPC1", bounds="vintage_from = 1997-01-01"),
    ]
    with pytest.raises(ValueError, match="overlap"):
        load_catalog([write(tmp_path, entry(segments=segs))])


def test_segment_for_picks_by_vintage(tmp_path):
    segs = [
        SEG.format(code="philly_rtdsm", key="ROUTPUT", bounds="vintage_to = 1996-12-31"),
        SEG.format(code="alfred", key="GDPC1", bounds="vintage_from = 1997-01-01"),
    ]
    cat = load_catalog([write(tmp_path, entry(segments=segs))])
    assert cat.segment_for("us_gdp_real", date(1990, 5, 1)).source_code == "philly_rtdsm"
    assert cat.segment_for("us_gdp_real", date(2001, 1, 1)).source_code == "alfred"
    assert cat.segment_for("us_gdp_real", date(1996, 12, 31)).provider_key == "ROUTPUT"


def test_segment_gap_raises(tmp_path):
    segs = [SEG.format(code="alfred", key="GDPC1", bounds="vintage_from = 1997-01-01")]
    cat = load_catalog([write(tmp_path, entry(segments=segs))])
    with pytest.raises(KeyError):
        cat.segment_for("us_gdp_real", date(1996, 1, 1))


def test_unknown_source_code_refused(tmp_path):
    segs = [SEG.format(code="dbnomics", key="X", bounds="")]
    with pytest.raises(ValueError, match="dbnomics"):
        load_catalog([write(tmp_path, entry(segments=segs))])


def test_bad_values_refused(tmp_path):
    with pytest.raises(ValueError):
        load_catalog([write(tmp_path, entry(sid="US-GDP"))])
    with pytest.raises(ValueError):
        load_catalog([write(tmp_path, entry().replace('frequency = "Q"', 'frequency = "X"'))])
    with pytest.raises(ValueError, match="unknown"):
        load_catalog([write(tmp_path, entry().replace('unit = "u"', 'unit = "u"\nunits = "v"'))])


def test_generated_entries_added():
    gen = CatalogEntry(
        series_id="us_fredmd_rpi",
        title="RPI",
        area="us",
        concept="income",
        unit="u",
        frequency="M",
        segments=(Segment("fredmd", "md:RPI", None, None),),
        pit_tier="A",
        transform_code=5,
    )
    cat = load_catalog(generated=[gen])
    assert cat.entries["us_fredmd_rpi"].transform_code == 5
    assert cat.provider_series("fredmd", "md:RPI").series_id == "us_fredmd_rpi"


def test_first_release_source_may_overlap(tmp_path):
    segs = [
        SEG.format(code="eurostat", key="HICP", bounds=""),
        SEG.format(code="eurostat_releases", key="hicp_flash", bounds=""),
    ]
    text = entry(sid="ea_hicp", segments=segs).replace(
        'pit_tier = "A"', 'pit_tier = "B"\nfirst_release_source = "eurostat_releases"'
    )
    cat = load_catalog([write(tmp_path, text)])
    e = cat.entries["ea_hicp"]
    assert [s.source_code for s in e.segments] == ["eurostat", "eurostat_releases"]
    assert cat.segment_for("ea_hicp", date(2026, 1, 1)).source_code == "eurostat"
    with pytest.raises(ValueError, match="overlap"):
        load_catalog([write(tmp_path, entry(sid="ea_hicp", segments=segs))])


EXEMPT = """
[series.release_check_exemption]
until = {until}
reason = "{reason}"
"""


def test_release_check_exemption(tmp_path):
    def load(extra):
        text = entry() + extra
        return load_catalog([write(tmp_path, text)]).entries["us_gdp_real"].release_check_exemption

    assert load("") is None
    ex = load(EXEMPT.format(until="2028-01-01", reason="late source"))
    assert (ex.until, ex.reason) == (date(2028, 1, 1), "late source")
    for bad in (
        EXEMPT.format(until="2028-01-01", reason=" "),
        EXEMPT.format(until='"2028-01-01"', reason="x"),
        "\n[series.release_check_exemption]\nuntil = 2028-01-01\n",
        EXEMPT.format(until="2028-01-01", reason="x") + "since = 2020-01-01\n",
    ):
        with pytest.raises(ValueError, match="release_check_exemption"):
            load(bad)


def test_only_euro_unemployment_is_exempt_and_until_its_switch():
    cat = load_catalog()
    exempt = {s: e for s, e in cat.entries.items() if e.release_check_exemption}
    assert set(exempt) == {"ea_unemployment_rate"}
    e = exempt["ea_unemployment_rate"]
    switch = next(s.vintage_from for s in e.segments if s.source_code == "eurostat")
    assert e.release_check_exemption.until == switch == date(2028, 1, 1)
