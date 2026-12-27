"""``naive`` version 2 (rule D3d) on real monthly series: unstable fits, holes, robust scale."""

import csv
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from test_surprises import CAT, make_store, obs

from macro_data import surprises as sp
from macro_data.surprises import NAIVE_V1, NAIVE_V2, MethodSpec, compute_surprises

FIX = Path(__file__).parent / "fixtures/surprises/us_monthly.csv"
SERIES = {
    "PAYEMS": "us_payrolls",
    "UNRATE": "us_unemployment_rate",
    "CPILFESL": "us_cpi_core_sa_index",
}


def printed(start, day=5):
    y, m = start.year + start.month // 12, start.month % 12 + 1
    return datetime(y, m, day, 13, 30, tzinfo=UTC)


def real_rows(key):
    out = []
    for r in csv.DictReader(FIX.read_text().splitlines()):
        start = date.fromisoformat(r["period"] + "-01")
        if r[key]:
            out.append(
                obs("alfred", key, SERIES[key], start, r["period"], float(r[key]), printed(start))
            )
    return out


SINCE = date(2021, 3, 1)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    data = [r for k in SERIES for r in real_rows(k)]
    both = {"series_ids": list(SERIES.values()), "methods": [NAIVE_V1, NAIVE_V2]}
    with make_store(tmp_path_factory.mktemp("v2"), "real", data) as store:
        return compute_surprises(store, CAT, **both), compute_surprises(
            store, CAT, since=SINCE, **both
        )


@pytest.fixture(scope="module")
def real(runs):
    return runs[0]


def rows(res, sid, version):
    return {
        r["reference_period"]: r
        for r in res.table.to_pylist()
        if r["series_id"] == sid and r["method_version"] == version
    }


def params(r):
    return json.loads(r["params_json"])


def test_default_is_version_2():
    import inspect

    methods = inspect.signature(compute_surprises).parameters["methods"].default
    assert NAIVE_V2 in methods and NAIVE_V1 not in methods
    assert dict(NAIVE_V1.params) == {"max_p": 4, "window_years": 10}


@pytest.mark.slow
def test_may_2020_unstable_fit_published_with_its_flag(real):
    for sid, absurd in (("us_payrolls", -100_000), ("us_unemployment_rate", 30)):
        v1, v2 = rows(real, sid, 1), rows(real, sid, 2)
        assert abs(v1["2020-05"]["expected"]) > abs(absurd)
        assert v2["2020-05"]["expected"] == v1["2020-05"]["expected"]
        assert v2["2020-05"]["expectation_flag"] == "unstable_fit"
        assert v2["2020-04"]["expectation_flag"] is None and "2020-08" in v2
        assert v1["2020-05"]["expectation_flag"] is None  # version 1 never looked
        for r in v2.values():
            assert (params(r)["root"] >= 1) == (r["expectation_flag"] == "unstable_fit")
            assert "flag" not in params(r)


@pytest.mark.slow
def test_unstable_forecasts_never_set_the_scale_of_the_others(real):
    v2 = rows(real, "us_payrolls", 2)
    june = v2["2021-06"]
    kept = [
        r
        for r in v2.values()
        if r["released_at"] < june["released_at"]
        and r["released_at"] >= june["released_at"] - timedelta(days=366 * 5)
        and r["expectation_flag"] is None
    ]
    assert params(june)["scale_n"] == len(kept)


def test_surprise_std_is_usable_after_2020(real):
    def spread(version):
        r = rows(real, "us_payrolls", version)
        return np.std([x["surprise_std"] for p, x in r.items() if p >= "2022"])

    assert spread(1) < 0.1  # crushed by spring 2020
    assert 0.6 < spread(2) < 1.4


@pytest.mark.slow
def test_october_2025_hole_costs_only_its_neighbours(real):
    v1, v2 = rows(real, "us_cpi_core_sa_index", 1), rows(real, "us_cpi_core_sa_index", 2)
    after = [f"2026-{m:02d}" for m in range(1, 9)]
    assert not any(p in v1 for p in after)  # version 1 loses most of a year
    assert "2025-12" not in v2  # November's growth has no October level
    assert all(p in v2 for p in after[2:])
    assert all(params(v2[p])["n_obs"] >= 105 for p in after[2:])
    u = rows(real, "us_unemployment_rate", 2)
    assert "2025-11" not in u and all(p in u for p in after[2:])


