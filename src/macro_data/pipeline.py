"""Pipeline steps: fetch → build → publish to landing → verify (spec §5, plan Task 10).

Each step returns a ``StepResult`` with a status (``ok``, ``degraded``, ``error``), counts and
findings. Nothing is written unless ``write=True``. The raw archive is the only state: a run that
dies mid-fetch leaves what it fetched archived; the build uses complete fetches only, and the
next ``backfill`` resumes with the provider series that have no complete fetch yet.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import pyarrow as pa
import pyarrow.compute as pc
from open_data_store.contracts.base import Contract
from open_data_store.contracts.rules import BatchInvalid, conform
from open_data_store.contracts.standard.sources import SOURCES
from open_data_store.sources import SourceInfo, sources_table
from open_data_store.writer.batch import write_batch

from macro_data import RULE_VERSION
from macro_data.adapters.base import Adapter, FetchRequest, MissingKeyError, ParseError
from macro_data.adapters.fredmd import generated_entries_all
from macro_data.archive import ArchiveError, FetchResult, RawArchive
from macro_data.build import (
    CALENDAR_SOURCES,
    BuildResult,
    Finding,
    _complete,
    _groups,
    build_observations,
    build_releases,
    calendar_times,
)
from macro_data.catalog import Catalog, load_catalog
from macro_data.catalog.user import USER_CATALOG_ENV, check_shadowed, load_user
from macro_data.contracts import MACRO_FETCH_LOG, MACRO_OBSERVATIONS, MACRO_RELEASES
from macro_data.http import HttpError
from macro_data.redact import catalog_secrets, scrub, scrub_findings
from macro_data.sources import sources
from macro_data.timing import ReleaseRule

__all__ = [
    "PRODUCER",
    "StepResult",
    "backfill",
    "build",
    "build_fetch_log",
    "exit_code",
    "fetch",
    "fetch_new_vintages",
    "full_catalog",
    "new_run_id",
    "publish",
    "verify",
]

PRODUCER = "macro-data"
FETCH_LOG_RULE_VERSION = 1
Status = Literal["ok", "degraded", "error"]
EXIT = {"ok": 0, "degraded": 3, "error": 1}
_RANK = {"ok": 0, "degraded": 1, "error": 2}
# Findings that make a step degraded rather than ok.
DEGRADING = frozenset(
    {
        "vintage_date_mismatch",
        "unscheduled_revision",
        "unknown_series",
        "incomplete_fetch",
        "provider_history_changed",
        "revised_vintage_file",
        "revised_vintage_not_applied",
        "superseded_bad_payload",
        "calendar_time_refused",
        "duplicate_vintage_member",
        "unreadable_release",
        "calendar_no_mapped_event",
        "catalog_not_published",
        "series_not_in_store",
        "date_correction_unmatched",
        "known_before_release",
    }
)


@dataclass
class StepResult:
    step: str
    status: Status = "ok"
    counts: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    batches: list[str] = field(default_factory=list)
    tables: dict[str, pa.Table] = field(default_factory=dict, repr=False)

    def worsen(self, status: Status) -> None:
        if _RANK[status] > _RANK[self.status]:
            self.status = status

    def to_dict(self) -> dict:
        return {
            "step": self.step,
            "status": self.status,
            "counts": dict(sorted(self.counts.items())),
            "findings": [f.__dict__ for f in self.findings],
            "batches": list(self.batches),
        }


def worst(results: Iterable[StepResult]) -> Status:
    out: Status = "ok"
    for r in results:
        if _RANK[r.status] > _RANK[out]:
            out = r.status
    return out


def exit_code(status: Status) -> int:
    return EXIT[status]


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]


def fetch(
    adapter: Adapter, requests: Sequence[FetchRequest], archive: RawArchive, *, write: bool = True
) -> StepResult:
    """Fetch every key of every request, archiving each answer (only with ``write``).

    A key that fails (HTTP gave up, unparseable answer) ends the step in error; an HTTP failure
    or a missing key stops the remaining keys (a provider refusing us is not hammered further).
    """
    res = StepResult("fetch")
    for req in requests:
        for key in req.keys:
            one = FetchRequest(req.kind, (key,), req.start, req.end)
            if not _fetch_key(res, adapter, key, adapter.fetch(one), archive if write else None):
                return res
    return res


def _fetch_key(
    res: StepResult,
    adapter: Adapter,
    key: str,
    answers: Iterable[FetchResult],
    archive: RawArchive | None,
) -> bool:
    """Archive and check the answers for one key; False when the remaining keys must wait."""
    try:
        for r in answers:
            if archive is not None:
                archive.put(r)
            res.counts["fetched"] = res.counts.get("fetched", 0) + 1
            if r.kind == "vintage" and hasattr(adapter, "check"):
                adapter.check(r)
            elif r.kind != "index":
                adapter.parse(r)  # a layout change fails here, payload kept archived
    except (HttpError, MissingKeyError) as exc:
        res.findings.append(Finding("fetch_failed", key, str(exc)))
        res.worsen("error")
        return False
    except ParseError as exc:
        res.findings.append(Finding("parse_error", key, str(exc)))
        res.worsen("error")
    return True


# A vintage date can be listed before its observations are served: a series is fetched again until
# this many days after its last vintage date.
SETTLE_DAYS = 2
# FRED can rewrite the past without a new vintage date: every series is fetched in full this often.
FULL_FETCH_DAYS = 30


def fetch_new_vintages(
    adapter,
    keys: Sequence[str],
    archive: RawArchive,
    *,
    now: datetime | None = None,
    settle_days: int = SETTLE_DAYS,
    full_fetch_days: int = FULL_FETCH_DAYS,
) -> StepResult:
    """Fetch the ALFRED series that have a vintage date the archive lacks; the others are counted
    (``unchanged``) and nothing is archived for them, their vintages being dated by FRED itself.
    Without a complete, readable and recent enough archived fetch, a series is fetched."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    res = StepResult("fetch", counts={"fetched": 0, "unchanged": 0})
    for key in keys:
        known = _known_vintages(adapter, archive, key, now, settle_days, full_fetch_days)
        before = res.counts["fetched"], len(res.findings)
        answers = (
            adapter.fetch(FetchRequest("observations", (key,)))
            if known is None
            else adapter.observations_unless(key, known)
        )
        if not _fetch_key(res, adapter, key, answers, archive):
            return res
        if (res.counts["fetched"], len(res.findings)) == before:
            res.counts["unchanged"] += 1
    return res


