"""Command line: ``macro-data <command>`` (spec §5, plan Task 10).

Operator order: ``catalog sync`` → ``fetch`` → ``build`` → ``publish`` (then ``verify``).
Every command is a dry run unless ``--write``. Exit codes: 0 ok, 3 degraded, 1 error (a usage
error refused before any work included, as market-data), 2 argparse usage errors only.
Paths come from the environment: ``MACRO_DATA_ARCHIVE`` (raw archive), ``MACRO_DATA_LANDING``
(landing zone; default: the open-data-store landing of ``OPEN_DATA_STORE_*``), and
``MACRO_DATA_REPORTS`` (a JSON report per run, optional).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from macro_data import RULE_VERSION, __version__
from macro_data.adapters.base import Adapter, FetchRequest, ParseError, allowed_adapters
from macro_data.adapters.calendars import CalendarAdapter
from macro_data.adapters.eurostat_releases import EurostatReleasesAdapter
from macro_data.adapters.fred import FredAdapter
from macro_data.adapters.fredmd import FredMdAdapter
from macro_data.adapters.gdpnow import GdpNowArchiveAdapter
from macro_data.adapters.nowcast_cleveland import ClevelandNowcastAdapter
from macro_data.adapters.philly import PhillyAdapter
from macro_data.adapters.sdmx import EcbRtdAdapter, SdmxAdapter
from macro_data.adapters.treasury import TreasuryAdapter
from macro_data.archive import ArchiveError, RawArchive
from macro_data.build import Finding, build_catalog_rows
from macro_data.catalog import Catalog
from macro_data.contracts import MACRO_OBSERVATIONS, MACRO_SERIES, contracts
from macro_data.pipeline import (
    DEGRADING,
    StepResult,
    backfill,
    build,
    calendar_from_archive,
    exit_code,
    fetch,
    full_catalog,
    new_run_id,
    publish,
    spf_release_dates,
    verify,
    worst,
)
from macro_data.timing import load_rules

LANDING_ENV = "MACRO_DATA_LANDING"
REPORTS_ENV = "MACRO_DATA_REPORTS"
# Where `publish --write` dumps the catalogue before publishing (the store's convention:
# never publish without a dump). Unset: no dump (a laptop or a test store).
BACKUP_ENV = "MACRO_DATA_BACKUP_DIR"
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


class UsageError(Exception):
    pass


def make_adapter(source_code: str, catalog: Catalog, archive: RawArchive | None = None) -> Adapter:
    if source_code == "treasury":
        return TreasuryAdapter()
    if source_code in ("ecb", "eurostat", "bundesbank"):
        return SdmxAdapter(source_code)
    if source_code == "ecb_rtd":
        return EcbRtdAdapter()
    if source_code == "philly_rtdsm":
        return PhillyAdapter()
    if source_code == "philly_spf":
        dates = spf_release_dates(archive) if archive is not None else {}
        return PhillyAdapter("philly_spf", release_dates=dates)
    if source_code in CALENDARS:
        return CalendarAdapter(CALENDARS[source_code])
    if source_code == "eurostat_releases":
        return EurostatReleasesAdapter()
    if source_code == "cleveland_nowcast":
        return ClevelandNowcastAdapter()
    if source_code == "atlanta_gdpnow":
        return GdpNowArchiveAdapter()
    if source_code == "alfred":
        freq = {
            k: catalog.provider_series("alfred", k).frequency for k in catalog.keys_for("alfred")
        }
        return FredAdapter(frequency=freq)
    if source_code == "fredmd":
        return FredMdAdapter()
    raise UsageError(f"no adapter for source {source_code!r} in this version")


def _landing() -> Path:
    if os.environ.get(LANDING_ENV):
        return Path(os.environ[LANDING_ENV])
    from open_data_store.config import StoreConfig

    try:
        return StoreConfig.from_env().landing
    except RuntimeError as exc:
        raise UsageError(f"set {LANDING_ENV} or the open-data-store variables ({exc})") from exc


def _published_sources() -> dict:
    """Source declarations already published in the store (diffed before a ``sources`` batch,
    as market-data does); empty when no store is configured (every declaration is written)."""
    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store
    from open_data_store.sources import published_sources

    try:
        cfg = StoreConfig.from_env()
    except RuntimeError:
        return {}
    with Store.open(cfg) as store:
        return published_sources(store)


def _archive() -> RawArchive:
    try:
        return RawArchive()
    except ArchiveError as exc:
        raise UsageError(str(exc)) from exc


def _check_source(source: str) -> None:
    if source not in SOURCES_WITH_ADAPTER:
        raise UsageError(f"unknown source {source!r}: one of {', '.join(SOURCES_WITH_ADAPTER)}")
    enabled = allowed_adapters()
    if enabled and source not in enabled:
        raise UsageError(f"source {source!r} is not in MACRO_DATA_ADAPTERS ({','.join(enabled)})")


def _report(command: str, results: Sequence[StepResult], run_id: str) -> int:
    status = worst(results)
    doc = {
        "run_id": run_id,
        "command": command,
        "version": __version__,
        "rule_version": RULE_VERSION,
        "finished_at": datetime.now(UTC).isoformat(),
        "status": status,
        "steps": [r.to_dict() for r in results],
    }
    text = json.dumps(doc, indent=2, sort_keys=True, default=str)
    print(text)
    reports = os.environ.get(REPORTS_ENV)
    if reports:
        Path(reports).mkdir(parents=True, exist_ok=True)
        (Path(reports) / f"{run_id}-{command.replace(' ', '-')}.json").write_text(text)
    return exit_code(status)


def _keys(args, catalog: Catalog) -> list[str]:
    if args.keys:
        return list(args.keys)
    if getattr(args, "series_file", None):
        lines = Path(args.series_file).read_text().split()
        return [x for x in lines if x and not x.startswith("#")]
    return catalog.keys_for(args.source)


def cmd_catalog_sync(args, run_id: str) -> list[StepResult]:
    archive = _archive()
    catalog = full_catalog(archive)
    now = datetime.now(UTC)
    redistribution = {}
    if any(True for _ in archive.iter("alfred", kind="meta")):
        meta_adapter = FredAdapter()
        for _ref, r in archive.iter("alfred", kind="meta"):
            row = meta_adapter.parse(r).to_pylist()[0]
            redistribution[("alfred", row["provider_key"])] = row["redistribution"]
    table = build_catalog_rows(
        catalog,
        valid_from=now.date(),
        known_at=now,
        rule_version=RULE_VERSION,
        redistribution=redistribution,
    )
    if getattr(args, "if_changed", False) and _catalog_unchanged(table):
        return [StepResult("catalog sync", counts={"unchanged": table.num_rows})]
    res = publish(
        {MACRO_SERIES: table},
        landing=_landing(),
        run_id=run_id,
        write=args.write,
        published_sources=_published_sources(),
    )
    res.step = "catalog sync"
    return [res]


_CATALOG_VOLATILE = frozenset({"valid_date", "known_at"})


def catalog_rows_equal(new_rows: list[dict], stored_rows: list[dict]) -> bool:
    """The catalogue rows equal the store's latest sync, apart from its date and time."""
    if not stored_rows:
        return False
    latest = max(r["valid_date"] for r in stored_rows)
    cols = sorted(set(new_rows[0]) - _CATALOG_VOLATILE) if new_rows else []

    def norm(rows):
        return sorted(tuple(str(r.get(c)) for c in cols) for r in rows)

    return norm(new_rows) == norm([r for r in stored_rows if r["valid_date"] == latest])


