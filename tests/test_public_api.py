import inspect

from macro_data import contracts, read, sources, vocab

SIGNATURES = {
    read.series_asof: "(store, series_id: 'str', as_of: 'datetime', *, allow_tier_c: 'bool' = "
    "False, catalog_as_of: 'datetime | None' = None, divergence_tolerance: 'float' = 0.005) -> "
    "'pa.Table'",
    read.first_release: "(store, series_id: 'str', *, as_of: 'datetime | None' = None, "
    "catalog_as_of: 'datetime | None' = None) -> 'pa.Table'",
    read.vintage_matrix: "(store, series_id: 'str', start: 'date', end: 'date', *, as_of: "
    "'datetime | None' = None, catalog_as_of: 'datetime | None' = None) -> 'pa.Table'",
    read.releases: "(store, start: 'date', end: 'date', *, source_code: 'str | None' = None, "
    "as_of: 'datetime | None' = None) -> 'pa.Table'",
    read.catalog: "(store, *, as_of: 'datetime | None' = None, **filters) -> 'pa.Table'",
    read.surprises: "(store, *, series_id: 'str | None' = None, release_id: 'str | None' = None, "
    "method: 'str', as_of: 'datetime') -> 'pa.Table'",
    contracts.contracts: "() -> 'list[Contract]'",
    sources.sources: "() -> 'list[SourceInfo]'",
    sources.source_info: "(code: 'str') -> 'SourceInfo'",
}


def test_public_api_contract():
    for fn, sig in SIGNATURES.items():
        assert str(inspect.signature(fn)) == sig, fn.__name__
    assert issubclass(read.SegmentDivergence, UserWarning)
    assert issubclass(read.TierCWarning, UserWarning)
    assert issubclass(read.RuleVersionFallback, UserWarning)
    for name in (
        "MACRO_SERIES",
        "MACRO_OBSERVATIONS",
        "MACRO_RELEASES",
        "MACRO_SURPRISES",
        "MACRO_FETCH_LOG",
    ):
        assert getattr(contracts, name).version == "1.0.0"
    for name in (
        "KNOWN_AT_BASES",
        "ESTIMATED_BASES",
        "PIT_TIERS",
        "OBS_STATUSES",
        "REDISTRIBUTION",
        "FREQUENCIES",
        "SURPRISE_METHODS",
        "FETCH_STATUSES",
        "RELEASE_ROUNDS",
        "SOURCE_CODES",
    ):
        assert isinstance(getattr(vocab, name), tuple)
