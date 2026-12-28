import json
from datetime import UTC, date, datetime, timedelta

import httpx

from macro_data.build import Finding
from macro_data.catalog import ReleaseCheckExemption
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
    assert missing_releases(got, lambda s: set()) == (got, [])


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


def test_unreachable_store_still_reports_and_hides_the_password(tmp_path):
    def down():
        raise RuntimeError(
            "IO Error: unable to connect: postgres:dbname=lake host=catalog password=s3cret x"
        )

    sent = []

    def handler(req):
        sent.append(req.content.decode())
        return httpx.Response(200)

    r = run_daily(
        NOW,
        run_step=lambda s: [StepResult("fetch")],
        publish_store=down,
        surprises=lambda since: [StepResult("surprises")],
        releases=down,
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp_path,
        ntfy_url="",
    )
    assert r.status == "error"
    text = next(tmp_path.glob("daily-*.json")).read_text()
    assert "s3cret" not in text and "password=***" in text
    assert notify(r, "https://ntfy.example/t", transport=httpx.MockTransport(handler))
    assert "s3cret" not in sent[0]


def test_scrub():
    from macro_data.daily import scrub

    assert scrub("host=x password='a b' user=u") == "host=x password=*** user=u"
    assert scrub("api_key=abc&x=1") == "api_key=***"
    # DuckDB echoes the ATTACH string with doubled quotes
    assert (
        scrub("ATTACH 'postgres:password=''my pw'' host=nas'")
        == "ATTACH 'postgres:password=*** host=nas'"
    )
    assert scrub('password="my pw" host=nas') == "password=*** host=nas"
    assert scrub(r"password='a\'b c' host=nas") == "password=*** host=nas"
    assert scrub("postgresql://lake:hunter2@nas:5432/db") == "postgresql://lake:***@nas:5432/db"
    assert scrub("Authorization: Bearer abcdefghij.klmnopq") == "Authorization: Bearer ***"
    assert scrub("password: x1 more") == "password: *** more"
    # the known secret, whatever surrounds it
    assert scrub("failed for 'weird pw#1' at host", ["weird pw#1"]) == "failed for '***' at host"


def test_step_names_carry_the_source():
    r = run(prints={"us_cpi_sa_index": {date(2026, 12, 10)}})
    assert [s.step for s in r.steps][:2] == ["alfred", "treasury"]
    r = run_daily(
        NOW,
        run_step=lambda s: [StepResult("fetch"), StepResult("build")],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("ecb",),
        ntfy_url="",
    )
    assert [s.step for s in r.steps][:2] == ["ecb: fetch", "ecb: build"]


def test_revision_rounds_are_not_checked_for_a_first_print():
    gdp = {
        "release_id": "bea.gdp",
        "round": "second",
        "valid_date": date(2026, 12, 10),
        "released_at": utc(2026, 12, 10, 13, 30),
        "series_ids": "us_gdp_real",
    }
    hicp_final = dict(gdp, release_id="eurostat.hicp", round="final", series_ids="ea_hicp_yoy")
    ea_flash = dict(gdp, release_id="eurostat.gdp", round="flash", series_ids="ea_gdp_qoq")
    hicp_flash = dict(hicp_final, round="flash")
    got = expected_releases([gdp, hicp_final, ea_flash, hicp_flash], utc(2026, 12, 10), NOW)
    missing, _ = missing_releases(got, lambda s: set())
    assert [(m["release_id"], m["round"]) for m in missing] == [("eurostat.hicp", "flash")]


def _unemployment(day, series="ea_unemployment_rate"):
    return {
        "release_id": "eurostat.unemployment",
        "round": "single",
        "valid_date": day,
        "released_at": datetime(day.year, day.month, day.day, 10, tzinfo=UTC),
        "series_ids": series,
    }


EXEMPT = {
    "ea_unemployment_rate": ReleaseCheckExemption(date(2028, 1, 1), "until 2028-01-01, late source")
}


def _daily_on(day, release, tmp=None):
    now = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    return run_daily(
        now,
        run_step=lambda s: [StepResult(s)],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [StepResult("surprises")],
        releases=lambda: [release],
        first_print_days=lambda sid: set(),
        exemption=EXEMPT.get,
        sources=(),
        reports_dir=tmp,
        ntfy_url="",
    )