def _catalog_unchanged(table) -> bool:
    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store

    with Store.open(StoreConfig.from_env()) as store:
        if not store.is_published(MACRO_SERIES.table_name):
            return False
        stored = store.read_asof(MACRO_SERIES.table_name, datetime.now(UTC)).to_pylist()
    return catalog_rows_equal(table.to_pylist(), stored)


def cmd_fetch(args, run_id: str) -> list[StepResult]:
    _check_source(args.source)
    archive = _archive()
    catalog = full_catalog(archive)
    adapter = make_adapter(args.source, catalog, archive)
    if args.source == "fredmd":
        index = fetch(adapter, [FetchRequest("index", ("index",))], archive, write=args.write)
        if index.status == "error" or not args.write:
            return [index]
        _ref, latest = list(archive.history("fredmd", "index", "index"))[-1]
        urls = [u for u in adapter.list_files(latest) if _needs_fetch(archive, adapter, u)]
        return [index, fetch(adapter, [FetchRequest("vintage", tuple(urls))], archive)]
    if args.source == "eurostat_releases":
        return _fetch_releases(args, archive, adapter)
    if args.source in DEFAULT_FETCH:
        requests = DEFAULT_FETCH[args.source](args, catalog)
        if not args.write:
            n = sum(len(r.keys) or 1 for r in requests)
            return [StepResult("fetch", counts={"would_fetch": n})]
        return [fetch(adapter, requests, archive, write=True)]
    kind = args.kind or "observations"
    if kind == "release_dates" and not args.keys:
        raise UsageError("--kind release_dates needs --keys <FRED release ids>")
    req = FetchRequest(kind, tuple(_keys(args, catalog)))
    if not args.write:
        res = StepResult("fetch", counts={"would_fetch": len(req.keys)})
        return [res]
    return [fetch(adapter, [req], archive, write=True)]


