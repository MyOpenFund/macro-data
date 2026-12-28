"""Daily job (spec §8; plan Task 19): fetch → build → landing → publish → surprises → verdict.

One run per day on the NAS (``MACRO_DATA_DAILY_CRON``, default 06:45 Europe/Paris), inside the
image built from this repo (Dockge recipe in ``deploy/nas``). Every enabled source is fetched,
built and written to the landing zone; the open-data-store publisher then publishes the macro
tables (the store stack installs this package, so it knows these contracts: open-data-store#31);
surprises are recomputed for the releases since ``surprise_days`` days before the last good run
(no step degraded or in error; at most ``max_surprise_catch_up_days`` back) and published, so a
first value that lands late, after a stop or failed runs, still gets its surprise (rule 3 of
2026-12-24).

Verdict:
- ``error``: an adapter failed (HTTP, missing key, a layout change), a build failed, a batch was
  refused or the publisher failed;
- ``degraded``: a first-print round released since the last recorded run (``macro_releases``; at
  least the last 24 hours, at most 7 days back) has no first print in the store on its day, or
  a degrading finding (an unscheduled revision, a vintage-date mismatch…) that the previous
  report did not already carry (the build re-reads the whole archive every day), or a finding
  that describes a state of the store (``STATE_CODES``: a value dated before its release, a date
  correction that matches no row…), every day while it lasts;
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
from macro_data.catalog import ReleaseCheckExemption
from macro_data.pipeline import DEGRADING, StepResult
from macro_data.redact import scrub, scrub_findings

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
# How far back the surprise window reaches after a stop or a run of failed or degraded days; a
# first run with no report reaches back as far. Rule 3 of 2026-12-24 (Marc): not in the spec, a
# chosen limit; past it the run says so (``surprise_catch_up_capped``).
SURPRISE_CATCH_UP_DAYS = 92
NTFY_ENV = "NTFY_URL"


@dataclass
class DailyReport:
    started_at: datetime
    status: str = "ok"
    steps: list[StepResult] = field(default_factory=list)
    expected_releases: list[dict] = field(default_factory=list)
    missing_releases: list[dict] = field(default_factory=list)
    # Without a first print, as the catalogue says they would be (``release_check_exemption``).
    exempted_releases: list[dict] = field(default_factory=list)
    # Anchors of the next run: a dry run anchors nothing; ``releases_checked_until`` is set only
    # when the releases were read; ``announced`` when the outcome reached ntfy or needed not.
    recorded: bool = True
    releases_checked_since: datetime | None = None
    releases_checked_until: datetime | None = None
    announced: bool = False
    surprises_since: date | None = None

    def to_dict(self) -> dict:
        return {
            "version": __version__,
            "started_at": self.started_at.isoformat(),
            "recorded": self.recorded,
            "releases_checked_since": (
                self.releases_checked_since.isoformat() if self.releases_checked_since else None
            ),
            "releases_checked_until": (
                self.releases_checked_until.isoformat() if self.releases_checked_until else None
            ),
            "announced": self.announced,
            "surprises_since": self.surprises_since.isoformat() if self.surprises_since else None,
            "status": self.status,
            "steps": [s.to_dict() for s in self.steps],
            "expected_releases": self.expected_releases,
            "missing_releases": self.missing_releases,
            "exempted_releases": self.exempted_releases,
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


# Degrading findings that describe a state, not an event: they degrade every run while the state
# lasts, never silenced by an earlier report. ``known_before_release``: a value dated before its
# release is in the store, and stays there after its date correction is added until a
# RULE_VERSION bump republishes the rows; ``date_correction_unmatched``: an entry of
# calendar/date_corrections.toml corrects no row (rule 2 of 2026-12-24).
STATE_CODES = frozenset(
    {
        "catalog_not_published",
        "series_not_in_store",
        "known_before_release",
        "date_correction_unmatched",
    }
)

FIRST_PRINT_ROUNDS = {"single", "advance", "preliminary_flash"}


def is_first_print_round(release_id: str, rnd: str) -> bool:
    """A release round that publishes a first print (the HICP flash is HICP's first print; the
    euro-area GDP flash follows its preliminary flash)."""
    return rnd in FIRST_PRINT_ROUNDS or (release_id == "eurostat.hicp" and rnd == "flash")


def missing_releases(
    expected: Sequence[dict],
    first_print_days: Callable[[str], set[date]],
    exemption: Callable[[str], ReleaseCheckExemption | None] = lambda sid: None,
) -> tuple[list[dict], list[dict]]:
    """(missing, exempted): the expected releases none of whose series has a first print on the
    release's (UTC) day. Exempted: each of its series has an exemption still running that day."""
    missing, exempted = [], []
    for rel in expected:
        series = [s for s in rel["series_ids"] if s]
        if not series:
            continue  # a calendar-only release: nothing to check
        if not is_first_print_round(rel["release_id"], rel["round"]):
            continue  # a revision round (GDP second/third, final HICP) brings no first print
        day = datetime.fromisoformat(rel["at"]).astimezone(UTC).date()
        if any(day in first_print_days(s) for s in series):
            continue
        running = {s: ex for s in series if (ex := exemption(s)) is not None and day < ex.until}
        if len(running) == len(set(series)):
            why = "; ".join(f"{s} until {ex.until}: {ex.reason}" for s, ex in running.items())
            exempted.append({**rel, "exemption": why})
        else:
            missing.append(rel)
    return missing, exempted