def test_params_say_what_was_used(real):
    r = rows(real, "us_payrolls", 2)["2024-06"]
    p = params(r)
    fixed = {k: p[k] for k in ("max_p", "window_years", "max_root", "scale", "scale_years")}
    assert fixed == {
        "max_p": 4,
        "window_years": 10,
        "max_root": 1.0,
        "scale": "mad",
        "scale_years": 5,
    }
    assert 1 <= p["p"] <= 4 and p["n_obs"] > 100 and p["min_history"] == 24
    assert 55 <= p["scale_n"] <= 61
    assert set(params(rows(real, "us_payrolls", 1)["2024-06"])) == {
        "max_p",
        "window_years",
        "min_history",
    }


def test_scale_is_reproducible_from_the_published_rows(real):
    v2 = sorted(rows(real, "us_payrolls", 2).values(), key=lambda r: r["released_at"])
    for r in v2[60:80] + v2[-5:]:
        since = r["released_at"] - timedelta(days=366 * 5)
        past = [
            x["surprise"]
            for x in v2
            if since <= x["released_at"] < r["released_at"] and x["expectation_flag"] is None
        ]
        mad = np.median(np.abs(np.array(past) - np.median(past)))
        assert r["surprise_std"] == pytest.approx(r["surprise"] / (1.4826 * mad))
        assert params(r)["scale_n"] == len(past)


def test_first_std_after_24_surprises(real):
    v2 = sorted(rows(real, "us_cpi_core_sa_index", 2).values(), key=lambda r: r["released_at"])
    assert [r["surprise_std"] is None for r in v2[:26]] == [True] * 24 + [False] * 2


# --- the scale and the limit alone --------------------------------------------------------------

DAY = datetime(2020, 1, 1, tzinfo=UTC)


def test_scale_window_floor_and_ties():
    quarters = [(DAY + timedelta(days=91 * i), float(i % 5)) for i in range(40)]
    now = DAY + timedelta(days=91 * 40)
    scale, n = sp._mad_scale(quarters, now, years=5, min_history=24)
    assert n == 24 and scale == pytest.approx(1.4826 * 1.0)  # 5 years hold 20: the last 24
    months = [(DAY + timedelta(days=30 * i), float(i % 5)) for i in range(100)]
    now = DAY + timedelta(days=30 * 100)
    assert sp._mad_scale(months, now, years=5, min_history=24)[1] == 61
    widening = [(DAY + timedelta(days=91 * i), float(i % 5) * (1 + i)) for i in range(40)]
    late = DAY + timedelta(days=91 * 40)
    assert sp._mad_scale(widening, late, years=5, min_history=24) == sp._mad_scale(
        widening[-24:], late, years=5, min_history=24
    )  # the last 24, not the first
    edge = now - timedelta(days=366 * 5)
    assert sp._mad_scale([(edge, 1.0), *months[-60:]], now, years=5, min_history=24)[1] == 61
    assert sp._mad_scale(months[:23], now, years=5, min_history=24) == (None, 23)
    same = [*months, (now, 1e9)]  # released at the same instant: not past
    assert sp._mad_scale(same, now, years=5, min_history=24)[1] == 61


def test_scale_zero_is_null_and_one_outlier_changes_little():
    flat = [(DAY + timedelta(days=30 * i), 2.0) for i in range(30)]
    now = DAY + timedelta(days=30 * 60)
    assert sp._mad_scale(flat, now, years=5, min_history=24)[0] is None
    rng = np.random.default_rng(5)
    calm = [(DAY + timedelta(days=30 * i), float(v)) for i, v in enumerate(rng.normal(0, 80, 59))]
    before = sp._mad_scale(calm, now, years=5, min_history=24)[0]
    april = sp._mad_scale([*calm, (now - timedelta(days=1), -20_000.0)], now, 5, 24)[0]
    assert april == pytest.approx(before, rel=0.1)


def _series(tmp_path, name, values, first=date(2012, 1, 1)):
    data, start = [], first
    for v in values:
        if v is not None:
            data.append(
                obs(
                    "alfred",
                    "UNRATE",
                    "us_unemployment_rate",
                    start,
                    f"{start:%Y-%m}",
                    v,
                    printed(start),
                )
            )
        start = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    return make_store(tmp_path, name, data)