RELEASES_FROM = "2015-01-01"


def _fetch_releases(args, archive: RawArchive, adapter) -> list[StepResult]:
    """Feed pages (``--keys`` page numbers, default the newest page), then every listed release
    of a read type since 2015 not yet archived, oldest first: each release is a new vintage of
    its period, and the build keeps history append-only in fetch order."""
    pages = tuple(args.keys or ("1",))
    if not args.write:
        return [StepResult("fetch", counts={"would_fetch_pages": len(pages)})]
    index = fetch(adapter, [FetchRequest("index", pages)], archive, write=True)
    if index.status == "error":
        return [index]
    listed: dict[str, datetime] = {}
    for _ref, r in archive.iter("eurostat_releases", kind="index"):
        try:
            rows = adapter.parse(r).to_pylist()
        except ParseError:
            continue
        for row in rows:
            if row["release_type"] and row["published"].date().isoformat() >= RELEASES_FROM:
                listed[row["release_code"]] = row["published"]
    have = set(archive.request_keys("eurostat_releases", "release_page")) | set(
        archive.request_keys("eurostat_releases", "release_pdf")
    )
    todo = tuple(c for c, _ in sorted(listed.items(), key=lambda kv: kv[1]) if c not in have)
    return [index, fetch(adapter, [FetchRequest("release", todo)], archive)]


def _rtdsm_files(catalog: Catalog) -> list[str]:
    """RTDSM workbook per catalogued variable: quarterly vintages of quarterly data."""
    return [k.lower() + "qvqd" for k in catalog.keys_for("philly_rtdsm")]


def _years(args) -> tuple[str, ...]:
    """``--keys`` years, else the current and the previous year: the 31 December point is
    published after midnight UTC, and a late revision of last year is still captured."""
    if args.keys:
        return tuple(args.keys)
    year = datetime.now(UTC).year
    return (str(year - 1), str(year))


# Default requests per source (``--keys`` narrows them where keys make sense).
DEFAULT_FETCH = {
    "treasury": lambda a, c: [FetchRequest("par", _years(a)), FetchRequest("real", _years(a))],
    "ecb": lambda a, c: [FetchRequest("data", tuple(a.keys or c.keys_for("ecb")))],
    "eurostat": lambda a, c: [FetchRequest("data", tuple(a.keys or c.keys_for("eurostat")))],
    "bundesbank": lambda a, c: [FetchRequest("data", tuple(a.keys or c.keys_for("bundesbank")))],
    "ecb_rtd": lambda a, c: [FetchRequest("history", tuple(a.keys or c.keys_for("ecb_rtd")))],
    "philly_rtdsm": lambda a, c: [
        FetchRequest(
            "rtdsm", tuple(a.keys or (k.lower() + "qvqd" for k in c.keys_for("philly_rtdsm")))
        )
    ],
    "philly_spf": lambda a, c: [
        FetchRequest("release_dates", ("spf-release-dates",)),
        FetchRequest("spf", tuple(a.keys or ("medianlevel",))),
    ],
    # one key: the adapter fetches its calendar file(s); a request without keys fetches nothing
    "cleveland_nowcast": lambda a, c: [
        FetchRequest(k, (k,)) for k in (a.keys or ("month", "quarter", "year"))
    ],
    "atlanta_gdpnow": lambda a, c: [FetchRequest("workbook", ("workbook",))],
    "bls_calendar": lambda a, c: [FetchRequest("calendar", ("all",))],
    "bea_calendar": lambda a, c: [FetchRequest("calendar", ("all",))],
    "eurostat_calendar": lambda a, c: [FetchRequest("calendar", ("all",))],
}