def _known_vintages(
    adapter, archive: RawArchive, key: str, now: datetime, settle_days: int, full_fetch_days: int
) -> set[date] | None:
    """Vintage dates of the newest fetch of a series, when that fetch can stand for today's."""
    groups: dict[str, list[tuple[str, FetchResult]]] = {}
    for ref, r in archive.iter_headers(adapter.source_code, "observations", key):
        groups.setdefault(r.request.get("fetch_group", ref), []).append((ref, r))
    if not groups:
        return None
    group, pages = max(groups.items(), key=lambda g: g[1][0][1].fetched_at)
    at = min(r.fetched_at for _, r in pages)
    if not _complete([r for _, r in pages]) or now - at > timedelta(days=full_fetch_days):
        return None
    try:
        for ref, _ in pages:
            adapter.parse(archive.get(ref))
        dates = {
            d
            for ref, r in archive.iter_headers(adapter.source_code, "vintagedates", key)
            if r.request.get("fetch_group") == group
            for d in adapter.parse(archive.get(ref))["vintage_day"].to_pylist()
        }
    except (ParseError, ArchiveError):  # unreadable, or a payload file is lost: fetched again
        return None
    if not dates or at.date() <= max(dates) + timedelta(days=settle_days):
        return None
    return dates


def complete_keys(archive: RawArchive, source_code: str) -> set[str]:
    """Provider keys with at least one complete fetch in the archive."""
    return {
        pages[0].request_key
        for _fid, pages, _refs in _groups(archive, source_code)
        if _complete(pages)
    }


