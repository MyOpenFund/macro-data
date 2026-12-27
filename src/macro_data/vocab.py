"""Closed vocabularies shared by the contracts, the catalogue, the adapters and the build."""

from __future__ import annotations

# How a row's known_at was obtained (spec §6.4). open-data-store allows only two known_at_kind
# values (published, collected); the basis carries the nuance. A consumer that wants the spec's
# "estimated" kind maps release_rule, date_end_of_day, bulletin_date and vintage_month_end to it.
KNOWN_AT_BASES = (
    "release_calendar",  # official calendar time of the release
    "release_rule",  # release date + documented release-time rule (calendar/rules.toml)
    "date_end_of_day",  # date only, no time rule: 23:59:59 in the provider's zone
    "bulletin_date",  # ECB Real-Time Database vintage tagged with an Economic Bulletin date
    "vintage_month_end",  # monthly vintage file: last day of the vintage month, 23:59:59 New York
    "fetch_time",  # our capture time (tier-B change with no matching release, catalogue rows)
    "backfill_fetch",  # first capture of a backfilled tier-C value
    "corrected",  # the provider's date was too early: calendar/date_corrections.toml
)
# Bases that stand for a rule-based (estimated) time rather than an official one.
ESTIMATED_BASES = ("release_rule", "date_end_of_day", "bulletin_date", "vintage_month_end")
PIT_TIERS = ("A", "B", "C")
OBS_STATUSES = ("ok", "provisional", "estimated", "withdrawn")
REDISTRIBUTION = ("open", "restricted", "excluded")
FREQUENCIES = ("D", "W", "M", "Q", "S", "A")  # S = semi-annual
# what "expected" is, in the words to show with a surprise
SURPRISE_METHOD_NOTES = {
    "naive": "a simple statistical forecast from the series' own past, not the analysts' consensus",
    "nowcast": "the last nowcast published before the release (Cleveland Fed, Atlanta Fed GDPNow)",
    "survey": "the median of the Philadelphia Fed's Survey of Professional Forecasters",
}
SURPRISE_METHODS = ("nowcast", "survey", "naive")
EXPECTATION_FLAGS = ("unstable_fit",)  # the fitted model of a naive expectation diverges
FETCH_STATUSES = ("ok", "empty", "not_found", "partial", "error")
REVISION_RISKS = ("low", "normal")
# Round of a release event within one reference period (US GDP advance/second/third, EA flashes).
RELEASE_ROUNDS = ("single", "preliminary_flash", "flash", "advance", "second", "third", "final")
SOURCE_CODES = (
    "alfred",
    "fredmd",
    "philly_rtdsm",
    "philly_spf",
    "ecb",
    "ecb_rtd",
    "ecb_spf",
    "eurostat",
    "eurostat_releases",
    "bundesbank",
    "treasury",
    "fed_h15",
    "cleveland_nowcast",
    "nyfed_nowcast",
    "bls_calendar",
    "bea_calendar",
    "eurostat_calendar",
    "macro_data",
    "atlanta_gdpnow",
)