def _needs_fetch(archive: RawArchive, adapter, url: str) -> bool:
    """A vintage file is fetched when never archived, or when its newest archived copy does not
    parse (a truncated download or an error page is superseded, never patched)."""
    name = url.rsplit("/", 1)[-1]
    history = list(archive.history("fredmd", name, "vintage"))
    if not history:
        return True
    try:
        adapter.parse(history[-1][1])
    except ParseError:
        return True
    return False


def cmd_backfill(args, run_id: str) -> list[StepResult]:
    _check_source(args.source)
    if args.source != "alfred":
        raise UsageError("backfill supports --source alfred")
    archive = _archive()
    catalog = full_catalog(archive)
    keys = _keys(args, catalog)
    if not args.write:
        from macro_data.pipeline import complete_keys

        done = complete_keys(archive, "alfred")
        return [StepResult("backfill", counts={"todo": len([k for k in keys if k not in done])})]
    return [backfill(make_adapter("alfred", catalog), keys, archive)]


def _build(args) -> StepResult:
    _check_source(args.source)
    archive = _archive()
    catalog = full_catalog(archive)
    adapters = {args.source: make_adapter(args.source, catalog, archive)}
    rules = load_rules()
    calendar = None if args.source in CALENDARS else calendar_from_archive(archive, catalog, rules)
    return build(
        archive, catalog, rules, adapters, source_code=args.source, release_calendar=calendar
    )


def cmd_build(args, run_id: str) -> list[StepResult]:
    res = _build(args)
    if res.status == "error":
        return [res]
    by_name = {c.name: c for c in contracts()}
    tables = {by_name[name]: t for name, t in res.tables.items()}
    landing = _landing()
    published = _published_sources()
    return [
        res,
        publish(
            tables, landing=landing, run_id=run_id, write=args.write, published_sources=published
        ),
    ]


def cmd_publish(args, run_id: str) -> list[StepResult]:
    from open_data_store.config import StoreConfig
    from open_data_store.publisher import publish_pending

    res = StepResult("publish store")
    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        raise UsageError(str(exc)) from exc
    tables = sorted({c.table_name for c in contracts()} | {"sources_v1"})
    if not args.write:
        res.counts = {"tables": len(tables)}
        return [res]
    backup_dir = os.environ.get(BACKUP_ENV)
    if backup_dir and not getattr(args, "skip_backup", False):
        from macro_data.backup import BackupError, dump_catalog

        try:
            dump_catalog(cfg.catalog, Path(backup_dir))
        except BackupError as exc:  # the store convention: never publish without a dump
            res.findings.append(Finding("backup_failed", "pg_dump", str(exc)))
            res.worsen("error")
            return [res]
    rep = publish_pending(cfg, run_id=run_id, tables=tables)
    res.counts = {"exit_code": rep.exit_code}
    if rep.exit_code == 3:
        res.worsen("degraded")
    elif rep.exit_code != 0:
        res.worsen("error")
    return [res]


def cmd_verify(args, run_id: str) -> list[StepResult]:
    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store

    res = _build(args)
    if res.status == "error":
        return [res]
    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        raise UsageError(str(exc)) from exc
    with Store.open(cfg) as store:
        return [res, verify(res.tables[MACRO_OBSERVATIONS.name], store, source_code=args.source)]


def cmd_surprises(args, run_id: str) -> list[StepResult]:
    """Surprises from the store's published data; a landing batch with ``--write``."""
    from datetime import date as _date

    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store

    from macro_data.contracts import MACRO_SURPRISES
    from macro_data.surprises import compute_surprises, new_rows_only

    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        raise UsageError(str(exc)) from exc
    since = _date.fromisoformat(args.since) if args.since else None
    res = StepResult("surprises")
    with Store.open(cfg) as store:
        out = compute_surprises(store, full_catalog(_archive()), since=since)
        published = (
            store.read_asof(MACRO_SURPRISES.table_name, vintages=True)
            if store.is_published(MACRO_SURPRISES.table_name)
            else MACRO_SURPRISES.schema.empty_table()
        )
    fresh = new_rows_only(out.table, published)
    res.counts = {"computed": out.table.num_rows, "new": fresh.num_rows}
    out = type(out)(fresh, out.findings)
    res.findings.extend(out.findings)
    if any(f.code in DEGRADING for f in out.findings):
        res.worsen("degraded")
    if not out.table.num_rows:
        return [res]
    pub = publish(
        {MACRO_SURPRISES: out.table},
        landing=_landing(),
        run_id=run_id,
        write=args.write,
        published_sources=_published_sources(),
    )
    return [res, pub]