def backfill(
    adapter: Adapter, keys: Sequence[str], archive: RawArchive, *, kind: str = "observations"
) -> StepResult:
    """Fetch the keys that have no complete fetch archived yet, in order; resumable."""
    done = complete_keys(archive, adapter.source_code)
    todo = [k for k in keys if k not in done]
    res = fetch(adapter, [FetchRequest(kind, tuple(todo))], archive, write=True)
    res.step = "backfill"
    res.counts["skipped_done"] = len(keys) - len(todo)
    return res


def full_catalog(
    archive: RawArchive | None = None,
    paths: Sequence[Path] | None = None,
    *,
    user_paths: Sequence[Path] | None = None,
) -> Catalog:
    """Packaged catalogue plus every FRED-MD/QD column seen in any archived vintage file (a
    mnemonic dropped from a later vintage keeps its history); the newest file's entry wins. An
    unreadable file is skipped here (the build reports it).

    Plus the user catalogue (``user_paths``; default: the file named by
    ``MACRO_DATA_USER_CATALOG``, none when unset). A user entry the packaged or generated
    catalogue already covers raises ``UserCatalogError``."""
    generated = []
    if archive is not None:
        # oldest first, so a later vintage's entry (title, transform code) replaces an older one
        by_id: dict[str, tuple] = {}
        for _ref, r in archive.iter("fredmd", kind="vintage"):
            try:
                entries = generated_entries_all(r)
            except ParseError:
                continue
            for label, e in entries:
                have = by_id.get(e.series_id)
                if have is None or (label, r.fetched_at) >= have[0]:
                    by_id[e.series_id] = ((label, r.fetched_at), e)
        generated = [e for _, e in sorted(by_id.values(), key=lambda x: x[1].series_id)]
    if user_paths is None:
        env = os.environ.get(USER_CATALOG_ENV)
        user_paths = [Path(env)] if env else []
    base = load_catalog(paths, generated=generated)
    user: list = []
    for p in user_paths:
        entries = load_user(Path(p))
        check_shadowed([*base.entries.values(), *user], entries, source=Path(p))
        user.extend(entries)
    if not user:
        return base
    return load_catalog(paths, generated=[*generated, *user])


def calendar_from_archive(
    archive: RawArchive, catalog: Catalog, rules: Sequence[ReleaseRule]
) -> dict[tuple[str, date], datetime]:
    """Official release times from every archived calendar (for dating ALFRED vintages); a
    calendar that does not parse is left out here (its own build reports it)."""
    from macro_data.adapters.calendars import CalendarAdapter

    out: dict[tuple[str, date], tuple[datetime, str]] = {}
    for kind, code in (
        ("bls", "bls_calendar"),
        ("bea", "bea_calendar"),
        ("eurostat", "eurostat_calendar"),
    ):
        try:
            res = build_releases(
                archive,
                rules,
                {code: CalendarAdapter(kind, contact="unused")},
                source_code=code,
                rule_version=RULE_VERSION,
                lenient=True,
            )
        except (ParseError, BatchInvalid):
            continue
        out.update(calendar_times(res.table))
    return out


def spf_release_dates(archive: RawArchive) -> dict[str, date]:
    """SPF News Release Dates from the newest archived official table that parses."""
    from macro_data.adapters.philly import parse_release_dates

    for _ref, r in reversed(list(archive.iter("philly_spf", kind="release_dates"))):
        try:
            return parse_release_dates(r.payload)
        except ParseError:
            continue
    return {}


