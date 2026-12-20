"""Daily job (spec §8; plan Task 19): fetch → build → landing → publish → surprises → verdict.

One run per day on the NAS (``MACRO_DATA_DAILY_CRON``, default 06:45 Europe/Paris), inside the
image built from this repo (Dockge recipe in ``deploy/nas``). Every enabled source is fetched,
built and written to the landing zone; the open-data-store publisher then publishes the macro
tables (the store stack installs this package, so it knows these contracts: open-data-store#31);
surprises are recomputed for the releases of the last ``surprise_days`` days and published.

Verdict:
- ``error``: an adapter failed (HTTP, missing key, a layout change), a build failed, a batch was
  refused or the publisher failed;
- ``degraded``: a release of the last 24 hours (``macro_releases``; the job runs early in the
  morning, so these are yesterday's releases) has no first print in the store on its day, or a
  degrading finding (an unscheduled revision, a vintage-date mismatch…);
- ``ok`` otherwise.

The report (JSON) goes to ``MACRO_DATA_REPORTS``; ``NTFY_URL`` (optional) is notified on
``degraded`` or ``error``. Exit codes 0 ok, 3 degraded, 1 error.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from macro_data import __version__
from macro_data.build import Finding
from macro_data.pipeline import StepResult, worst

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


def missing_releases(
    expected: Sequence[dict], first_print_days: Callable[[str], set[date]]
) -> list[dict]:
    """Expected releases none of whose series has a first print on the release's (UTC) day."""
    missing = []
    for rel in expected:
        series = [s for s in rel["series_ids"] if s]
        if not series:
            continue  # a calendar-only release: nothing to check
        day = datetime.fromisoformat(rel["at"]).astimezone(UTC).date()
        if not any(day in first_print_days(s) for s in series):
            missing.append(rel)
    return missing


def verdict(steps: Sequence[StepResult], missing: Sequence[dict]) -> str:
    status = worst(steps) if steps else "ok"
    if status == "ok" and missing:
        status = "degraded"
    return status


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
            c.post(url, content=body.encode(), headers={"Title": f"macro-data {report.status}"})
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
) -> DailyReport:
    """Run the daily steps through injected callables (the CLI wires them to the real
    pipeline; tests use fakes). A source that fails does not stop the others."""
    now = now.astimezone(UTC)
    report = DailyReport(started_at=now)
    for source in sources:
        try:
            report.steps.extend(run_step(source))
        except Exception as exc:  # noqa: BLE001 - one source never stops the run; reported
            report.steps.append(
                StepResult(source, "error", findings=[Finding("step_failed", source, str(exc))])
            )
    report.steps.append(publish_store())
    report.steps.extend(surprises((now - timedelta(days=surprise_days)).date()))
    report.steps.append(publish_store())
    report.expected_releases = expected_releases(releases(), now - timedelta(days=1), now)
    report.missing_releases = missing_releases(report.expected_releases, first_print_days)
    report.status = verdict(report.steps, report.missing_releases)
    write_report(report, reports_dir)
    notify(report, ntfy_url if ntfy_url is not None else os.environ.get(NTFY_ENV))
    return report
