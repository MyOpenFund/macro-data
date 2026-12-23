"""Producer-owned open-data-store contracts for macro data (spec §6.3, plan Task 2).

Declared through the entry point group "open_data_store.contracts". Every contract carries the
common bitemporal columns, plus ``known_at_basis`` (how known_at was obtained) and
``rule_version`` (the calendar and build rules that produced it). ``known_at`` is never in a
natural key: open-data-store versions a key by known_at. ``rule_version`` is in the keys of the
observation, release and surprise contracts, so a rule correction publishes new keys and old rows
stay for audit.

Rules the build keeps so that a rerun republishes identical rows (open-data-store refuses a row
whose key and known_at match a published row but whose other columns differ): ``fetch_id`` is
the first fetch that saw the value; any change to how another non-key column is computed is a
new ``rule_version`` (or ``method_version`` for surprises); a row whose known_at is still in the
future at build time is held back until a later run.
"""

from __future__ import annotations

import pyarrow as pa
from open_data_store.contracts.base import Column, Contract
from open_data_store.contracts.standard._common import BITEMPORAL_COLUMNS

from macro_data.vocab import (
    EXPECTATION_FLAGS,
    FETCH_STATUSES,
    FREQUENCIES,
    KNOWN_AT_BASES,
    OBS_STATUSES,
    PIT_TIERS,
    REDISTRIBUTION,
    RELEASE_ROUNDS,
    REVISION_RISKS,
    SURPRISE_METHODS,
)

__all__ = [
    "MACRO_FETCH_LOG",
    "MACRO_OBSERVATIONS",
    "MACRO_RELEASES",
    "MACRO_SERIES",
    "MACRO_SURPRISES",
    "contracts",
]

_VERSION = "1.0.0"
_OWNER = "macro-data"
_LICENCE = "per source: see open-data-store sources table"
_TS = pa.timestamp("us", tz="UTC")
_STR = pa.string()

_COMMON = (
    *BITEMPORAL_COLUMNS,
    Column(
        "known_at_basis",
        pa.string(),
        nullable=False,
        allowed=KNOWN_AT_BASES,
        doc="How known_at was obtained (release_calendar, release_rule, date_end_of_day, ...).",
    ),
    Column(
        "rule_version",
        pa.int32(),
        nullable=False,
        doc="Version of the calendar and build rules that produced known_at.",
    ),
)


def _req(name: str, typ: pa.DataType = _STR, doc: str = "", **kw) -> Column:
    return Column(name, typ, nullable=False, doc=doc, **kw)


def _opt(name: str, typ: pa.DataType = _STR, doc: str = "", **kw) -> Column:
    return Column(name, typ, nullable=True, doc=doc, **kw)


def _contract(name: str, doc: str, columns: tuple[Column, ...], key: tuple[str, ...]) -> Contract:
    return Contract(
        name=name,
        version=_VERSION,
        kind="fact",
        owner=_OWNER,
        licence=_LICENCE,
        columns=(*_COMMON, *columns),
        natural_key=key,
        entity_column_pair=None,
        partition_by=("source_code",),  # as every standard contract: scopes publisher lookups
        doc=doc,
        requires_declared_source=True,
    )


MACRO_SERIES = _contract(
    "macro_series",
    "One provider series x one catalogue version. valid_date = date from which it applies.",
    (
        _req("provider_key", doc="Provider's key: ALFRED id, SDMX key, file column."),
        _req("series_id", doc="Our stable id, <area>_<concept>[_<detail>]."),
        _req("title"),
        _req("area", doc="us, ea, de, ..."),
        _req("concept"),
        _req("unit"),
        _opt("scale", doc="thousands, millions, ... when the provider states one."),
        _req("frequency", allowed=FREQUENCIES),
        _opt("seasonal_adjustment"),
        _opt("transform_code", pa.int16(), doc="FRED-MD/QD transformation code."),
        _req("pit_tier", allowed=PIT_TIERS, doc="Tier of the series' captured part."),
        _opt("tier_b_since", pa.date32(), doc="First capture date of a tier-B series."),
        _opt("release_id"),
        _req("redistribution", allowed=REDISTRIBUTION),
        _opt("terms_url"),
        _opt("segment_from", pa.date32(), doc="First vintage date this provider series serves."),
        _opt("segment_to", pa.date32(), doc="Last vintage date this provider series serves."),
        _opt("headline_transform", doc="mom_pct, diff, qoq_saar, yoy, level."),
        _opt("surprise_methods", doc="Comma list of surprise methods computed for the series."),
        _opt("revision_risk", allowed=REVISION_RISKS),
        _opt("history_source", doc="provider_archive when past values come from the provider."),
        _opt(
            "first_release_source",
            doc="Source code serving first releases beside the revision source (spec §17 S5).",
        ),
    ),
    ("source_code", "provider_key", "valid_date"),
)

