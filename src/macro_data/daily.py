"""Daily job (spec §8; plan Task 19): fetch → build → landing → publish → surprises → verdict.

One run per day on the NAS (``MACRO_DATA_DAILY_CRON``, default 06:45 Europe/Paris), inside the
image built from this repo (Dockge recipe in ``deploy/nas``). Every enabled source is fetched,
built and written to the landing zone; the open-data-store publisher then publishes the macro
tables (the store stack installs this package, so it knows these contracts: open-data-store#31);
surprises are recomputed for the releases of the last ``surprise_days`` days and published.

Verdict:
- ``error``: an adapter failed (HTTP, missing key, a layout change), a build failed, a batch was
  refused or the publisher failed;
- ``degraded``: a first-print round released since the previous run (``macro_releases``; at
  least the last 24 hours, at most 7 days back) has no first print in the store on its day, or
  a degrading finding (an unscheduled revision, a vintage-date mismatch…) that the previous
  report did not already carry (the build re-reads the whole archive every day);
- ``ok`` otherwise.

The report (JSON) goes to ``MACRO_DATA_REPORTS``; ``NTFY_URL`` (optional) is notified on
``degraded`` or ``error``. Exit codes 0 ok, 3 degraded, 1 error.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from macro_data import __version__
from macro_data.build import Finding
from macro_data.pipeline import DEGRADING, StepResult

__all__ = [
    "DAILY_SOURCES",
    "DailyReport",
    "expected_releases",
    "missing_releases",
    "notify",
    "verdict",
    "write_report",
]

# Order matters: calendars first (they date the observations), SPF dates before the SPF workbook.
DAILY_SOURCES = (
    "bls_calendar",
    "bea_calendar",
    "eurostat_calendar",
    "alfred",
    "fredmd",
    "treasury",
    "ecb",
    "eurostat",
    "bundesbank",
    "ecb_rtd",
    "eurostat_releases",
    "philly_rtdsm",
    "philly_spf",
    "cleveland_nowcast",
)
SURPRISE_DAYS = 7
NTFY_ENV = "NTFY_URL"


@dataclass
class DailyReport:
    started_at: datetime
    status: str = "ok"
    steps: list[StepResult] = field(default_factory=list)
    expected_releases: list[dict] = field(default_factory=list)
    missing_releases: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "version": __version__,
            "started_at": self.started_at.isoformat(),
            "status": self.status,
            "steps": [s.to_dict() for s in self.steps],
            "expected_releases": self.expected_releases,
            "missing_releases": self.missing_releases,
        }


def expected_releases(releases: Iterable[Mapping], since: datetime, until: datetime) -> list[dict]:
    """Calendar releases whose time falls in (since, until]."""
    out = {}
    for r in releases:
        at = r.get("released_at") or r.get("scheduled_at")
        if at is not None and since < at <= until:
            out[(r["release_id"], r["round"])] = {
                "release_id": r["release_id"],
                "round": r["round"],
                "at": at.isoformat(),
                "series_ids": (r.get("series_ids") or "").split(",") if r.get("series_ids") else [],
            }
    return [out[k] for k in sorted(out)]


FIRST_PRINT_ROUNDS = {"single", "advance", "preliminary_flash"}


def is_first_print_round(release_id: str, rnd: str) -> bool:
    """A release round that publishes a first print (the HICP flash is HICP's first print; the
    euro-area GDP flash follows its preliminary flash)."""
    return rnd in FIRST_PRINT_ROUNDS or (release_id == "eurostat.hicp" and rnd == "flash")


def missing_releases(
    expected: Sequence[dict], first_print_days: Callable[[str], set[date]]
) -> list[dict]:
    """Expected releases none of whose series has a first print on the release's (UTC) day."""
    missing = []
    for rel in expected:
        series = [s for s in rel["series_ids"] if s]
        if not series:
            continue  # a calendar-only release: nothing to check
        if not is_first_print_round(rel["release_id"], rel["round"]):
            continue  # a revision round (GDP second/third, final HICP) brings no first print
        day = datetime.fromisoformat(rel["at"]).astimezone(UTC).date()
        if not any(day in first_print_days(s) for s in series):
            missing.append(rel)
    return missing


def verdict(
    steps: Sequence[StepResult], missing: Sequence[dict], previous: Mapping | None = None
) -> str:
    """``error`` on any failed step; ``degraded`` on a missing release or a degrading finding
    absent from the previous report; else ``ok``."""
    if any(s.status == "error" for s in steps):
        return "error"
    if missing:
        return "degraded"
    seen = set()
    for step in (previous or {}).get("steps", []):
        for f in step.get("findings", []):
            seen.add((f.get("code"), f.get("provider_key"), f.get("detail")))
    for s in steps:
        degrading = [f for f in s.findings if f.code in DEGRADING]
        if s.status == "degraded" and not degrading:
            return "degraded"  # degraded for another reason (the publisher's exit 3…)
        if any((f.code, f.provider_key, f.detail) not in seen for f in degrading):
            return "degraded"
    return "ok"


