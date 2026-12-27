import pytest
from test_read import ONE, _store_with_syncs, utc

from macro_data.catalog import load_catalog
from macro_data.search import search_series, stored_series


def ids(query, **kw):
    return [h.series_id for h in search_series(query, **kw)]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("euro area inflation", {"ea_hicp_yoy", "ea_hicp_core_yoy"}),
        ("10 year treasury", {"us_ust_par_10y", "us_ust_real_10y", "us_h15_cmt_10y"}),
        ("German 10-year Bund", {"de_bund_yield_10y"}),
        ("wages", {"us_ahe_private", "us_ahe_production"}),
        ("jobless claims", {"us_initial_claims"}),
        ("cpiaucsl", {"us_cpi_sa_index"}),
        ("U.S. payrolls", {"us_payrolls"}),
        ("eurozone gdp", {"ea_gdp_real", "ea_gdp_qoq", "ea_gdp_yoy"}),
        ("bitcoin", set()),
        ("PMI", set()),
        ("non-farm payrolls", {"us_payrolls"}),
        ("What is the unemployment rate in the euro area", {"ea_unemployment_rate"}),
        ("3 month treasury bill", {"us_ust_par_3m", "us_h15_cmt_3m"}),
        ("wage growth", {"us_ahe_private", "us_ahe_production"}),
        ("headline cpi index", {"us_cpi_sa_index", "us_cpi_nsa_index"}),
    ],
)
def test_questions(query, expected):
    assert set(ids(query)) == expected


def test_published_figures_come_before_forecasts():
    out = ids("us inflation")
    figures = {
        "us_cpi_sa_index", "us_cpi_core_sa_index", "us_cpi_nsa_index",
        "us_pce_price_index", "us_pce_core_price_index",
    }  # fmt: skip
    assert set(out[:5]) == figures and "us_spf_cpi_h2" in out[5:]
    assert not [i for i in out if i.startswith("ea_") or "_ust_real_" in i]
    assert "us_ust_real_10y" in ids("inflation-linked treasury")
    assert "us_payrolls" in ids("US labor market")


def test_every_series_once_and_what_can_be_read_live():
    hits = {h.series_id: h for h in search_series()}
    assert set(hits) == set(load_catalog().entries)
    assert hits["us_cpi_sa_index"].live and hits["us_cpi_sa_index"].release_id == "bls.cpi"
    assert not hits["us_ust_par_10y"].live and not hits["us_spf_rgdp_h2"].live
    assert hits["us_cpi_sa_index"].surprise_methods == ("nowcast", "naive")


def test_a_query_without_a_word_is_refused():
    for blank in ("", "the series", "?"):
        with pytest.raises(ValueError, match="word"):
            search_series(blank)


def test_with_a_store_its_own_catalogue_is_searched(tmp_path):
    with _store_with_syncs(tmp_path, "s", [], [(utc(2026, 1, 1).date(), utc(2026, 1, 1), 1)]) as s:
        hits = search_series("gdp", store=s)
        by_key, by_id = stored_series(s, " gdpc1 "), stored_series(s, "us_gdp_real")
        assert stored_series(s, "CPIAUCSL") is None
    assert [h.series_id for h in hits] == list(ONE.entries) and hits[0].live
    assert hits[0].source_codes == ("alfred",)
    assert by_key == by_id == hits[0]


def test_a_store_without_a_catalogue_knows_nothing(tmp_path):
    with _store_with_syncs(tmp_path, "e", [], []) as s:
        assert search_series("gdp", store=s) == [] and stored_series(s, "GDPC1") is None