@pytest.mark.slow
def test_root_exactly_on_the_limit_is_flagged(tmp_path):
    # a straight line: slope 1, root 1 up to rounding, which must not decide
    with _series(tmp_path, "line", [5 + 0.1 * i for i in range(30)]) as store:
        res = compute_surprises(store, CAT, series_ids=["us_unemployment_rate"], methods=[NAIVE_V2])
    flags = set(res.table["expectation_flag"].to_pylist())
    assert res.table.num_rows > 10 and flags == {"unstable_fit"}
    assert set(res.table["surprise_std"].to_pylist()) == {None}  # nothing to scale with


def test_a_run_since_a_date_publishes_the_rows_of_the_full_run(runs):
    # the daily job computes the last days only: same rows, scale included
    full, recent = (r.table.to_pylist() for r in runs)
    assert recent == [r for r in full if r["released_at"].date() >= SINCE]
    assert len(recent) > 300


@pytest.mark.slow
def test_two_periods_released_together(tmp_path):
    # the later one has no previous period in the vintage before: no row, never a stale lag
    rng = np.random.default_rng(2)
    data, start = [], date(2012, 1, 1)
    for i in range(40):
        at = printed(start) if i != 38 else printed(date(2015, 4, 1))
        value = 5 + float(rng.normal())
        data.append(
            obs("alfred", "UNRATE", "us_unemployment_rate", start, f"{start:%Y-%m}", value, at)
        )
        start = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    assert data[38]["known_at"] == data[39]["known_at"]
    with make_store(tmp_path, "pair", data) as store:
        res = compute_surprises(store, CAT, series_ids=["us_unemployment_rate"], methods=[NAIVE_V2])
    got = {r["reference_period"] for r in res.table.to_pylist()}
    assert "2015-03" in got and "2015-04" not in got


@pytest.mark.slow
def test_weekly_hole(tmp_path):
    rng = np.random.default_rng(4)
    data = []
    for i in range(80):
        if i == 60:
            continue
        d = date(2015, 1, 3) + timedelta(days=7 * i)
        at = datetime(d.year, d.month, d.day, 13, 30, tzinfo=UTC) + timedelta(days=5)
        value = 300_000 + float(rng.normal(0, 5000))
        data.append(
            obs("alfred", "ICSA", "us_initial_claims", d, d.isoformat(), value, at, freq="W")
        )
    with make_store(tmp_path, "w", data) as store:
        res = compute_surprises(store, CAT, series_ids=["us_initial_claims"], methods=[NAIVE_V2])
    got = {r["valid_date"]: params(r) for r in res.table.to_pylist()}
    last = date(2015, 1, 3) + timedelta(days=7 * 79)
    assert got[last]["n_obs"] == 79 - 4 - 5
    assert date(2015, 1, 3) + timedelta(days=7 * 61) not in got


@pytest.mark.parametrize(
    "sid, period, expected, std",
    [
        ("us_payrolls", "2015-06", 270.4449437143858, -0.6253082370452143),
        ("us_payrolls", "2020-05", -200676.44408378532, 108.88654507531908),
        ("us_unemployment_rate", "2024-06", 4.0315884077473925, 0.026469863033412564),
        ("us_cpi_core_sa_index", "2015-06", 0.13985257493354697, 0.2542959737441855),
        ("us_cpi_core_sa_index", "2024-06", 0.17078087570208694, -0.6463075720692069),
    ],
)
def test_version_1_values_are_those_before_version_2(real, sid, period, expected, std):
    # computed by the code before version 2; the tolerance is for the linear algebra library
    r = rows(real, sid, 1)[period]
    assert r["expected"] == pytest.approx(expected, rel=1e-8)
    assert r["surprise_std"] == pytest.approx(std, rel=1e-6)


def test_version_1_unchanged_by_the_new_parameters(real):
    old = MethodSpec("naive", 1, {"max_p": 4, "window_years": 10})
    assert old == NAIVE_V1
    v1 = rows(real, "us_payrolls", 1)
    ordered = sorted(v1.values(), key=lambda r: r["released_at"])
    r = ordered[100]
    past = [x["surprise"] for x in ordered[:100]]
    assert r["surprise_std"] == pytest.approx(r["surprise"] / np.std(past, ddof=1))


def test_refusal_does_not_degrade_the_run():
    from macro_data.pipeline import DEGRADING

    assert "naive_gap" not in DEGRADING
