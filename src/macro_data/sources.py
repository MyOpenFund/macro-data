"""Sources this package declares under the ``open_data_store.sources`` entry point.

The flags describe each provider's terms for the operator and for the open-data-store licence
report; they are descriptive, never enforced. ``None`` means the terms do not state the point at
the source level: FRED/ALFRED series can carry a third-party copyright, recorded per series in
``macro_series.redistribution`` (``restricted`` when the series notes contain "Copyright").
One row per code in ``docs/SOURCES.md``.
"""

from __future__ import annotations

from open_data_store.sources import SourceInfo

__all__ = ["source_info", "sources"]

_FRED_TERMS = "https://fred.stlouisfed.org/docs/api/terms_of_use.html"
_FREDMD_PAGE = "https://www.stlouisfed.org/research/economists/mccracken/fred-databases"
_PHILLY_RTDSM = (
    "https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/"
    "real-time-data-set-for-macroeconomists"
)
_PHILLY_SPF = (
    "https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/"
    "survey-of-professional-forecasters"
)
_ECB_POLICY = (
    "https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/"
    "usage_policy.en.html"
)
_EUROSTAT_COPYRIGHT = "https://ec.europa.eu/eurostat/about-us/policies/copyright"
_BUNDESBANK = "https://www.bundesbank.de/en/statistics/time-series-databases"
_TREASURY = (
    "https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics"
)
_CLEVELAND = "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"
CLEVELAND_CITATION = (
    "Inflation Nowcasting. Federal Reserve Bank of Cleveland. "
    "https://doi.org/10.26509/frbc-inflationnowcast"
)

_US_PUBLIC = "US federal government work, public domain"


def sources() -> list[SourceInfo]:
    """Entry point of the "open_data_store.sources" group: one declaration per source code."""
    return [
        SourceInfo(
            code="alfred",
            licence="FRED API terms of use; series keep their owners' copyrights",
            terms_url=_FRED_TERMS,
            attribution="Federal Reserve Bank of St. Louis, FRED/ALFRED",
        ),
        SourceInfo(
            code="fredmd",
            licence="FRED-MD/FRED-QD research files; no licence stated; series keep their "
            "owners' copyrights",
            terms_url=_FREDMD_PAGE,
            attribution="McCracken and Ng, FRED-MD/FRED-QD, Federal Reserve Bank of St. Louis",
        ),
        SourceInfo(
            code="philly_rtdsm",
            licence="Federal Reserve Bank of Philadelphia public research data",
            terms_url=_PHILLY_RTDSM,
            attribution="Real-Time Data Set for Macroeconomists, Federal Reserve Bank of "
            "Philadelphia",
        ),
        SourceInfo(
            code="philly_spf",
            licence="Federal Reserve Bank of Philadelphia public research data",
            terms_url=_PHILLY_SPF,
            attribution="Survey of Professional Forecasters, Federal Reserve Bank of Philadelphia",
        ),
        SourceInfo(
            code="ecb",
            licence="ECB statistics: free reuse with the source cited",
            terms_url=_ECB_POLICY,
            attribution="Source: ECB statistics",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="ecb_rtd",
            licence="ECB statistics: free reuse with the source cited",
            terms_url=_ECB_POLICY,
            attribution="Source: ECB Real-Time Database",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="ecb_spf",
            licence="ECB statistics: free reuse with the source cited",
            terms_url=_ECB_POLICY,
            attribution="Source: ECB Survey of Professional Forecasters",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="eurostat",
            licence="CC BY 4.0",
            terms_url=_EUROSTAT_COPYRIGHT,
            attribution="Source: Eurostat",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="eurostat_releases",
            licence="CC BY 4.0",
            terms_url=_EUROSTAT_COPYRIGHT,
            attribution="Source: Eurostat euro indicators news releases",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="bundesbank",
            licence="Deutsche Bundesbank statistics: reuse with the source cited",
            terms_url=_BUNDESBANK,
            attribution="Source: Deutsche Bundesbank",
        ),
        SourceInfo(
            code="treasury",
            licence=_US_PUBLIC,
            terms_url=_TREASURY,
            attribution="U.S. Department of the Treasury",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="fed_h15",
            licence=_US_PUBLIC,
            terms_url="https://www.federalreserve.gov/releases/h15/",
            attribution="Board of Governors of the Federal Reserve System, H.15",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="cleveland_nowcast",
            licence="CC BY 4.0",
            terms_url=_CLEVELAND,
            attribution=CLEVELAND_CITATION,
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="atlanta_gdpnow",
            licence="Federal Reserve Bank of Atlanta public research data",
            terms_url="https://www.atlantafed.org/cqer/research/gdpnow",
            attribution="GDPNow, Federal Reserve Bank of Atlanta",
        ),
        SourceInfo(
            code="nyfed_nowcast",
            licence="Federal Reserve Bank of New York terms of use",
            terms_url="https://www.newyorkfed.org/research/policy/nowcast",
            attribution="Federal Reserve Bank of New York Staff Nowcast",
        ),
        SourceInfo(
            code="bls_calendar",
            licence=_US_PUBLIC,
            terms_url="https://www.bls.gov/schedule/",
            attribution="U.S. Bureau of Labor Statistics",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="bea_calendar",
            licence=_US_PUBLIC,
            terms_url="https://www.bea.gov/news/schedule",
            attribution="U.S. Bureau of Economic Analysis",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="eurostat_calendar",
            licence="CC BY 4.0",
            terms_url=_EUROSTAT_COPYRIGHT,
            attribution="Source: Eurostat release calendar",
            redistribution=True,
            public_display=True,
        ),
        SourceInfo(
            code="macro_data",
            licence="Computed by macro-data from the declared sources; inputs keep their terms",
            terms_url="https://github.com/MyOpenFund/macro-data",
            attribution="MyOpenFund macro-data",
        ),
    ]


def source_info(code: str) -> SourceInfo:
    """The declaration of one source code; KeyError when it is not declared."""
    for s in sources():
        if s.code == code:
            return s
    raise KeyError(code)