def verdict(
    steps: Sequence[StepResult], missing: Sequence[dict], seen: set | frozenset = frozenset()
) -> str:
    """``error`` on any failed step; ``degraded`` on a missing release or, in a degraded step, a
    degrading finding not in ``seen`` (the findings of recent announced runs); else ``ok``."""
    if any(s.status == "error" for s in steps):
        return "error"
    if missing:
        return "degraded"
    for s in steps:
        if s.status == "ok":
            continue  # its findings are only reported (a calendar build)
        degrading = [f for f in s.findings if f.code in DEGRADING]
        if s.status == "degraded" and not degrading:
            return "degraded"  # degraded for another reason (the publisher's exit 3…)
        if any(
            f.code in STATE_CODES or (f.code, f.provider_key, f.detail) not in seen
            for f in degrading
        ):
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


NTFY_CODES = 5  # informational codes fill the ntfy text up to this many; problems are all named


def _ntfy_findings(steps: Sequence[StepResult]) -> str:
    """Finding codes with their counts, by what they say about the run: errors, degrading
    events, lasting states (``STATE_CODES``), then informational codes while there is room. The
    split follows ``verdict``, so a new problem changes the text under a lasting alarm."""
    rank: dict[str, int] = {}
    count: dict[str, int] = {}
    for s in steps:
        # degraded for another reason (the publisher's exit 3…): its findings are the reason
        other = s.status == "degraded" and not any(f.code in DEGRADING for f in s.findings)
        for f in s.findings:
            if s.status == "ok":
                r = 3
            elif f.code in STATE_CODES:
                r = 2
            elif s.status == "error":
                r = 0
            else:
                r = 1 if other or f.code in DEGRADING else 3
            rank[f.code] = min(r, rank.get(f.code, r))
            count[f.code] = count.get(f.code, 0) + 1
    codes = sorted(rank, key=rank.__getitem__)  # stable: step order within a rank
    problems = sum(r < 3 for r in rank.values())
    return ", ".join(f"{c} ({count[c]})" for c in codes[: max(problems, NTFY_CODES)])