def test_exempted_release_is_reported_but_not_missing(tmp_path):
    day = date(2027, 12, 31)
    r = _daily_on(day, _unemployment(day), tmp_path)
    assert r.status == "ok" and r.missing_releases == []
    (e,) = json.loads(next(tmp_path.glob("daily-*.json")).read_text())["exempted_releases"]
    assert e["release_id"] == "eurostat.unemployment"
    assert "2028-01-01" in e["exemption"] and "ea_unemployment_rate" in e["exemption"]


def test_exemption_ends_on_its_date():
    day = date(2028, 1, 1)
    r = _daily_on(day, _unemployment(day))
    assert r.status == "degraded" and r.exempted_releases == []


def test_exemption_is_judged_on_the_day_of_the_release_not_of_the_run(tmp_path):
    before = _daily_on(date(2027, 12, 29), _unemployment(date(2027, 12, 1)), tmp_path)
    assert before.expected_releases == []  # anchors the next run
    caught_up = _daily_on(date(2028, 1, 3), _unemployment(date(2027, 12, 30)), tmp_path)
    assert caught_up.status == "ok" and len(caught_up.exempted_releases) == 1


def test_exemption_day_is_utc():
    # 00:30 on 1 January in Frankfurt is still 31 December in UTC, the day first prints use
    release = dict(_unemployment(date(2028, 1, 1)), released_at=utc(2027, 12, 31, 23, 30))
    assert len(_daily_on(date(2028, 1, 1), release).exempted_releases) == 1


def test_exemption_covers_its_series_only():
    day = date(2027, 6, 1)
    r = _daily_on(day, _unemployment(day, "ea_ip_index,ea_unemployment_rate"))
    assert r.status == "degraded" and len(r.missing_releases) == 1


def test_old_degrading_findings_are_not_degraded_again(tmp_path):
    old = Finding("unscheduled_revision", "CPIAUCSL", "2019-03-01")
    stale = StepResult("build", "degraded", findings=[old])
    prints = {"us_cpi_sa_index": {date(2026, 12, 10)}}
    first = run(steps={"alfred": stale}, prints=prints, tmp=tmp_path)
    assert first.status == "degraded"  # first seen
    again = run_daily(
        NOW + timedelta(days=1),
        run_step=lambda s: [StepResult("build", "degraded", findings=[old])],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp_path,
        ntfy_url="",
    )
    assert again.status == "ok"  # the same finding, already reported yesterday
    new = Finding("unscheduled_revision", "CPIAUCSL", "2026-11-01")
    later = run_daily(
        NOW + timedelta(days=2),
        run_step=lambda s: [StepResult("build", "degraded", findings=[old, new])],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp_path,
        ntfy_url="",
    )
    assert later.status == "degraded"


def test_findings_of_an_ok_step_never_degrade(tmp_path):
    # a calendar build reports what it met and stays ok
    f = Finding("calendar_no_mapped_event", "bea:0", "2026-12-11T05:45:00+00:00")
    r = _quiet(NOW, tmp_path, steps=lambda s: [StepResult("build", findings=[f])])
    assert r.status == "ok"
    assert "calendar_no_mapped_event" in next(tmp_path.glob("daily-*.json")).read_text()


