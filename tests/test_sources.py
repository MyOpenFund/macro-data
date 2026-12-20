import pytest
from open_data_store.sources import SourceInfo

from macro_data.sources import source_info, sources
from macro_data.vocab import SOURCE_CODES

CLEVELAND_CITATION = (
    "Inflation Nowcasting. Federal Reserve Bank of Cleveland. "
    "https://doi.org/10.26509/frbc-inflationnowcast"
)


def test_every_source_code_declared():
    codes = [s.code for s in sources()]
    assert len(codes) == len(set(codes))
    assert set(codes) == set(SOURCE_CODES)
    assert all(isinstance(s, SourceInfo) for s in sources())


def test_terms_urls_https():
    for s in sources():
        assert s.terms_url.startswith("https://"), s.code


def test_cleveland_licence():
    s = source_info("cleveland_nowcast")
    assert s.licence == "CC BY 4.0"
    assert s.redistribution is True
    assert s.attribution == CLEVELAND_CITATION


def test_alfred_redistribution_unstated():
    # per-series restriction (third-party copyright) lives in macro_series.redistribution
    assert source_info("alfred").redistribution is None


def test_unknown_code_raises():
    with pytest.raises(KeyError):
        source_info("dbnomics")