def notify(report: DailyReport, url: str | None, *, transport=None) -> bool:
    """POST a short message to ntfy on degraded or error; never raises (a failed notification
    is noted in the report, not a run failure)."""
    if not url or report.status == "ok":
        return False
    findings = _ntfy_findings(report.steps) or "-"
    body = (
        f"macro-data daily {report.status}: "
        f"{len(report.missing_releases)} missing release(s); findings {findings}"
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
    exemption: Callable[[str], ReleaseCheckExemption | None] = lambda sid: None,
    early_dates: Callable[[], StepResult] | None = None,
    sources: Sequence[str] = DAILY_SOURCES,
    surprise_days: int = SURPRISE_DAYS,
    reports_dir: Path | str | None = None,
    ntfy_url: str | None = None,
    max_catch_up_days: int = 7,
    max_surprise_catch_up_days: int = SURPRISE_CATCH_UP_DAYS,
    record: bool = True,
    secrets: Sequence[str] = (),
) -> DailyReport:
    """Run the daily steps through injected callables (the CLI wires them to the real
    pipeline; tests use fakes). No stage stops the others or the report: any exception becomes
    an ``error`` step whose text is scrubbed of credentials; the report is always written and
    ntfy always considered.

    ``early_dates`` checks the store for values dated before their official release.

    Surprises are computed for the releases since ``surprise_days`` before the last good run
    (recorded, ``ok``, no step degraded or in error: such a run may have kept a first value out,
    even when its verdict silenced an old finding), and never since later than ``surprise_days``
    before now; at most ``max_surprise_catch_up_days`` back, where a run with no good run in that
    window starts and says so (finding ``surprise_catch_up_capped``, one text, report only). A
    build degraded every day by historical findings keeps the window at that limit: harmless, a
    published surprise is never restated.

    Releases are checked since the last recorded run that read them (at most
    ``max_catch_up_days`` back), so a skipped or failed day is caught up. A degrading finding
    counts only when no recorded, announced run of that window carried it: the build reads the
    whole archive and re-emits historical findings every day. ``record=False`` (a dry run) writes
    its report but anchors nothing. ``secrets`` (the catalogue's) are replaced in every field of
    every finding, beside the patterns of ``redact.scrub``."""
    now = now.astimezone(UTC)
    report = DailyReport(started_at=now, recorded=record)
    floor = now - timedelta(days=max_catch_up_days)
    anchor, seen = _history(reports_dir, floor)
    surprise_floor = now - timedelta(days=max_surprise_catch_up_days)
    last_ok = _last_ok_run(reports_dir, surprise_floor)
    surprise_start = now - timedelta(days=surprise_days)
    if last_ok is None:
        surprise_start = surprise_floor
    else:
        surprise_start = max(
            min(surprise_start, last_ok - timedelta(days=surprise_days)), surprise_floor
        )

    def guarded(name: str, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - a stage never stops the run; reported
            report.steps.append(
                StepResult(name, "error", findings=[Finding("step_failed", name, str(exc))])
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
    report.surprises_since = surprise_start.date()
    if last_ok is None:
        report.steps.append(
            StepResult(
                "surprise window",
                findings=[
                    Finding(
                        "surprise_catch_up_capped",
                        "surprises",
                        f"no good run in the last {max_surprise_catch_up_days} days",
                    )
                ],
            )
        )
    out = guarded("surprises", surprises, report.surprises_since)
    if out:
        report.steps.extend(out)
        published = guarded("publish store", publish_store)
        if published is not None:
            report.steps.append(published)
    if early_dates is not None:
        step = guarded("known before release", early_dates)
        if step is not None:
            report.steps.append(step)
    since = now - timedelta(days=1)
    if anchor is not None:
        since = max(min(anchor, since), floor)
    rows = guarded("releases", releases)
    if rows is not None:
        try:
            report.expected_releases = expected_releases(rows, since, now)
            report.missing_releases, report.exempted_releases = missing_releases(
                report.expected_releases, first_print_days, exemption
            )
            report.releases_checked_since = since
            report.releases_checked_until = now
        except Exception as exc:  # noqa: BLE001
            report.steps.append(
                StepResult(
                    "releases", "error", findings=[Finding("step_failed", "releases", str(exc))]
                )
            )
    for s in report.steps:  # every text that leaves the run: report, ntfy, stdout
        s.findings = scrub_findings(s.findings, secrets)
    report.status = verdict(report.steps, report.missing_releases, seen)
    url = ntfy_url if ntfy_url is not None else os.environ.get(NTFY_ENV)
    report.announced = report.status == "ok" or not url or notify(report, url)
    try:
        write_report(report, reports_dir)
    except OSError as exc:  # the verdict and ntfy stand; the exit code still tells
        report.steps.append(
            StepResult(
                "report", "error", findings=[Finding("report_failed", "", scrub(str(exc), secrets))]
            )
        )
        report.status = "error"
    return report


def _history(reports_dir, floor: datetime) -> tuple[datetime | None, set]:
    """From the recorded reports since ``floor``: the last time releases were checked, and the
    degrading findings of the announced runs (an unreadable report is skipped)."""
    anchor: datetime | None = None
    seen: set = set()
    if not reports_dir:
        return anchor, seen
    for path in sorted(Path(reports_dir).glob("daily-*.json")):
        try:
            doc = json.loads(path.read_text())
            if not isinstance(doc, dict) or not doc.get("recorded", True):
                continue
            started = _aware(doc["started_at"])
            if started < floor:
                continue
            # A run whose missing releases never reached ntfy does not move the window: the
            # next run checks them again.
            unannounced = doc.get("missing_releases") and not doc.get("announced", False)
            mark = "releases_checked_since" if unannounced else "releases_checked_until"
            if doc.get(mark):
                anchor = max(anchor or floor, _aware(doc[mark]))
            if doc.get("announced", False):
                for step in doc.get("steps", []):
                    for f in step.get("findings", []):
                        seen.add((f.get("code"), f.get("provider_key"), f.get("detail")))
        except Exception:  # noqa: BLE001, S112 - a damaged report never stops the run
            continue
    return anchor, seen


def _last_ok_run(reports_dir, floor: datetime) -> datetime | None:
    """The start of the latest good run since ``floor``: recorded, status ``ok`` and no step
    degraded or in error. The verdict alone is not enough: a degrading finding already reported
    is silenced, so a run whose build still cannot read a release says ``ok``."""
    last: datetime | None = None
    if not reports_dir:
        return last
    for path in Path(reports_dir).glob("daily-*.json"):
        try:
            doc = json.loads(path.read_text())
            if not isinstance(doc, dict) or not doc.get("recorded", True):
                continue
            if doc.get("status") != "ok":
                continue
            if any(s.get("status") != "ok" for s in doc.get("steps", [])):
                continue
            started = _aware(doc["started_at"])
            if started >= floor and (last is None or started > last):
                last = started
        except Exception:  # noqa: BLE001, S112 - a damaged report never stops the run
            continue
    return last


def _aware(text: str) -> datetime:
    t = datetime.fromisoformat(text)
    if t.tzinfo is None:
        raise ValueError("naive time in a report")
    return t.astimezone(UTC)
