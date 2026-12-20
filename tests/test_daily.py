from datetime import UTC, date, datetime

import httpx

from macro_data.build import Finding
from macro_data.daily import expected_releases, missing_releases, notify, run_daily
from macro_data.pipeline import StepResult


def utc(*a):
    return datetime(*a, tzinfo=UTC)


NOW = utc(2026, 12, 11, 5, 45)  # 06:45 Paris
CPI = {
    "release_id": "bls.cpi",
    "round": "single",
    "valid_date": date(2026, 12, 10),
    "scheduled_at": utc(2026, 12, 10, 13, 30),
    "released_at": utc(2026, 12, 10, 13, 30),
    "series_ids": "us_cpi_core_sa_index,us_cpi_sa_index",
}


def run(steps=None, prints=None, releases=(CPI,), tmp=None):
    return run_daily(
        NOW,
        run_step=lambda s: [steps.get(s, StepResult(s))] if steps else [StepResult(s)],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [StepResult("surprises")],
        releases=lambda: list(releases),
        first_print_days=lambda sid: (prints or {}).get(sid, set()),
        sources=("alfred", "treasury"),
        reports_dir=tmp,
        ntfy_url="",
    )


def test_verdict_ok(tmp_path):
    r = run(prints={"us_cpi_sa_index": {date(2026, 12, 10)}}, tmp=tmp_path)
    assert r.status == "ok" and r.missing_releases == []
    assert len(list(tmp_path.glob("daily-*.json"))) == 1


def test_planted_missing_release_degraded():
    r = run(prints={})
    assert r.status == "degraded"
    assert r.missing_releases[0]["release_id"] == "bls.cpi"


def test_parse_error_is_error():
    bad = StepResult("build", "error", findings=[Finding("build_failed", "alfred", "layout")])
    r = run(steps={"alfred": bad}, prints={"us_cpi_sa_index": {date(2026, 12, 10)}})
    assert r.status == "error"


def test_failing_source_does_not_stop_others():
    seen = []

    def step(source):
        seen.append(source)
        if source == "alfred":
            raise RuntimeError("boom")
        return [StepResult(source)]

    r = run_daily(
        NOW,
        run_step=step,
        publish_store=lambda: StepResult("p"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred", "treasury"),
        ntfy_url="",
    )
    assert seen == ["alfred", "treasury"] and r.status == "error"


def test_expected_window_is_last_24_hours():
    old = dict(CPI, released_at=utc(2026, 12, 9, 13, 30))
    future = dict(CPI, released_at=None, scheduled_at=utc(2026, 12, 12, 13, 30))
    got = expected_releases([CPI, old, future], utc(2026, 12, 10, 5, 45), NOW)
    assert [g["at"] for g in got] == [CPI["released_at"].isoformat()]
    assert missing_releases(got, lambda s: set()) == got


def test_notify_on_degraded_only():
    sent = []

    def handler(req):
        sent.append(req.content.decode())
        return httpx.Response(200)

    r = run(prints={})
    assert notify(r, "https://ntfy.example/topic", transport=httpx.MockTransport(handler))
    assert "degraded" in sent[0]
    ok = run(prints={"us_cpi_sa_index": {date(2026, 12, 10)}})
    assert not notify(ok, "https://ntfy.example/topic", transport=httpx.MockTransport(handler))