def write_report(report: DailyReport, reports_dir: Path | str | None) -> Path | None:
    if not reports_dir:
        return None
    d = Path(reports_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"daily-{report.started_at.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True, default=str))
    return path


def notify(report: DailyReport, url: str | None, *, transport=None) -> bool:
    """POST a short message to ntfy on degraded or error; never raises (a failed notification
    is noted in the report, not a run failure)."""
    if not url or report.status == "ok":
        return False
    errors = [f.code for s in report.steps for f in s.findings][:5]
    body = (
        f"macro-data daily {report.status}: "
        f"{len(report.missing_releases)} missing release(s); findings {', '.join(errors) or '-'}"
    )
    try:
        with httpx.Client(transport=transport, timeout=30) as c:
            resp = c.post(
                url, content=body.encode(), headers={"Title": f"macro-data {report.status}"}
            )
            resp.raise_for_status()
    except httpx.HTTPError:
        report.steps.append(
            StepResult("notify", "ok", findings=[Finding("ntfy_failed", "ntfy", "")])
        )
        return False
    return True


def run_daily(
    now: datetime,
    *,
    run_step: Callable[[str], list[StepResult]],
    publish_store: Callable[[], StepResult],
    surprises: Callable[[date], list[StepResult]],
    releases: Callable[[], list[dict]],
    first_print_days: Callable[[str], set[date]],
    sources: Sequence[str] = DAILY_SOURCES,
    surprise_days: int = SURPRISE_DAYS,
    reports_dir: Path | str | None = None,
    ntfy_url: str | None = None,
    max_catch_up_days: int = 7,
) -> DailyReport:
    """Run the daily steps through injected callables (the CLI wires them to the real
    pipeline; tests use fakes). No stage stops the others or the report: any exception becomes
    an ``error`` step whose text is scrubbed of credentials; the report is always written and
    ntfy always considered.

    Releases are checked since the previous run (the last report in ``reports_dir``, at most
    ``max_catch_up_days`` back), so a skipped day is caught up. A degrading finding counts only
    when it was not in the previous report: the build reads the whole archive and re-emits
    historical findings every day."""
    now = now.astimezone(UTC)
    report = DailyReport(started_at=now)
    previous = _previous_report(reports_dir)

    def guarded(name: str, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - a stage never stops the run; reported
            report.steps.append(
                StepResult(name, "error", findings=[Finding("step_failed", name, scrub(str(exc)))])
            )
            return None

    for source in sources:
        out = guarded(source, run_step, source)
        if out:
            for s in out:
                s.step = f"{source}: {s.step}" if not s.step.startswith(source) else s.step
            report.steps.extend(out)
    published = guarded("publish store", publish_store)
    if published is not None:
        report.steps.append(published)
    out = guarded("surprises", surprises, (now - timedelta(days=surprise_days)).date())
    if out:
        report.steps.extend(out)
        published = guarded("publish store", publish_store)
        if published is not None:
            report.steps.append(published)
    since = now - timedelta(days=1)
    if previous is not None:
        since = max(min(previous["started_at"], since), now - timedelta(days=max_catch_up_days))
    rows = guarded("releases", releases) or []
    report.expected_releases = expected_releases(rows, since, now)
    try:
        report.missing_releases = missing_releases(report.expected_releases, first_print_days)
    except Exception as exc:  # noqa: BLE001
        report.steps.append(
            StepResult(
                "releases", "error", findings=[Finding("step_failed", "releases", scrub(str(exc)))]
            )
        )
    report.status = verdict(report.steps, report.missing_releases, previous)
    notify(report, ntfy_url if ntfy_url is not None else os.environ.get(NTFY_ENV))
    write_report(report, reports_dir)
    return report


_SECRET = re.compile(r"(?i)(password|passwd|api_key|token)\s*=\s*('[^']*'|\S+)")


def scrub(text: str) -> str:
    """Remove credential values from an exception text (a DuckDB attach error quotes the DSN)."""
    return _SECRET.sub(lambda m: f"{m.group(1)}=***", text)


def _previous_report(reports_dir) -> dict | None:
    if not reports_dir:
        return None
    files = sorted(Path(reports_dir).glob("daily-*.json"))
    if not files:
        return None
    try:
        doc = json.loads(files[-1].read_text())
        doc["started_at"] = datetime.fromisoformat(doc["started_at"])
        return doc
    except (OSError, ValueError, KeyError):
        return None
