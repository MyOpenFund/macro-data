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
    # spec §7 US core list: 14 series (the plan's "15" counted one twice)
    core = [
        e
        for e in cat.entries.values()
        if e.curve_id is None
        and e.area == "us"
        and not e.series_id.startswith(("us_spf_", "us_nowcast_", "us_cleveland_actual_"))
    ]
    assert len(core) == 14
    assert all(re.fullmatch(SERIES_ID_RE, s) for s in cat.entries)
    cpi = cat.entries["us_cpi_core_sa_index"]
    assert cpi.segments == (Segment("alfred", "CPILFESL", None, None),)
    assert cpi.headline_transform == "mom_pct" and cpi.surprise_methods == ("nowcast", "naive")
    assert cpi.release_id == "bls.cpi"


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
