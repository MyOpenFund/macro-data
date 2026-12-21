"""Standalone use: one series end to end, with or without a store (spec TASK-131).

``init_local`` makes a local open-data-store store (DuckDB file catalogue) with every macro
contract approved; ``resolve`` turns a code (a ``series_id``, the FRED key of a catalogue entry,
or any FRED code) into a catalogue entry; ``pull`` fetches, builds, publishes and reads one
series. Without ``write`` it runs in a throwaway store (the no-store profile the MCP calls);
every read goes through ``macro_data.read`` over a real store either way.
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

import httpx
from open_data_store.config import ENV_CATALOG, ENV_DATA_ROOT, StoreConfig

from macro_data.adapters.base import FetchRequest
from macro_data.archive import ARCHIVE_ENV, FetchResult
from macro_data.catalog import Catalog, CatalogEntry
from macro_data.catalog.user import USER_CATALOG_ENV, adhoc_entry
from macro_data.http import HttpError

__all__ = [
    "APPROVED_BY",
    "CAPTURE_SOURCES",
    "PULL_SOURCES",
    "VINTAGE_SOURCES",
    "LocalProfile",
    "UnknownSeries",
    "approve_all",
    "init_local",
    "resolve",
]

APPROVED_BY = "macro-data init"
VINTAGE_SOURCES = ("alfred", "ecb_rtd")  # the provider keeps every vintage: tier A
CAPTURE_SOURCES = ("ecb", "eurostat", "bundesbank")  # history built by capture: C, then B
PULL_SOURCES = VINTAGE_SOURCES + CAPTURE_SOURCES

ENV_FILE = "macro-data.env"
USER_FILE = "user_catalog.toml"
CATALOG_FILE = "catalog.ducklake"
USER_FILE_HEADER = (
    "# macro-data user catalogue: ad-hoc FRED series added by `macro-data pull CODE --write`.\n"
    "# Same format as the packaged catalogue. Editing an entry after a --write pull re-dates\n"
    "# published rows: start a fresh local home instead.\n"
)


class UnknownSeries(KeyError):
    """The code is no catalogue series and not a FRED series (finding ``unknown_fred_series``)."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "unknown series"


@dataclass(frozen=True)
class LocalProfile:
    """Where a store lives: archive, store configuration and (optionally) the user catalogue."""

    home: Path | None
    archive: Path
    store_config: StoreConfig
    user_catalog: Path | None

    @classmethod
    def from_env(cls) -> LocalProfile:
        missing = [n for n in (ENV_DATA_ROOT, ENV_CATALOG, ARCHIVE_ENV) if not os.environ.get(n)]
        if missing:
            raise ValueError(
                f"missing environment variables: {', '.join(missing)} "
                "(run `macro-data init --local DIR`, then `source DIR/macro-data.env`)"
            )
        user = os.environ.get(USER_CATALOG_ENV)
        return cls(
            home=None,
            archive=Path(os.environ[ARCHIVE_ENV]),
            store_config=StoreConfig.from_env(),
            user_catalog=Path(user) if user else None,
        )

    def env_lines(self) -> list[str]:
        values = [
            (ENV_DATA_ROOT, str(self.store_config.data_root)),
            (ENV_CATALOG, self.store_config.catalog),
            (ARCHIVE_ENV, str(self.archive)),
        ]
        if self.user_catalog is not None:
            values.append((USER_CATALOG_ENV, str(self.user_catalog)))
        return [f"export {name}={shlex.quote(value)}" for name, value in values]


def approve_all(cfg: StoreConfig) -> dict[str, int]:
    """Approve the five macro contracts and ``sources`` (idempotent)."""
    from open_data_store.contracts.standard.sources import SOURCES
    from open_data_store.publisher import approve_contract

    from macro_data.contracts import contracts

    counts = {"approved": 0, "already_approved": 0}
    for c in [*contracts(), SOURCES]:
        counts[approve_contract(cfg, c, APPROVED_BY)] += 1
    return counts


def _profile(home: Path) -> LocalProfile:
    home = Path(home).expanduser().resolve()
    return LocalProfile(
        home=home,
        archive=home / "archive",
        store_config=StoreConfig(data_root=home / "store", catalog=str(home / CATALOG_FILE)),
        user_catalog=home / USER_FILE,
    )


def init_local(home: Path, *, approve: bool = True) -> LocalProfile:
    """Create (or reuse) a local home and approve the contracts (``approve=False``: the caller
    runs ``approve_all`` for its counts); files already there are never rewritten."""
    p = _profile(home)
    p.home.mkdir(parents=True, exist_ok=True)
    p.archive.mkdir(exist_ok=True)
    p.store_config.landing.mkdir(parents=True, exist_ok=True)
    p.store_config.lake_data.mkdir(parents=True, exist_ok=True)
    if not p.user_catalog.exists():
        p.user_catalog.write_text(USER_FILE_HEADER, encoding="utf-8")
    env = p.home / ENV_FILE
    if not env.exists():
        env.write_text(
            "# macro-data local store: `source` this file. FRED_API_KEY is exported separately.\n"
            + "\n".join(p.env_lines())
            + "\n",
            encoding="utf-8",
        )
    if approve:
        approve_all(p.store_config)
    return p


def _default_catalog() -> Catalog:
    from macro_data.pipeline import full_catalog

    return full_catalog(None)


def _lookup(code: str, catalog: Catalog) -> CatalogEntry | None:
    raw = code.strip()
    if raw in catalog.entries:
        return catalog.entries[raw]
    try:
        return catalog.provider_series("alfred", raw.upper())
    except KeyError:
        return None


def resolve_with_meta(
    code: str,
    *,
    catalog: Catalog | None = None,
    fetch_meta: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> tuple[CatalogEntry, dict | None, FetchResult | None]:
    """``resolve``, plus the FRED meta row and raw answer when it fetched them."""
    catalog = catalog if catalog is not None else _default_catalog()
    found = _lookup(code, catalog)
    if found is not None:
        return found, None, None
    fred_code = code.strip().upper()
    if not fetch_meta or not fred_code:
        raise UnknownSeries(f"unknown_fred_series: {code!r} is not in the catalogue")
    from macro_data.adapters.registry import make_adapter

    adapter = make_adapter("alfred", catalog, transport=transport)
    try:
        (result,) = list(adapter.fetch(FetchRequest("meta", (fred_code,))))
    except HttpError as exc:
        if exc.status == 400 and "does not exist" in (exc.detail or ""):
            raise UnknownSeries(
                f"unknown_fred_series: {fred_code} is not a FRED series ({exc.detail})"
            ) from exc
        raise
    meta = adapter.parse(result).to_pylist()[0]
    return adhoc_entry(meta), meta, result


def resolve(
    code: str,
    *,
    catalog: Catalog | None = None,
    fetch_meta: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> CatalogEntry:
    """A ``series_id``, the FRED key of a catalogue entry, or else any FRED code (its metadata
    fetched to build an ad-hoc ``xx_fred_*`` entry). ``catalog=None``: the packaged catalogue
    plus the user file."""
    return resolve_with_meta(code, catalog=catalog, fetch_meta=fetch_meta, transport=transport)[0]