def cmd_daily(args, run_id: str) -> list[StepResult]:
    """The daily job: every enabled source, publish, surprises, verdict, report, ntfy."""
    from argparse import Namespace

    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store

    from macro_data import read as rd
    from macro_data.adapters.calendars import CONTACT_ENV
    from macro_data.daily import DAILY_SOURCES, NTFY_ENV, run_daily

    if args.check:
        return [_daily_check()]
    enabled = allowed_adapters() or list(DAILY_SOURCES)
    # The catalogue sync runs after the fetches (new FRED metadata) and before the first publish.
    sources = [*(s for s in DAILY_SOURCES if s in enabled), "catalog"]

    def run_step(source: str) -> list[StepResult]:
        if source == "catalog":  # the store must know every catalogued series before surprises
            return cmd_catalog_sync(Namespace(write=args.write, if_changed=True), run_id)
        if source == "bls_calendar" and not os.environ.get(CONTACT_ENV):
            # BLS refuses anonymous clients; without a contact the calendar is skipped, noted
            return [
                StepResult(
                    "bls_calendar", findings=[Finding("skipped", CONTACT_ENV, "contact not set")]
                )
            ]
        a = Namespace(source=source, write=args.write, keys=None, series_file=None, kind=None)
        steps = cmd_fetch(a, run_id)
        return steps + cmd_build(a, run_id)

    dumped = False

    def publish_store() -> StepResult:
        # One pg_dump per run: the second publish (surprises) skips it only after a dump that
        # succeeded; after a failed dump it dumps again, and publishes nothing if that fails.
        nonlocal dumped
        step = cmd_publish(Namespace(write=args.write, skip_backup=dumped), run_id)[0]
        failed = any(f.code == "backup_failed" for f in step.findings)
        dumped = dumped or (args.write and not failed)
        return step

    def surprises(since) -> list[StepResult]:
        return cmd_surprises(Namespace(since=since.isoformat(), write=args.write), run_id)

    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        raise UsageError(str(exc)) from exc

    def releases() -> list[dict]:
        with Store.open(cfg) as store:
            if not store.is_published("macro_releases_v1"):
                return []
            return store.read_asof("macro_releases_v1").to_pylist()

    def first_print_days(series_id: str) -> set:
        with Store.open(cfg) as store:
            try:
                rows = rd.first_release(store, series_id).to_pylist()
            except KeyError:
                return set()
        return {r["known_at"].date() for r in rows}

    report = run_daily(
        datetime.now(UTC),
        run_step=run_step,
        publish_store=publish_store,
        surprises=surprises,
        releases=releases,
        first_print_days=first_print_days,
        sources=sources,
        reports_dir=os.environ.get(REPORTS_ENV),
        ntfy_url=os.environ.get(NTFY_ENV),
        record=args.write,
        secrets=_catalog_secrets(cfg.catalog),
    )
    summary = StepResult("daily", report.status)
    summary.counts = {
        "expected_releases": len(report.expected_releases),
        "missing_releases": len(report.missing_releases),
    }
    summary.findings = [
        Finding("missing_release", r["release_id"], r["at"]) for r in report.missing_releases
    ]
    return [*report.steps, summary]


def _catalog_secrets(catalog: str) -> list[str]:
    """The catalogue password, to strip from every text the daily run writes or sends."""
    from macro_data.backup import BackupError, libpq_params

    try:
        pw = libpq_params(catalog).get("password")
    except BackupError:
        return []
    return [pw] if pw else []