def build_fetch_log(
    archive: RawArchive,
    adapter: Adapter,
    *,
    source_code: str,
    now: datetime | None = None,
) -> pa.Table:
    """Rows of ``macro_fetch_log``, one per archived answer (rebuilt from the archive).

    Every column comes from the archive alone (never from a parser or the catalogue), so a
    rerun after a parser fix or a catalogue change republishes identical rows."""
    rows = []
    for ref, r in archive.iter(source_code):
        status = r.status
        rows.append(
            {
                "valid_date": r.fetched_at.date(),
                "known_at": r.fetched_at,
                "known_at_kind": "collected",
                "known_at_basis": "fetch_time",
                # a fetch's time is its fetch time under every rule: the column is constant, so
                # a RULE_VERSION bump never republishes a fetch-log row differently
                "rule_version": FETCH_LOG_RULE_VERSION,
                "source_code": source_code,
                "source_doc_id": None,
                "fetch_id": ref,
                "provider_key": r.request_key,
                "request": json.dumps(dict(r.request), sort_keys=True),
                "status": status if status in ("ok", "empty", "partial") else "error",
                "payload_bytes": len(r.payload),
                "archive_ref": archive.payload_ref(ref),
                "payload_sha256": hashlib.sha256(r.payload).hexdigest(),
            }
        )
    table = pa.Table.from_pylist(rows, schema=MACRO_FETCH_LOG.schema)
    return conform(MACRO_FETCH_LOG, table, now=now) if rows else table


def build(
    archive: RawArchive,
    catalog: Catalog,
    rules: Sequence[ReleaseRule],
    adapters: Mapping[str, Adapter],
    *,
    source_code: str,
    rule_version: int = RULE_VERSION,
    release_calendar: Mapping[tuple[str, date], datetime] | None = None,
    tolerance_bdays: int = 1,
    now: datetime | None = None,
) -> StepResult:
    """Build observation (or, for a calendar, release) and fetch-log tables for one source."""
    res = StepResult("build")
    if source_code in CALENDAR_SOURCES:
        try:
            out = build_releases(
                archive,
                rules,
                adapters,
                source_code=source_code,
                rule_version=rule_version,
                now=now,
            )
            log = build_fetch_log(archive, adapters[source_code], source_code=source_code, now=now)
        except (ParseError, BatchInvalid) as exc:
            res.findings.append(Finding("build_failed", source_code, str(exc)))
            res.worsen("error")
            return res
        # Reported only: whether a calendar finding makes the run degraded is not decided, so the
        # step stays ok (and an ok step never changes the daily verdict).
        res.findings.extend(out.findings)
        res.tables = {MACRO_RELEASES.name: out.table, MACRO_FETCH_LOG.name: log}
        res.counts = {"releases": out.table.num_rows, "fetch_log": log.num_rows}
        return res
    tier_b = {
        s.provider_key: e.tier_b_since
        for e in catalog.entries.values()
        for s in e.segments
        if e.tier_b_since is not None and s.source_code == source_code
    }
    try:
        out: BuildResult = build_observations(
            archive,
            catalog,
            rules,
            adapters,
            source_code=source_code,
            rule_version=rule_version,
            release_calendar=release_calendar,
            tolerance_bdays=tolerance_bdays,
            tier_b_since=tier_b,
            now=now,
        )
        log = build_fetch_log(
            archive,
            adapters[source_code],
            source_code=source_code,
            now=now,
        )
    except (ParseError, BatchInvalid) as exc:
        res.findings.append(Finding("build_failed", source_code, str(exc)))
        res.worsen("error")
        return res
    res.findings.extend(out.findings)
    if any(f.code in DEGRADING for f in out.findings):
        res.worsen("degraded")
    res.tables = {MACRO_OBSERVATIONS.name: out.table, MACRO_FETCH_LOG.name: log}
    res.counts = {"observations": out.table.num_rows, "fetch_log": log.num_rows}
    return res


def _codes(tables: Iterable[pa.Table]) -> set[str]:
    codes: set[str] = set()
    for t in tables:
        if t.num_rows and "source_code" in t.column_names:
            codes.update(pc.unique(t["source_code"]).to_pylist())
    return codes