MACRO_OBSERVATIONS = _contract(
    "macro_observations",
    "One provider series x one reference period x one vintage. valid_date = period start. "
    "A value unchanged from the previous vintage is not re-emitted; a vintage that drops a period "
    "emits value null, status withdrawn.",
    (
        _req("provider_key"),
        _req("series_id"),
        _req("period", doc="2026-11, 2026Q3, 2026, or 2026-12-18."),
        _req("frequency", allowed=FREQUENCIES),
        _opt("value", pa.float64()),
        _req("status", allowed=OBS_STATUSES),
        _req("pit_tier", allowed=PIT_TIERS),
        _opt("vintage_label", doc="Provider's vintage label (2026-08, ROUTPUT65Q4, ...)."),
        _opt("curve_id"),
        _opt("tenor_months", pa.float64(), doc="Tenor in months; 1.5 for a 6-week bill."),
        _opt(
            "observed_at",
            _TS,
            doc="When a market value was measured (UST par: about 15:30 ET); null otherwise.",
        ),
        Column(
            "initial_backfill",
            pa.bool_(),
            nullable=False,
            doc="True for history carried by a series' first vintage long after its release "
            "(spec §17 S2); first_release excludes it.",
        ),
        _opt(
            "known_at_provider",
            _TS,
            doc="On a corrected row, the time the provider's own date would have given.",
        ),
        _opt(
            "date_correction_id",
            doc="On a corrected row, its entry in calendar/date_corrections.toml.",
        ),
        _req(
            "fetch_id",
            doc="First macro_fetch_log fetch in which this value was seen (stable across reruns).",
        ),
    ),
    ("source_code", "provider_key", "valid_date", "rule_version"),
)

MACRO_RELEASES = _contract(
    "macro_releases",
    "One release event. valid_date = reference period start. A scheduled release is known at "
    "its capture time with released_at null; the row after the release carries released_at. The "
    "series of a release are the macro_series rows with its release_id.",
    (
        _req("release_id"),
        _req("release_name"),
        _req("reference_period"),
        _req("round", allowed=RELEASE_ROUNDS, doc="Release round within the reference period."),
        _opt("scheduled_at", _TS),
        _opt("released_at", _TS),
    ),
    ("source_code", "release_id", "valid_date", "round", "rule_version"),
)

MACRO_SURPRISES = _contract(
    "macro_surprises",
    "One release x one series x one method. valid_date = reference period start; "
    "known_at = released_at; expectation_known_at is strictly before released_at.",
    (
        _req("series_id"),
        _req("reference_period"),
        _req("release_id"),
        _req("round", allowed=RELEASE_ROUNDS, doc="Release round (US GDP advance, second, ...)."),
        _req("released_at", _TS),
        _req("actual", pa.float64()),
        _req("expected", pa.float64()),
        _req("surprise", pa.float64()),
        _opt(
            "surprise_std",
            pa.float64(),
            doc="surprise / scale of the past surprises (standard deviation; robust for naive v2).",
        ),
        _req("method", allowed=SURPRISE_METHODS),
        _req("method_version", pa.int16()),
        _req("expectation_source"),
        _req("expectation_known_at", _TS),
        _opt(
            "expectation_flag",
            allowed=EXPECTATION_FLAGS,
            doc="Why the expectation deserves caution (unstable_fit: the fitted model diverges); "
            "null when nothing to say. Filter on it to drop such rows.",
        ),
        _req("params_json"),
    ),
    (
        "source_code",
        "series_id",
        "valid_date",
        "round",
        "method",
        "method_version",
        "expectation_source",
        "rule_version",
    ),
)

MACRO_FETCH_LOG = _contract(
    "macro_fetch_log",
    "One fetch. valid_date = fetch date (UTC).",
    (
        _req("fetch_id"),
        _opt("provider_key"),
        _req("request", doc="Request parameters as sorted JSON, keys redacted."),
        _req("status", allowed=FETCH_STATUSES),
        _req(
            "payload_bytes",
            pa.int64(),
            doc="Size of the archived answer; independent of the parser, so reruns are stable.",
        ),
        _opt("archive_ref"),
        _opt("payload_sha256"),
    ),
    ("source_code", "fetch_id", "valid_date"),
)


def contracts() -> list[Contract]:
    """Entry point of the "open_data_store.contracts" group."""
    return [MACRO_SERIES, MACRO_OBSERVATIONS, MACRO_RELEASES, MACRO_SURPRISES, MACRO_FETCH_LOG]
