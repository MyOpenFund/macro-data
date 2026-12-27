import dataclasses
import inspect

from macro_data import contracts, live, read, search, sources, standalone, vocab

SIGNATURES = {
    read.series_asof: "(store, series_id: 'str', as_of: 'datetime', *, allow_tier_c: 'bool' = "
    "False, divergence_tolerance: 'float' = 0.005) -> 'pa.Table'",
    read.first_release: "(store, series_id: 'str', *, as_of: 'datetime | None' = None) -> "
    "'pa.Table'",
    read.vintage_matrix: "(store, series_id: 'str', start: 'date', end: 'date', *, as_of: "
    "'datetime | None' = None) -> 'pa.Table'",
    read.known_at_kind_effective: "(basis: 'str') -> 'str'",
    read.releases: "(store, start: 'date', end: 'date', *, source_code: 'str | None' = None, "
    "release_id: 'str | None' = None, as_of: 'datetime | None' = None) -> 'pa.Table'",
    read.calendar_coverage: "(store, *, as_of: 'datetime | None' = None) -> 'pa.Table'",
    read.collect_findings: "() -> 'Iterator[list[ReadFinding]]'",
    search.search_series: "(query: 'str | None' = None, *, store=None) -> 'list[SeriesHit]'",
    search.stored_series: "(store, code: 'str') -> 'SeriesHit | None'",
    live.live_series: "(code: 'str', *, view: 'str' = 'asof', as_of: 'datetime | None' = None, "
    "allow_tier_c: 'bool' = False, transport: 'httpx.BaseTransport | None' = None) -> "
    "'PullResult'",
    live.live_surprises: "(code: 'str', *, as_of: 'datetime | None' = None, transport: "
    "'httpx.BaseTransport | None' = None) -> 'PullResult'",
    live.live_calendar: "(start: 'date', end: 'date', *, release_id: 'str | None' = None, "
    "transport: 'httpx.BaseTransport | None' = None) -> 'LiveCalendar'",
    read.catalog: "(store, *, as_of: 'datetime | None' = None, **filters) -> 'pa.Table'",
    read.surprises: "(store, *, series_id: 'str | None' = None, release_id: 'str | None' = None, "
    "method: 'str', as_of: 'datetime', latest_method_version: 'bool' = False) -> 'pa.Table'",
    read.holds: "(store, series_id: 'str', view: 'str' = 'asof', *, method: 'str | None' = None) "
    "-> 'bool'",
    read.date_corrections: "(series_id: 'str | None' = None) -> 'pa.Table'",
    contracts.contracts: "() -> 'list[Contract]'",
    sources.sources: "() -> 'list[SourceInfo]'",
    sources.source_info: "(code: 'str') -> 'SourceInfo'",
    standalone.init_local: "(home: 'Path', *, approve: 'bool' = True) -> 'LocalProfile'",
    standalone.approve_all: "(cfg: 'StoreConfig') -> 'dict[str, int]'",
    standalone.resolve: "(code: 'str', *, catalog: 'Catalog | None' = None, fetch_meta: 'bool' = "
    "True, transport: 'httpx.BaseTransport | None' = None) -> 'CatalogEntry'",
    standalone.pull: "(code: 'str', *, as_of: 'datetime | None' = None, view: 'str' = 'asof', "
    "vintages: 'tuple[date, date] | None' = None, allow_tier_c: 'bool' = False, profile: "
    "'LocalProfile | None' = None, write: 'bool' = False, transport: 'httpx.BaseTransport | None' "
    "= None) -> 'PullResult'",
}


def test_standalone_dataclasses():
    def names(cls):
        return [f.name for f in dataclasses.fields(cls)]

    assert names(standalone.LocalProfile) == ["home", "archive", "store_config", "user_catalog"]
    assert names(standalone.PullResult) == ["table", "series_id", "entry", "steps", "status"]
    assert names(live.LiveCalendar) == ["table", "coverage", "missing"]
    assert names(read.ReadFinding) == ["code", "detail"]
    assert names(search.SeriesHit) == [
        "series_id", "title", "area", "concept", "unit", "frequency", "seasonal_adjustment",
        "pit_tier", "release_id", "headline_transform", "surprise_methods", "source_codes",
        "live",
    ]  # fmt: skip
    assert issubclass(live.LiveUnsupported, ValueError)
    assert issubclass(standalone.UnknownSeries, KeyError)
    assert standalone.PULL_SOURCES == ("alfred", "ecb_rtd", "ecb", "eurostat", "bundesbank")


def test_public_api_contract():
    for fn, sig in SIGNATURES.items():
        assert str(inspect.signature(fn)) == sig, fn.__name__
    assert issubclass(read.SegmentDivergence, UserWarning)
    assert issubclass(read.TierCWarning, UserWarning)
    assert issubclass(read.TierCWithheldWarning, UserWarning)
    assert issubclass(read.RuleVersionNotPublished, UserWarning)
    assert issubclass(read.DateCorrectedWarning, UserWarning)
    assert issubclass(read.FirstReleaseWithheldWarning, UserWarning)
    assert issubclass(read.FirstReleaseSourceMissingWarning, UserWarning)
    assert set(vocab.SURPRISE_METHOD_NOTES) == set(vocab.SURPRISE_METHODS)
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
        "EXPECTATION_FLAGS",
        "FETCH_STATUSES",
        "RELEASE_ROUNDS",
        "SOURCE_CODES",
    ):
        assert isinstance(getattr(vocab, name), tuple)