def publish(
    tables: Mapping[Contract, pa.Table],
    *,
    landing: Path,
    run_id: str,
    write: bool,
    declared: Mapping[str, SourceInfo] | None = None,
    published_sources: Mapping[str, SourceInfo] | None = None,
    sources_known_at: datetime | None = None,
    now: datetime | None = None,
) -> StepResult:
    """Write landing batches: one per contract and source_code, after a ``sources`` batch that
    declares every source code present (only those differing from ``published_sources``)."""
    res = StepResult("publish")
    declared = dict(declared or {s.code: s for s in sources()})
    published_sources = dict(published_sources or {})
    codes = _codes(tables.values())
    missing = codes - set(declared)
    if missing:
        res.findings.append(Finding("undeclared_source", ",".join(sorted(missing)), ""))
        res.worsen("error")
        return res
    plan: list[tuple[Contract, pa.Table]] = []
    changed = [declared[c] for c in sorted(codes) if published_sources.get(c) != declared[c]]
    if changed:
        plan.append(
            (SOURCES, sources_table(changed, known_at=sources_known_at or datetime.now(UTC)))
        )
    for contract, table in tables.items():
        if not table.num_rows:
            continue
        for code in sorted(pc.unique(table["source_code"]).to_pylist()):
            part = table.filter(pc.equal(table["source_code"], code))
            plan.append((contract, part))
    for contract, part in plan:
        key = f"{contract.table_name}"
        res.counts[key] = res.counts.get(key, 0) + part.num_rows
        try:
            if write:
                ref = write_batch(
                    contract, part, landing_root=landing, run_id=run_id, producer=PRODUCER, now=now
                )
                res.batches.append(ref.batch_id)
            else:
                conform(contract, part, now=now)
        except BatchInvalid as exc:
            res.findings.append(Finding("batch_invalid", contract.name, "; ".join(exc.reasons)))
            res.worsen("error")
    return res


_COMPARE = (
    "source_code",
    "provider_key",
    "valid_date",
    "rule_version",
    "known_at",
    "known_at_kind",
    "known_at_basis",
    "value",
    "status",
    "pit_tier",
    "series_id",
    "period",
    "fetch_id",
)


def _rowset(t: pa.Table) -> set[tuple]:
    t = t.select(list(_COMPARE))
    return {tuple(r[c] for c in _COMPARE) for r in t.to_pylist()}


def verify(rebuilt: pa.Table, store, *, source_code: str) -> StepResult:
    """Compare a rebuild from the archive with every vintage published in the store."""
    res = StepResult("verify")
    rules = sorted(set(rebuilt["rule_version"].to_pylist())) or [RULE_VERSION]
    stored = store.read_asof(
        MACRO_OBSERVATIONS.table_name,
        datetime.now(UTC),
        filters={"source_code": source_code, "rule_version": rules},
        vintages=True,
    )
    a, b = _rowset(rebuilt), _rowset(stored)
    only_build, only_store = a - b, b - a
    res.counts = {
        "rebuilt": len(a),
        "stored": len(b),
        "only_rebuilt": len(only_build),
        "only_stored": len(only_store),
    }
    if only_store:
        res.findings.append(
            Finding("store_differs", source_code, f"{len(only_store)} stored rows not rebuilt")
        )
        res.worsen("error")
    if only_build:
        res.findings.append(
            Finding("not_published", source_code, f"{len(only_build)} rebuilt rows not in store")
        )
        res.worsen("degraded")
    return res


# --- helpers shared by the CLI and macro_data.standalone -------------------------------------

_CATALOG_VOLATILE = frozenset({"valid_date", "known_at"})


def catalog_table(archive: RawArchive, catalog: Catalog, *, now: datetime) -> pa.Table:
    """The ``macro_series`` batch of a catalogue sync; redistribution from archived ALFRED meta."""
    from macro_data.adapters.fred import FredAdapter
    from macro_data.build import build_catalog_rows

    redistribution = {}
    meta_adapter = FredAdapter()
    for _ref, r in archive.iter("alfred", kind="meta"):
        row = meta_adapter.parse(r).to_pylist()[0]
        redistribution[("alfred", row["provider_key"])] = row["redistribution"]
    return build_catalog_rows(
        catalog,
        valid_from=now.date(),
        known_at=now,
        rule_version=RULE_VERSION,
        redistribution=redistribution,
    )


