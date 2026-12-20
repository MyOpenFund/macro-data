"""Adapter interface and raw schemas (plan Task 7).

``fetch`` turns a request into archived-ready ``FetchResult`` objects (no parsing, no store
writes); ``parse`` turns one archived result into a raw table. A provider that changes its format
makes ``parse`` raise ``ParseError``: the run ends in error and nothing is published, never an
empty or partial table.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import pyarrow as pa

from macro_data.archive import FetchResult

__all__ = [
    "ADAPTERS_ENV",
    "Adapter",
    "FetchRequest",
    "MissingKeyError",
    "ParseError",
    "RAW_META_SCHEMA",
    "RAW_OBS_SCHEMA",
    "RAW_RELEASE_DATES_SCHEMA",
    "allowed_adapters",
]

ADAPTERS_ENV = "MACRO_DATA_ADAPTERS"


class ParseError(ValueError):
    """A payload does not have the layout the parser knows."""


class MissingKeyError(RuntimeError):
    """A required API key is not set in the environment."""


RAW_OBS_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("provider_key", pa.string(), nullable=False),
        pa.field("period_start", pa.date32(), nullable=False),
        pa.field("period", pa.string(), nullable=False),
        pa.field("frequency", pa.string(), nullable=False),
        pa.field("value", pa.float64()),
        pa.field("status", pa.string(), nullable=False),
        pa.field("vintage_day", pa.date32()),
        # last day the value stood, when the provider says (ALFRED realtime_end); a gap before the
        # next vintage of the same period means the provider deleted the value then.
        pa.field("vintage_end", pa.date32()),
        pa.field("vintage_label", pa.string()),
        pa.field("curve_id", pa.string()),
        pa.field("tenor_months", pa.float64()),
        pa.field("observed_at", pa.timestamp("us", tz="UTC")),
    ]
)

RAW_META_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("provider_key", pa.string(), nullable=False),
        pa.field("title", pa.string()),
        pa.field("unit", pa.string()),
        pa.field("frequency", pa.string()),
        pa.field("seasonal_adjustment", pa.string()),
        pa.field("redistribution", pa.string(), nullable=False),
    ]
)

RAW_RELEASE_DATES_SCHEMA = pa.schema(
    [
        pa.field("source_code", pa.string(), nullable=False),
        pa.field("provider_release_id", pa.string(), nullable=False),
        pa.field("release_day", pa.date32(), nullable=False),
    ]
)


@dataclass(frozen=True)
class FetchRequest:
    kind: str
    keys: tuple[str, ...]
    start: date | None = None
    end: date | None = None


class Adapter(Protocol):
    source_code: str

    def fetch(self, request: FetchRequest) -> Iterator[FetchResult]: ...

    def parse(self, result: FetchResult) -> pa.Table: ...


def allowed_adapters(env: Mapping[str, str] | None = None) -> list[str]:
    """Adapter source codes enabled by ``MACRO_DATA_ADAPTERS`` (comma-separated; empty = none)."""
    env = os.environ if env is None else env
    raw = env.get(ADAPTERS_ENV, "")
    return sorted({p.strip() for p in raw.split(",") if p.strip()})