def test_publisher_degraded_without_findings_stays_degraded():
    r = run_daily(
        NOW,
        run_step=lambda s: [StepResult(s)],
        publish_store=lambda: StepResult("publish store", "degraded"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        ntfy_url="",
    )
    assert r.status == "degraded"


def test_skipped_days_are_caught_up(tmp_path):
    prints = {"us_cpi_sa_index": {date(2026, 12, 10)}}
    run(prints=prints, tmp=tmp_path)  # a run on 12-11
    late = dict(CPI, release_id="bls.ppi", released_at=utc(2026, 12, 12, 13, 30))
    r = run_daily(
        NOW + timedelta(days=3),  # 12-12 and 12-13 runs skipped
        run_step=lambda s: [StepResult(s)],
        publish_store=lambda: StepResult("p"),
        surprises=lambda since: [],
        releases=lambda: [late],
        first_print_days=lambda s: set(),
        sources=(),
        reports_dir=tmp_path,
        ntfy_url="",
    )
    assert [m["release_id"] for m in r.missing_releases] == ["bls.ppi"]


def test_notify_non_2xx_is_a_failure():
    r = run(prints={})
    assert not notify(
        r, "https://ntfy.example/t", transport=httpx.MockTransport(lambda q: httpx.Response(403))
    )
    assert r.steps[-1].findings[0].code == "ntfy_failed"


def _quiet(now, tmp, releases=lambda: [], steps=lambda s: [StepResult(s)], ntfy=""):
    return run_daily(
        now,
        run_step=steps,
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: [],
        releases=releases,
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp,
        ntfy_url=ntfy,
    )


def test_a_day_whose_releases_failed_is_checked_the_next_day(tmp_path):
    _quiet(NOW, tmp_path)  # 12-11: checked

    def down():
        raise RuntimeError("store down")

    day2 = _quiet(NOW + timedelta(days=1), tmp_path, releases=down)
    assert day2.status == "error" and day2.releases_checked_until is None
    missed = dict(CPI, released_at=utc(2026, 12, 11, 13, 30))  # between the 12-11 and 12-12 runs
    day3 = _quiet(NOW + timedelta(days=2), tmp_path, releases=lambda: [missed])
    assert [m["release_id"] for m in day3.missing_releases] == ["bls.cpi"]


def test_catch_up_is_capped(tmp_path):
    _quiet(NOW, tmp_path)
    old = dict(CPI, released_at=NOW + timedelta(days=1))
    r = _quiet(NOW + timedelta(days=30), tmp_path, releases=lambda: [old])
    assert r.missing_releases == []  # beyond max_catch_up_days (7)


def test_unannounced_findings_are_reported_again(tmp_path):
    f = Finding("unscheduled_revision", "CPIAUCSL", "2026-11-01")
    steps = lambda s: [StepResult("build", "degraded", findings=[f])]  # noqa: E731
    fail = httpx.MockTransport(lambda q: httpx.Response(500))
    real = httpx.Client

    import macro_data.daily as d

    class Failing(real):
        def __init__(self, *a, **k):
            k["transport"] = fail
            super().__init__(*a, **k)

    d.httpx.Client = Failing
    try:
        first = _quiet(NOW, tmp_path, steps=steps, ntfy="https://ntfy.example/t")
    finally:
        d.httpx.Client = real
    assert first.status == "degraded" and not first.announced
    again = _quiet(NOW + timedelta(days=1), tmp_path, steps=steps)
    assert again.status == "degraded"  # never announced: still new
    third = _quiet(NOW + timedelta(days=2), tmp_path, steps=steps)
    assert third.status == "ok"  # announced (no ntfy configured) the day before


def test_dry_run_reports_anchor_nothing(tmp_path):
    f = Finding("unscheduled_revision", "CPIAUCSL", "2026-11-01")
    steps = lambda s: [StepResult("build", "degraded", findings=[f])]  # noqa: E731
    run_daily(
        NOW,
        run_step=steps,
        publish_store=lambda: StepResult("p"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp_path,
        ntfy_url="",
        record=False,
    )
    assert _quiet(NOW + timedelta(hours=1), tmp_path, steps=steps).status == "degraded"


def test_damaged_reports_are_skipped(tmp_path):
    (tmp_path / "daily-20261210T000000Z.json").write_text("[1, 2]")
    (tmp_path / "daily-20261210T010000Z.json").write_text('{"started_at": "2026-12-10T01:00:00"}')
    (tmp_path / "daily-20261210T020000Z.json").write_text("{not json")
    assert _quiet(NOW, tmp_path).status == "ok"


def test_secrets_never_leave_the_run(tmp_path):
    def step(source):
        return [StepResult("build", "error", findings=[Finding("x", "y", "pw is s3cr3t-v")])]

    r = run_daily(
        NOW,
        run_step=step,
        publish_store=lambda: StepResult("p"),
        surprises=lambda since: [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp_path,
        ntfy_url="",
        secrets=["s3cr3t-v"],
    )
    assert "s3cr3t-v" not in next(tmp_path.glob("daily-*.json")).read_text()
    assert r.steps[0].findings[0].detail == "pw is ***"


class _Failing(httpx.Client):
    def __init__(self, *a, **k):
        k["transport"] = httpx.MockTransport(lambda q: httpx.Response(500))
        super().__init__(*a, **k)


def test_unannounced_missing_release_is_checked_again(tmp_path, monkeypatch):
    import macro_data.daily as d

    monkeypatch.setattr(d.httpx, "Client", _Failing)
    first = _quiet(NOW, tmp_path, releases=lambda: [CPI], ntfy="https://ntfy.example/t")
    assert first.missing_releases and not first.announced
    monkeypatch.undo()
    again = _quiet(NOW + timedelta(days=1), tmp_path, releases=lambda: [CPI])
    assert [m["release_id"] for m in again.missing_releases] == ["bls.cpi"]


def test_state_findings_degrade_every_day(tmp_path):
    f = Finding("series_not_in_store", "us_gdpnow", "unknown series_id")
    steps = lambda s: [StepResult("surprises", "degraded", findings=[f])]  # noqa: E731
    for day in range(3):
        assert _quiet(NOW + timedelta(days=day), tmp_path, steps=steps).status == "degraded"


def test_scrub_is_bounded_and_spares_prose():
    import time

    from macro_data.daily import scrub

    t = time.monotonic()
    scrub("a." * 50000)
    assert time.monotonic() - t < 1
    assert scrub("basic check failed") == "basic check failed"
    assert scrub("Authorization: Bearer abcdefghijklmnop.qr") == "Authorization: Bearer ***"
    assert scrub("postgresql://u:p@ss/w@nas/db") == "postgresql://u:***@nas/db"


# --- Rule 2 of 12-24: an early row in the store keeps the job degraded ---------------------------


def test_early_row_in_the_store_degrades_every_day_until_it_is_gone(tmp_path):
    early = Finding("known_before_release", "ea_hicp_yoy", "2025-12: ecb_rtd known 2026-01-06")

    def run_with(findings, day):
        def check():
            step = StepResult("known before release", findings=list(findings))
            if findings:
                step.worsen("degraded")
            return step

        return run_daily(
            NOW + timedelta(days=day),
            run_step=lambda s: [StepResult(s)],
            publish_store=lambda: StepResult("publish store"),
            surprises=lambda since: [],
            releases=lambda: [],
            first_print_days=lambda s: set(),
            early_dates=check,
            sources=("alfred",),
            reports_dir=tmp_path,
            ntfy_url="",
        )

    # the correction is added on day 2: the row stays in the store, so does the alarm
    for day in range(4):
        assert run_with([early], day).status == "degraded", day
    assert run_with([], 4).status == "ok"  # a RULE_VERSION bump republished without it


def test_unmatched_date_correction_degrades_every_day(tmp_path):
    f = Finding("date_correction_unmatched", "ea_hicp_yoy", "ecb-x: no row dated 2026-01-05")
    steps = lambda s: [StepResult("build", "degraded", findings=[f])]  # noqa: E731
    for day in range(3):
        assert _quiet(NOW + timedelta(days=day), tmp_path, steps=steps).status == "degraded"


def _ntfy_text(report):
    sent = []

    def handler(req):
        sent.append(req.content.decode())
        return httpx.Response(200)

    assert notify(report, "https://ntfy.example/t", transport=httpx.MockTransport(handler))
    return sent[0]


def test_ntfy_names_a_new_problem_under_a_lasting_alarm(tmp_path):
    held = [Finding("held_back_future", "fred_md", f"S{i}") for i in range(6)]
    early = [Finding("known_before_release", "ea_hicp_yoy", f"2026-0{i}") for i in (1, 2)]
    new = Finding("provider_history_changed", "DGS10", "2020-01-02")

    def day(n, *extra):
        steps = [
            StepResult("build", "degraded" if extra else "ok", findings=[*held, *extra]),
            StepResult("known before release", "degraded", findings=early),
        ]
        r = _quiet(NOW + timedelta(days=n), tmp_path, steps=lambda s: steps)
        assert r.status == "degraded"
        return _ntfy_text(r)

    first, second = day(0), day(1, new)
    assert "findings known_before_release (2), held_back_future (6)" in first
    assert (
        "findings provider_history_changed (1), known_before_release (2), held_back_future (6)"
        in second
    )


def test_ntfy_order_and_room():
    info = [Finding(f"info_{i}", "", "") for i in range(6)]
    # a degrading code in an ok step does not degrade the run: informational here too
    ok = StepResult("calendar", "ok", findings=[Finding("calendar_time_refused", "", ""), *info])
    state = StepResult("s", "degraded", findings=[Finding("series_not_in_store", "a", "")])
    event = StepResult("b", "degraded", findings=[info[0], Finding("unknown_series", "x", "")])
    # degraded without a degrading code (the publisher's exit 3): its findings are the cause
    refused = StepResult("p", "degraded", findings=[Finding("batch_refused", "c", "")])
    failed = StepResult("f", "error", findings=[Finding("fetch_failed", "k", "")])
    r = run(steps={"alfred": ok}, prints={})
    r.steps = [ok, state, event, refused, failed]
    r.status = "error"
    assert _ntfy_text(r).endswith(
        "findings fetch_failed (1), unknown_series (1), batch_refused (1), "
        "series_not_in_store (1), calendar_time_refused (1)"
    )
    # no room is made by dropping a problem
    many = [Finding(f"broken_{i}", "", "") for i in range(7)]
    r.steps = [ok, StepResult("f", "error", findings=many)]
    text = _ntfy_text(r)
    assert all(f.code in text for f in many) and "info_" not in text


def test_state_codes_are_degrading_codes():
    from macro_data.daily import STATE_CODES
    from macro_data.pipeline import DEGRADING

    assert {"known_before_release", "date_correction_unmatched"} <= STATE_CODES
    assert {"known_before_release", "date_correction_unmatched"} <= DEGRADING


# --- Rule 3 of 12-24: surprises since the last good run ----------------------------------------


def _surprise_run(now, tmp, *, status="ok", seen=None, record=True):
    calls = seen if seen is not None else []

    def steps(s):
        return [StepResult(s, status)]

    return run_daily(
        now,
        run_step=steps,
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: calls.append(since) or [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=("alfred",),
        reports_dir=tmp,
        ntfy_url="",
        record=record,
    ), calls


def test_surprises_after_daily_ok_runs_cover_the_last_seven_days_and_one(tmp_path):
    _surprise_run(NOW, tmp_path)
    r, calls = _surprise_run(NOW + timedelta(days=1), tmp_path)
    assert calls == [(NOW - timedelta(days=7)).date()]  # the last ok run's window start
    assert r.surprises_since == (NOW - timedelta(days=7)).date()
    assert r.status == "ok"


def test_surprises_after_a_stop_start_from_the_last_good_run(tmp_path):
    # the NAS was off 20 days: a value released on day 3 lands now with its true past date
    _surprise_run(NOW, tmp_path)
    r, calls = _surprise_run(NOW + timedelta(days=20), tmp_path)
    assert calls == [(NOW - timedelta(days=7)).date()]
    assert not [f for s in r.steps for f in s.findings]  # within the cap: nothing to say


def test_surprises_after_failed_runs_start_from_the_last_good_run(tmp_path):
    # one ALFRED key failed for 12 days (error), then a parser fix (degraded runs): not good
    _surprise_run(NOW, tmp_path)
    for day in range(1, 12):
        _surprise_run(NOW + timedelta(days=day), tmp_path, status="error")
    _surprise_run(NOW + timedelta(days=12), tmp_path, status="degraded")
    _, calls = _surprise_run(NOW + timedelta(days=13), tmp_path)
    assert calls == [(NOW - timedelta(days=7)).date()]


def test_surprise_catch_up_is_capped_and_says_so(tmp_path):
    from macro_data.daily import SURPRISE_CATCH_UP_DAYS

    _surprise_run(NOW, tmp_path)
    later = NOW + timedelta(days=SURPRISE_CATCH_UP_DAYS + 30)
    r, calls = _surprise_run(later, tmp_path)
    assert calls == [(later - timedelta(days=SURPRISE_CATCH_UP_DAYS)).date()]
    codes = [f.code for s in r.steps for f in s.findings]
    assert codes == ["surprise_catch_up_capped"]
    assert r.status == "ok"  # reported, never degrading: a capped window cannot lock itself


def test_surprises_on_a_first_run_reach_back_to_the_cap(tmp_path):
    # no report yet (the first daily run after the first load): back to the cap, said
    from macro_data.daily import SURPRISE_CATCH_UP_DAYS

    r, calls = _surprise_run(NOW, tmp_path)
    assert calls == [(NOW - timedelta(days=SURPRISE_CATCH_UP_DAYS)).date()]
    assert [f.code for s in r.steps for f in s.findings] == ["surprise_catch_up_capped"]


def test_dry_runs_never_count_as_good_runs_for_surprises(tmp_path):
    _surprise_run(NOW, tmp_path)
    _surprise_run(NOW + timedelta(days=10), tmp_path, record=False)
    _, calls = _surprise_run(NOW + timedelta(days=11), tmp_path)
    assert calls == [(NOW - timedelta(days=7)).date()]


def test_surprise_window_never_starts_after_the_usual_seven_days(tmp_path):
    # a good run "in the future" (clock moved back) never narrows the window
    _surprise_run(NOW + timedelta(days=5), tmp_path)
    _, calls = _surprise_run(NOW, tmp_path)
    assert calls == [(NOW - timedelta(days=7)).date()]


def test_surprise_catch_up_days_is_a_parameter(tmp_path):
    seen = []
    run_daily(
        NOW,
        run_step=lambda s: [StepResult(s)],
        publish_store=lambda: StepResult("publish store"),
        surprises=lambda since: seen.append(since) or [],
        releases=lambda: [],
        first_print_days=lambda s: set(),
        sources=(),
        reports_dir=tmp_path,
        ntfy_url="",
        max_surprise_catch_up_days=30,
    )
    assert seen == [(NOW - timedelta(days=30)).date()]


def test_a_silenced_degraded_run_is_no_good_run_for_surprises(tmp_path):
    # review finding 2: an unreadable release degrades day 1 only (the same finding is then
    # silenced, the verdict says ok), but its step stays degraded: no run of those days is good
    unreadable = Finding("unreadable_release", "eurostat_releases", "fetch f1: unknown wording")
    calls = []

    def day(n, steps):
        return run_daily(
            NOW + timedelta(days=n),
            run_step=steps,
            publish_store=lambda: StepResult("publish store"),
            surprises=lambda since: calls.append(since) or [],
            releases=lambda: [],
            first_print_days=lambda s: set(),
            sources=("eurostat_releases",),
            reports_dir=tmp_path,
            ntfy_url="",
        )

    broken = lambda s: [StepResult("build", "degraded", findings=[unreadable])]  # noqa: E731
    day(0, lambda s: [StepResult(s)])  # a clean run
    statuses = [day(n, broken).status for n in range(1, 11)]
    assert statuses[0] == "degraded" and set(statuses[1:]) == {"ok"}  # the verdict goes quiet
    calls.clear()
    day(11, lambda s: [StepResult(s)])  # the parser is fixed: the value lands dated day 0
    assert calls == [(NOW - timedelta(days=7)).date()]


def test_surprise_cap_finding_keeps_one_text(tmp_path):
    # a state code keeps every run degraded: the capped note repeats, identical day after day
    from macro_data.daily import SURPRISE_CATCH_UP_DAYS

    texts = set()
    for n in range(3):
        r, _ = _surprise_run(NOW + timedelta(days=n), tmp_path, status="degraded")
        texts |= {
            f.detail for s in r.steps for f in s.findings if f.code == "surprise_catch_up_capped"
        }
    assert texts == {f"no good run in the last {SURPRISE_CATCH_UP_DAYS} days"}
