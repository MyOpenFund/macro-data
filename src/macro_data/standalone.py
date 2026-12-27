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
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pyarrow as pa
from open_data_store.config import ENV_CATALOG, ENV_DATA_ROOT, StoreConfig

from macro_data.adapters.base import FetchRequest
from macro_data.archive import ARCHIVE_ENV, FetchResult
from macro_data.build import Finding
from macro_data.catalog import Catalog, CatalogEntry
from macro_data.catalog.user import USER_CATALOG_ENV, adhoc_entry
from macro_data.http import HttpError
from macro_data.pipeline import StepResult
from macro_data.redact import catalog_secrets, scrub

__all__ = [
    "APPROVED_BY",
    "CAPTURE_SOURCES",
    "PULL_SOURCES",
    "VINTAGE_SOURCES",
    "LocalProfile",
    "PullResult",
    "UnknownSeries",
    "approve_all",
    "init_local",
    "pull",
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


# --- pull --------------------------------------------------------------------------------------

VIEWS = ("asof", "first_release", "vintages")
_FETCH_KIND = {"alfred": "observations", "ecb_rtd": "history"}  # capture sources: "data"


@dataclass(frozen=True)
class PullResult:
    """One pulled series: the read helper's table unchanged, the entry and every step."""

    table: pa.Table
    series_id: str
    entry: CatalogEntry
    steps: list[StepResult]
    status: str


def _served(entry: CatalogEntry) -> tuple[list, list[Finding]]:
    """The segments pull fetches, and a finding per segment it leaves out."""
    served, skipped = [], []
    for s in entry.segments:
        span = f"vintages {s.vintage_from or 'start'} to {s.vintage_to or 'now'}"
        if s.source_code == entry.first_release_source:
            skipped.append(
                Finding(
                    "first_release_source_skipped",
                    f"{s.source_code}:{s.provider_key}",
                    "first releases come from the revision segments (operator commands fetch "
                    f"{s.source_code})",
                )
            )
        elif s.source_code in PULL_SOURCES:
            served.append(s)
        else:
            skipped.append(
                Finding(
                    "segment_skipped",
                    f"{s.source_code}:{s.provider_key}",
                    f"{s.source_code} is not served by pull ({span}): an as_of there reads empty",
                )
            )
    if not served:
        sources_ = sorted({s.source_code for s in entry.segments})
        raise ValueError(
            f"{entry.series_id}: pull serves {', '.join(PULL_SOURCES)}; its sources "
            f"({', '.join(sources_)}) need the operator commands: macro-data fetch, build, "
            "publish (README, Operator use)"
        )
    return served, skipped


def _empty(view: str) -> pa.Table:
    """The read helper's columns with no row (a failed run)."""
    from macro_data import read

    if view == "vintages":
        return pa.table({"period": pa.array([], pa.string())})
    if view == "surprises":
        from macro_data.contracts import MACRO_SURPRISES

        return MACRO_SURPRISES.schema.empty_table()
    return read._table([])


def _read(store, entry, view, as_of, vintages, allow_tier_c) -> tuple[pa.Table, StepResult]:
    from macro_data import read

    res = StepResult("read")
    with read.collect_findings() as said:
        if view == "asof":
            table = read.series_asof(
                store, entry.series_id, as_of or datetime.now(UTC), allow_tier_c=allow_tier_c
            )
        elif view == "first_release":
            table = read.first_release(store, entry.series_id, as_of=as_of)
        elif view == "surprises":  # ``live.live_surprises`` only
            from macro_data.live import _naive_surprises

            table, found = _naive_surprises(store, entry, as_of)
            res.findings.extend(found)
        else:
            table = read.vintage_matrix(store, entry.series_id, *vintages, as_of=as_of)
    res.findings.extend(Finding(f.code, entry.series_id, f.detail) for f in said)
    res.counts = {"rows": table.num_rows}
    return table, res


def _capture_findings(store, served) -> list[Finding]:
    out = []
    for s in served:
        if s.source_code not in CAPTURE_SOURCES:
            continue
        tiers = store.read_asof(
            "macro_observations",
            datetime.now(UTC),
            filters={"source_code": s.source_code, "provider_key": s.provider_key},
            columns=["pit_tier"],
            vintages=True,
        ).column("pit_tier")
        if "B" not in set(tiers.to_pylist()):
            out.append(
                Finding(
                    "capture_source_tier_c",
                    f"{s.source_code}:{s.provider_key}",
                    f"{s.source_code} serves today's values only: a first capture is tier C "
                    "(refused unless allow_tier_c, then today's values, not point-in-time); repeat "
                    "`pull --write` into a local store (or run the daily job) and values seen "
                    "in later captures are tier B",
                )
            )
    return out


@contextmanager
def _open_store(cfg: StoreConfig):
    """``Store.open`` with a readable error when another process holds the file catalogue."""
    from open_data_store.reader import Store

    try:
        store = Store.open(cfg)
    except Exception as exc:  # noqa: BLE001 - duckdb raises its own IOException
        if "lock" in str(exc).lower():
            name = scrub(cfg.catalog, catalog_secrets(cfg.catalog))
            raise ValueError(
                f"store catalogue {name} is in use by another process (a DuckDB file "
                "catalogue admits one process at a time); retry when it has finished"
            ) from exc
        raise
    with store:
        yield store


def _check_writable(cfg: StoreConfig) -> None:
    """Open the catalogue for writing once: a reader or writer in another process holds a lock
    the publisher would hit after the fetches (a DuckDB file catalogue admits one writer and no
    reader beside it)."""
    from open_data_store.lake import connect

    try:
        connect(cfg, read_only=False).close()
    except Exception as exc:  # noqa: BLE001 - duckdb raises its own IOException
        if "lock" in str(exc).lower():
            name = scrub(cfg.catalog, catalog_secrets(cfg.catalog))
            raise ValueError(
                f"store catalogue {name} is in use by another process (a DuckDB file "
                "catalogue admits one process at a time); retry when it has finished"
            ) from exc
        raise


def _run(
    entry: CatalogEntry,
    meta_result: FetchResult | None,
    profile: LocalProfile,
    *,
    view: str,
    as_of: datetime | None,
    vintages: tuple[date, date] | None,
    allow_tier_c: bool,
    backup_dir: Path | None,
    transport: httpx.BaseTransport | None,
    skipped: list[Finding],
    user_paths: list[Path],
    no_calendar: bool = False,
) -> tuple[pa.Table, list[StepResult]]:
    from open_data_store.sources import published_sources

    from macro_data.adapters.registry import make_adapter
    from macro_data.archive import RawArchive
    from macro_data.contracts import MACRO_SERIES, contracts
    from macro_data.pipeline import (
        build_source,
        catalog_table,
        catalog_unchanged,
        fetch,
        full_catalog,
        new_run_id,
        publish,
        publish_store,
    )

    run_id = new_run_id()
    _check_writable(profile.store_config)  # fail before any fetch when the store is busy
    archive = RawArchive(profile.archive)
    resolved = StepResult("resolve", counts={"segments": len(entry.segments)})
    resolved.findings.extend(skipped)
    steps = [resolved]
    empty = _empty(view)
    base = full_catalog(archive, user_paths=user_paths)
    catalog = base if entry.series_id in base.entries else Catalog([*base.entries.values(), entry])
    served, _ = _served(entry)
    if meta_result is not None:
        archive.put(meta_result)
    by_source: dict[str, list[str]] = {}
    for s in served:
        by_source.setdefault(s.source_code, []).append(s.provider_key)
    for source, keys in by_source.items():
        adapter = make_adapter(source, catalog, archive, transport=transport)
        requests = [FetchRequest(_FETCH_KIND.get(source, "data"), tuple(keys))]
        if source == "alfred" and meta_result is None:
            requests.insert(0, FetchRequest("meta", tuple(keys)))
        step = fetch(adapter, requests, archive)
        step.step = f"fetch {source}"
        steps.append(step)
        if step.status == "error":
            return empty, steps
    by_name = {c.name: c for c in contracts()}
    tables: dict = {}
    for source in by_source:
        step = build_source(archive, catalog, source)
        step.step = f"build {source}"
        steps.append(step)
        if step.status == "error":
            return empty, steps
        for name, t in step.tables.items():
            c = by_name[name]
            # one table per contract across sources: publish splits batches by source_code
            tables[c] = pa.concat_tables([tables[c], t]) if c in tables else t
        step.tables = {}
    cfg = profile.store_config
    with _open_store(cfg) as store:
        sync = catalog_table(archive, catalog, now=datetime.now(UTC))
        if not catalog_unchanged(sync, store):
            tables[MACRO_SERIES] = sync
        published = published_sources(store)
    steps.append(
        publish(tables, landing=cfg.landing, run_id=run_id, write=True, published_sources=published)
    )
    if steps[-1].status == "error":
        return empty, steps
    steps.append(publish_store(cfg, run_id, backup_dir=backup_dir))
    if steps[-1].status == "error":
        return empty, steps
    with _open_store(cfg) as store:
        table, read_step = _read(store, entry, view, as_of, vintages, allow_tier_c)
        read_step.findings.extend(_capture_findings(store, served))
    if no_calendar and entry.release_id is not None:
        read_step.findings.append(
            Finding(
                "no_release_calendar",
                entry.series_id,
                f"no {entry.release_id} calendar captured in this store: times come from the "
                "rules; a store whose daily job captured the calendar before a release can date "
                "that release later (the hour, or the day after the vintage day)",
            )
        )
    steps.append(read_step)
    return table, steps


def _run_no_store(entry, meta_result, **kw) -> tuple[pa.Table, list[StepResult]]:
    """``_run`` in a throwaway store, removed at the end."""
    with tempfile.TemporaryDirectory(prefix="macro-data-pull-") as tmp:
        temp = init_local(Path(tmp))
        return _run(entry, meta_result, temp, backup_dir=None, no_calendar=True, **kw)


def pull(
    code: str,
    *,
    as_of: datetime | None = None,
    view: str = "asof",
    vintages: tuple[date, date] | None = None,
    allow_tier_c: bool = False,
    profile: LocalProfile | None = None,
    write: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> PullResult:
    """One series end to end: resolve, fetch its segments, build, publish, read.

    ``write=False`` (the no-store profile): everything runs in a throwaway local store, removed
    at the end; ``profile`` and the store environment are ignored (``MACRO_DATA_USER_CATALOG``
    is read for resolution, never written). ``write=True``: ``profile`` or
    ``LocalProfile.from_env()``; an ad-hoc FRED code is appended to its user catalogue.
    ``transport`` serves every HTTP request (tests, or a caller with its own HTTP stack).

    A failed fetch, build or publish is not raised: ``status`` is ``error`` and ``table`` has the
    read helper's columns and no row. Raised before any store work: ``ValueError`` (arguments,
    an unsupported entry, a busy store), ``UnknownSeries`` (not a catalogue nor a FRED series),
    ``UserCatalogError`` (a malformed or shadowed user catalogue); and, while resolving a code
    that is not in the catalogue (its FRED metadata is fetched), ``HttpError`` (``detail`` keeps
    FRED's message, key scrubbed), ``MissingKeyError`` (no ``FRED_API_KEY``), ``ParseError``.
    """
    from macro_data.catalog.user import append_user
    from macro_data.pipeline import full_catalog, worst

    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}, got {view!r}")
    if view == "vintages" and vintages is None:
        raise ValueError("view='vintages' needs vintages=(start, end)")
    if as_of is not None and (
        not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None
    ):
        raise ValueError("as_of must be timezone-aware")
    if write:
        profile = profile or LocalProfile.from_env()
        user_paths = [profile.user_catalog] if profile.user_catalog else []
        backup = os.environ.get("MACRO_DATA_BACKUP_DIR")
        # the dump convention is for a Postgres catalogue; a local file catalogue has none
        postgres = profile.store_config.catalog.startswith("postgres:")
        backup_dir = Path(backup) if backup and postgres else None
    else:
        env = os.environ.get(USER_CATALOG_ENV)
        user_paths = [Path(env)] if env else []
        backup_dir = None
    base = full_catalog(None, user_paths=user_paths)
    entry, meta, meta_result = resolve_with_meta(code, catalog=base, transport=transport)
    _served_segments, skipped = _served(entry)
    adhoc = entry.series_id not in base.entries
    if write and adhoc and profile.user_catalog is None:
        raise ValueError(
            f"{entry.series_id}: an ad-hoc FRED series needs a user catalogue "
            f"({USER_CATALOG_ENV}); run `macro-data init --local DIR` and source its env file"
        )
    kw = dict(
        view=view,
        as_of=as_of,
        vintages=vintages,
        allow_tier_c=allow_tier_c,
        transport=transport,
        skipped=skipped,
        user_paths=user_paths,
    )
    if write:
        table, steps = _run(entry, meta_result, profile, backup_dir=backup_dir, **kw)
        status = worst(steps)
        if adhoc and status != "error":
            append_user(
                profile.user_catalog,
                entry,
                added=datetime.now(UTC).date(),
                fred_title=(meta or {}).get("title") or entry.title,
            )
    else:
        table, steps = _run_no_store(entry, meta_result, **kw)
        status = worst(steps)
    return PullResult(
        table=table, series_id=entry.series_id, entry=entry, steps=steps, status=status
    )