def catalog_rows_equal(new_rows: list[dict], stored_rows: list[dict]) -> bool:
    """The catalogue rows equal the store's latest sync, apart from its date and time."""
    if not stored_rows:
        return False
    latest = max(r["valid_date"] for r in stored_rows)
    cols = sorted(set(new_rows[0]) - _CATALOG_VOLATILE) if new_rows else []

    def norm(rows):
        return sorted(tuple(str(r.get(c)) for c in cols) for r in rows)

    return norm(new_rows) == norm([r for r in stored_rows if r["valid_date"] == latest])


def catalog_unchanged(table: pa.Table, store) -> bool:
    """The store's latest catalogue sync already holds these rows."""
    from macro_data.contracts import MACRO_SERIES

    if not store.is_published(MACRO_SERIES.table_name):
        return False
    stored = store.read_asof(MACRO_SERIES.table_name, datetime.now(UTC)).to_pylist()
    return catalog_rows_equal(table.to_pylist(), stored)


def build_source(
    archive: RawArchive,
    catalog: Catalog,
    source_code: str,
    *,
    transport=None,
) -> StepResult:
    """Build one source from the whole archive: rules, and the release calendar from the
    archive (except when the source is itself a calendar)."""
    from macro_data.adapters.registry import CALENDARS, make_adapter
    from macro_data.timing import load_rules

    adapters = {source_code: make_adapter(source_code, catalog, archive, transport=transport)}
    rules = load_rules()
    calendar = None if source_code in CALENDARS else calendar_from_archive(archive, catalog, rules)
    return build(
        archive, catalog, rules, adapters, source_code=source_code, release_calendar=calendar
    )


def publish_store(cfg, run_id: str, *, backup_dir: Path | None) -> StepResult:
    """Run the open-data-store publisher on the macro tables (and ``sources_v1``), after a
    catalogue dump when ``backup_dir`` is set (the store's convention: never publish without
    a dump). No finding shows the catalogue's connection string."""
    from macro_data.contracts import contracts

    secrets = catalog_secrets(cfg.catalog)
    res = StepResult("publish store")
    if backup_dir:
        from macro_data import backup

        try:
            backup.dump_catalog(cfg.catalog, Path(backup_dir))
        except backup.BackupError as exc:
            res.findings.append(Finding("backup_failed", "pg_dump", scrub(str(exc), secrets)))
            res.worsen("error")
            return res
    tables = sorted({c.table_name for c in contracts()} | {"sources_v1"})
    rep = publish_pending(cfg, run_id=run_id, tables=tables)
    res.counts = {"exit_code": rep.exit_code}
    fatal = getattr(rep, "fatal", None)
    if fatal:
        res.findings.append(Finding("publish_failed", "catalogue", str(fatal)))
    # Not a DEGRADING code: exit 3 alone degrades the step, so an earlier report that already
    # named the batch never silences the next day's refusal.
    for q in getattr(rep, "quarantined", ()):
        reasons = "; ".join(q["reasons"])
        res.findings.append(
            Finding(
                "batch_refused",
                q["contract"] or "unknown contract",
                f"batch {q['batch_id']}: {reasons}",
            )
        )
    # left in landing/ for the next run (unknown contract, undeclared source, database error)
    for e in getattr(rep, "errors", ()):
        res.findings.append(Finding("batch_error", e["batch_id"], str(e["error"])))
    res.findings = scrub_findings(res.findings, secrets)
    if rep.exit_code == 3:
        res.worsen("degraded")
    elif rep.exit_code != 0:
        res.worsen("error")
    return res


def publish_pending(cfg, *, run_id: str, tables):
    from open_data_store.publisher import publish_pending as _publish_pending

    return _publish_pending(cfg, run_id=run_id, tables=tables)
