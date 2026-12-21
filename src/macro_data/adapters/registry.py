"""One adapter per source code, shared by the CLI and the standalone module.

``transport`` (tests, or a caller with its own HTTP stack) gives every adapter a client on that
transport at the adapter's own rate; without it each adapter builds its default client.
"""

from __future__ import annotations

import httpx

from macro_data.adapters import (
    calendars,
    eurostat_releases,
    fred,
    fredmd,
    gdpnow,
    nowcast_cleveland,
    philly,
    sdmx,
    treasury,
)
from macro_data.adapters.base import Adapter
from macro_data.archive import RawArchive
from macro_data.catalog import Catalog
from macro_data.http import RateLimitedClient

__all__ = ["CALENDARS", "SOURCES_WITH_ADAPTER", "UnknownSource", "make_adapter"]

SOURCES_WITH_ADAPTER = (
    "alfred",
    "fredmd",
    "treasury",
    "ecb",
    "eurostat",
    "bundesbank",
    "ecb_rtd",
    "philly_rtdsm",
    "philly_spf",
    "bls_calendar",
    "bea_calendar",
    "eurostat_calendar",
    "eurostat_releases",
    "cleveland_nowcast",
    "atlanta_gdpnow",
)
CALENDARS = {"bls_calendar": "bls", "bea_calendar": "bea", "eurostat_calendar": "eurostat"}


class UnknownSource(ValueError):
    """No adapter for this source code in this version."""


def _rate(source_code: str) -> int:
    if source_code in sdmx.RATE_PER_MIN:
        return sdmx.RATE_PER_MIN[source_code]
    if source_code in CALENDARS:
        return calendars.RATE_PER_MIN
    return {
        "alfred": fred.RATE_PER_MIN,
        "fredmd": fredmd.RATE_PER_MIN,
        "treasury": treasury.RATE_PER_MIN,
        "philly_rtdsm": philly.RATE_PER_MIN,
        "philly_spf": philly.RATE_PER_MIN,
        "eurostat_releases": eurostat_releases.RATE_PER_MIN,
        "cleveland_nowcast": nowcast_cleveland.RATE_PER_MIN,
        "atlanta_gdpnow": gdpnow.RATE_PER_MIN,
    }[source_code]


def _adapter(source_code: str, catalog: Catalog, archive: RawArchive | None) -> Adapter:
    if source_code == "treasury":
        return treasury.TreasuryAdapter()
    if source_code in ("ecb", "eurostat", "bundesbank"):
        return sdmx.SdmxAdapter(source_code)
    if source_code == "ecb_rtd":
        return sdmx.EcbRtdAdapter()
    if source_code == "philly_rtdsm":
        return philly.PhillyAdapter()
    if source_code == "philly_spf":
        from macro_data.pipeline import spf_release_dates

        dates = spf_release_dates(archive) if archive is not None else {}
        return philly.PhillyAdapter("philly_spf", release_dates=dates)
    if source_code in CALENDARS:
        return calendars.CalendarAdapter(CALENDARS[source_code])
    if source_code == "eurostat_releases":
        return eurostat_releases.EurostatReleasesAdapter()
    if source_code == "cleveland_nowcast":
        return nowcast_cleveland.ClevelandNowcastAdapter()
    if source_code == "atlanta_gdpnow":
        return gdpnow.GdpNowArchiveAdapter()
    if source_code == "alfred":
        freq = {
            k: catalog.provider_series("alfred", k).frequency for k in catalog.keys_for("alfred")
        }
        return fred.FredAdapter(frequency=freq)
    if source_code == "fredmd":
        return fredmd.FredMdAdapter()
    raise UnknownSource(f"no adapter for source {source_code!r} in this version")


def make_adapter(
    source_code: str,
    catalog: Catalog,
    archive: RawArchive | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> Adapter:
    adapter = _adapter(source_code, catalog, archive)
    if transport is not None:
        adapter._client = RateLimitedClient(
            source_code, rate_per_min=_rate(source_code), transport=transport
        )
    return adapter