def _daily_check() -> StepResult:
    """Configuration check without network: archive, landing, store, keys, ntfy."""
    import shutil

    from open_data_store.config import StoreConfig

    from macro_data.adapters.calendars import CONTACT_ENV
    from macro_data.adapters.fred import KEY_ENV

    res = StepResult("daily --check")
    notes = []
    for name in (CONTACT_ENV, "NTFY_URL", REPORTS_ENV, BACKUP_ENV):
        if not os.environ.get(name):
            notes.append(Finding("check", name, "not set"))
    if not os.environ.get(KEY_ENV):  # ALFRED and FRED-MD cannot run without it
        res.findings.append(Finding("check_failed", KEY_ENV, "not set"))
        res.worsen("error")
    if os.environ.get(BACKUP_ENV) and not shutil.which("pg_dump"):
        res.findings.append(Finding("check_failed", "pg_dump", "not on PATH"))
        res.worsen("error")
    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        from macro_data.daily import scrub

        res.findings.append(Finding("check_failed", "store", scrub(str(exc))))
        res.worsen("error")
        cfg = None
    if cfg is not None and os.environ.get(BACKUP_ENV):
        from macro_data.backup import BackupError, libpq_params

        try:
            libpq_params(cfg.catalog)  # the dump needs a Postgres keyword catalogue
        except BackupError as exc:
            res.findings.append(Finding("check_failed", "pg_dump", str(exc)))
            res.worsen("error")
    _archive()
    _landing()
    res.findings.extend(notes)
    res.counts = {"unset": len(notes)}
    return res


def cmd_acceptance(args, run_id: str) -> list[StepResult]:
    """Spec §11 acceptance checks on the configured store; exit 1 when one fails."""
    from open_data_store.config import StoreConfig
    from open_data_store.reader import Store

    from macro_data.acceptance import run as run_checks

    try:
        cfg = StoreConfig.from_env()
    except RuntimeError as exc:
        raise UsageError(str(exc)) from exc
    with Store.open(cfg) as store:
        checks = run_checks(store)
    res = StepResult("acceptance")
    for c in checks:
        res.findings.append(Finding("passed" if c.passed else "failed", c.name, c.detail))
        if not c.passed:
            res.worsen("error")
    res.counts = {"passed": sum(c.passed for c in checks), "checks": len(checks)}
    return [res]


def cmd_report(args, run_id: str) -> list[StepResult]:
    return [_build(args)]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="macro-data", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    cat = sub.add_parser("catalog", help="catalogue commands")
    catsub = cat.add_subparsers(dest="catalog_command", required=True)
    sync = catsub.add_parser("sync", help="write the macro_series batch")
    sync.add_argument("--write", action="store_true")
    sync.set_defaults(func=cmd_catalog_sync, name="catalog sync")

    for name, func, help_ in (
        ("fetch", cmd_fetch, "fetch and archive provider answers"),
        ("backfill", cmd_backfill, "resumable full fetch (ALFRED)"),
        ("build", cmd_build, "build tables from the archive and write landing batches"),
        ("verify", cmd_verify, "rebuild from the archive and compare with the store"),
        ("report", cmd_report, "dry-run build and print its findings"),
    ):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--source", required=True)
        sp.add_argument("--write", action="store_true")
        if name in ("fetch", "backfill"):
            sp.add_argument("--keys", nargs="*")
            sp.add_argument("--series-file")
        if name == "fetch":
            sp.add_argument("--kind", choices=("observations", "meta", "release_dates"))
        sp.set_defaults(func=func, name=name)

    acc = sub.add_parser("acceptance", help="spec acceptance checks on the store")
    acc.set_defaults(func=cmd_acceptance, name="acceptance")

    dly = sub.add_parser("daily", help="the daily job (fetch, build, publish, surprises)")
    dly.add_argument("--write", action="store_true")
    dly.add_argument("--check", action="store_true", help="check the configuration only")
    dly.set_defaults(func=cmd_daily, name="daily")

    sur = sub.add_parser("surprises", help="compute macro surprises from the store")
    sur.add_argument("--since", help="only releases on or after this date (YYYY-MM-DD)")
    sur.add_argument("--write", action="store_true")
    sur.set_defaults(func=cmd_surprises, name="surprises")

    pub = sub.add_parser("publish", help="run the open-data-store publisher on macro tables")
    pub.add_argument("--write", action="store_true")
    pub.set_defaults(func=cmd_publish, name="publish")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)  # argparse exits 2 on a usage error
    run_id = new_run_id()
    try:
        results = args.func(args, run_id)
    except UsageError as exc:  # refused before any work: 1, as market-data; argparse keeps 2
        print(f"macro-data: {exc}", file=sys.stderr)
        return 1
    except (ArchiveError, ParseError) as exc:
        print(f"macro-data: error: {exc}", file=sys.stderr)
        return 1
    return _report(args.name, results, run_id)


if __name__ == "__main__":
    sys.exit(main())
