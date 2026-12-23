"""Macro surprises (spec §9, §17 S3–S4; plan Task 18).

``surprise = actual − expected``, one row per series, reference period and method
(``macro_surprises``):

- **actual** = the first release of the period, on the series' headline transform computed
  **inside that release's vintage** (both levels as published at the release, spec §17 S3);
  ``released_at`` = the first print's ``known_at``.
- **expected**, always known strictly before ``released_at`` (asserted for every row):
  - ``naive``: AR(p), p ≤ ``max_p`` by BIC, fitted on the transformed series of the vintage
    known just before the release, over a ``window_years`` window; one-step forecast. Skipped
    when that vintage does not end at the period before (finding ``naive_gap``). Version 2
    (``NAIVE_V2``, the default): when the fitted AR is unstable (largest root at ``max_root``
    or above) the row says ``expectation_flag = unstable_fit``, so a user can keep or drop it,
    and it never enters the scale of later surprises; a period never published drops
    only the regression rows and forecasts whose lags touch it, where version 1 restarts its
    window after it.
  - ``nowcast``: the last nowcast of the target period known before the release (Cleveland Fed
    for CPI/PCE m/m, GDPNow for US GDP q/q SAAR; ``NOWCAST_FOR``).
  - ``survey``: quarterly releases only: the latest Philadelphia Fed SPF round published before
    the release, growth from its own h1 (jump-off) and h2 (current quarter) levels (US GDP).
- ``surprise_std`` = surprise / std of the method's past surprises released before, null under
  ``min_history``. ``naive`` version 2: 1.4826 × their median absolute deviation over the last
  ``scale_years`` (at least the last ``min_history``), which one extreme month does not move.
- ``known_at`` = the latest of its inputs' ``known_at`` (spec §17 S4), equal to ``released_at``
  in the normal case. ``method_version`` and ``params_json`` record the parameterisation: a new
  parameterisation is a new version, old rows stay.

Reads go through open-data-store only (``Store.read_asof``, via ``macro_data.read``). All vintages
of a series are read once and filtered in memory by ``known_at`` (same rule as
``read.series_asof``). Compute surprises after any backfill: a backfill that adds rows known
before an already computed release would change that row's inputs.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from statistics import median, stdev
from typing import Any

import numpy as np
import pyarrow as pa
from open_data_store.contracts.rules import conform

from macro_data import RULE_VERSION
from macro_data import read as rd
from macro_data.build import Finding
from macro_data.catalog import Catalog
from macro_data.contracts import MACRO_SERIES, MACRO_SURPRISES
from macro_data.models.ar import fit_ar, forecast_one

__all__ = [
    "NAIVE_V1",
    "NAIVE_V2",
    "NOWCAST_FOR",
    "NOWCAST_V1",
    "SURVEY_FOR",
    "SURVEY_V1",
    "MethodSpec",
    "SurpriseResult",
    "compute_surprises",
    "transform",
]

EPSILON = timedelta(microseconds=1)
# AR estimation needs at least this many target observations per parameter for a lag order to
# be a candidate (a saturated fit on a short tier-B history is degenerate).
MIN_OBS_PER_PARAM = 3
MAD_TO_STD = 1.4826  # the median absolute deviation of a normal variable × this = its std


@dataclass(frozen=True)
class MethodSpec:
    method: str
    version: int
    params: Mapping[str, Any] = field(default_factory=dict)


NAIVE_V1 = MethodSpec("naive", 1, {"max_p": 4, "window_years": 10})
# ``root_tol``: a root of 1 up to rounding is flagged whatever the linear algebra library.
NAIVE_V2 = MethodSpec(
    "naive",
    2,
    {
        "max_p": 4,
        "window_years": 10,
        "holes": "drop_rows",
        "max_root": 1.0,
        "root_tol": 1e-9,
        "scale": "mad",
        "scale_years": 5,
    },
)
NOWCAST_V1 = MethodSpec("nowcast", 1, {})
SURVEY_V1 = MethodSpec("survey", 1, {"granularity": "quarterly"})

# Expectation sources per series (documented parameters; units match the headline transform).
NOWCAST_FOR = {
    "us_cpi_sa_index": ("us_nowcast_cpi_mom", "cleveland_nowcast"),
    "us_cpi_core_sa_index": ("us_nowcast_core_cpi_mom", "cleveland_nowcast"),
    "us_pce_price_index": ("us_nowcast_pce_mom", "cleveland_nowcast"),
    "us_pce_core_price_index": ("us_nowcast_core_pce_mom", "cleveland_nowcast"),
    "us_gdp_real": ("us_gdpnow", "gdpnow"),
}
SURVEY_FOR = {"us_gdp_real": ("us_spf_rgdp_h2", "us_spf_rgdp_h1", "philly_spf")}


def _round(entry, first: Mapping) -> str:
    """Round of a first print, from where it came from (never assumed from the release id)."""
    src = first["source_code"]
    if entry.release_id == "bea.gdp" and src in ("alfred", "philly_rtdsm"):
        return "advance"
    if src == "eurostat_releases":
        if entry.frequency == "Q":
            quarter_end = _step(first["period_start"], -3) - timedelta(days=1)
            lag = (first["known_at"].date() - quarter_end).days
            if lag > 55:  # before the flashes, or a quarter without one
                return "single"
            return "preliminary_flash" if lag <= 35 else "flash"
        return "flash" if entry.release_id == "eurostat.hicp" else "single"
    return "single"


@dataclass
class SurpriseResult:
    table: pa.Table
    findings: list[Finding] = field(default_factory=list)


def _step(d: date, months: int) -> date:
    m = d.month - 1 - months
    return date(d.year + m // 12, m % 12 + 1, 1)


def _lag(frequency: str, kind: str) -> int:
    if kind == "yoy":
        return {"M": 12, "Q": 4}.get(frequency, 1)
    return 1


def transform(levels: Mapping[date, float], start: date, kind: str, frequency: str) -> float | None:
    """Headline transform of the period starting ``start`` from levels of ONE vintage."""
    if kind == "level":
        return levels.get(start)
    months = {"M": 1, "Q": 3}.get(frequency)
    if months is None:
        return None
    prev = _step(start, months * _lag(frequency, kind))
    a, b = levels.get(start), levels.get(prev)
    if a is None or b is None:
        return None
    if kind == "diff":
        return a - b
    if b == 0:
        return None
    if kind in ("mom_pct", "qoq_pct", "yoy"):
        return (a / b - 1.0) * 100.0
    if kind == "qoq_saar":
        return ((a / b) ** 4 - 1.0) * 100.0
    return None


class _Vintages:
    """Every version of a series (latest catalogue, rule version), filtered in memory."""

    def __init__(self, store, series_id: str):
        self.segs = [s for s in rd._segments(store, series_id) if not s["first_release_only"]]
        now = datetime.now(UTC)
        self.rows = {id(s): rd._versions(store, s, now) for s in self.segs}

    def asof(self, t: datetime) -> dict[date, dict]:
        covering = [s for s in self.segs if rd._covers(s, rd._local_day(s["source_code"], t))]
        if not covering:
            return {}
        rows = [
            r for r in self.rows[id(covering[0])] if r["known_at"] <= t and r["pit_tier"] != "C"
        ]
        latest = rd._latest(rows)
        return {d: r for d, r in latest.items() if r["status"] != "withdrawn"}


def _rows_by_label(store, series_id: str) -> list[dict]:
    v = _Vintages(store, series_id)
    return [r for rows in v.rows.values() for r in rows if r["pit_tier"] != "C"]


SURPRISE_KEY = (
    "source_code",
    "series_id",
    "valid_date",
    "round",
    "method",
    "method_version",
    "expectation_source",
    "rule_version",
)


def new_rows_only(table: pa.Table, published: pa.Table) -> pa.Table:
    """Rows whose key is not published yet. A published surprise is never restated: data that
    arrive later (a backfill) would change it, and the store refuses a republish with different
    values; restating is a new ``method_version`` (or ``rule_version``)."""
    if not published.num_rows or not table.num_rows:
        return table
    have = {
        tuple(r[k] for k in SURPRISE_KEY) for r in published.select(list(SURPRISE_KEY)).to_pylist()
    }
    keep = [tuple(r[k] for k in SURPRISE_KEY) not in have for r in table.to_pylist()]
    return table.filter(pa.array(keep))


def compute_surprises(
    store,
    catalog: Catalog,
    *,
    series_ids: Sequence[str] | None = None,
    methods: Sequence[MethodSpec] = (NAIVE_V2, NOWCAST_V1, SURVEY_V1),
    since: date | None = None,
    rule_version: int = RULE_VERSION,
    min_history: int = 24,
) -> SurpriseResult:
    """Surprise rows for the catalogued series (``surprise_methods``) released on or after
    ``since`` (all when None); ``surprise_std`` always uses the full past."""
    findings: list[Finding] = []
    out: list[dict] = []
    ids = series_ids or [sid for sid, e in catalog.entries.items() if e.surprise_methods]
    if not store.is_published(MACRO_SERIES.table_name):
        findings.append(Finding("catalog_not_published", "macro_series", "run catalog sync"))
        return SurpriseResult(MACRO_SURPRISES.schema.empty_table(), findings)
    for sid in ids:
        entry = catalog.entries.get(sid)
        if entry is None:
            findings.append(Finding("unknown_series", sid, "not in the catalogue"))
            continue
        kind = entry.headline_transform or "level"
        wanted = [m for m in methods if m.method in entry.surprise_methods]
        if not wanted:
            continue
        try:
            firsts = rd._table(list(rd._first_releases(store, sid)[0].values())).to_pylist()
            if not firsts:
                continue
            vint = _Vintages(store, sid)
        except KeyError as exc:  # catalogued here, not (yet) in the store's macro_series
            findings.append(Finding("series_not_in_store", sid, str(exc)))
            continue
        try:
            nowcasts = (
                _Vintages(store, NOWCAST_FOR[sid][0])
                if any(m.method == "nowcast" for m in wanted) and sid in NOWCAST_FOR
                else None
            )
        except KeyError as exc:
            findings.append(Finding("series_not_in_store", NOWCAST_FOR[sid][0], str(exc)))
            nowcasts = None
        try:
            survey = (
                (
                    _rows_by_label(store, SURVEY_FOR[sid][0]),
                    _rows_by_label(store, SURVEY_FOR[sid][1]),
                )
                if any(m.method == "survey" for m in wanted) and sid in SURVEY_FOR
                else None
            )
        except KeyError as exc:
            findings.append(Finding("series_not_in_store", SURVEY_FOR[sid][0], str(exc)))
            survey = None
        history: dict[tuple[str, int], list[tuple[datetime, float]]] = {}
        for first in sorted(firsts, key=lambda r: r["known_at"]):
            released = first["known_at"]
            wanted_row = since is None or released.date() >= since
            start = first["period_start"]
            at_release = vint.asof(released)
            levels = {d: r["value"] for d, r in at_release.items()}
            same_source = start in at_release and (
                at_release[start]["source_code"] == first["source_code"]
            )
            if kind != "level" and not same_source:
                # S3: a growth actual is computed inside ONE vintage; a first print from another
                # source than the revision vintage cannot be combined with it
                findings.append(Finding("actual_mixed_sources", sid, first["period"]))
                continue
            levels[start] = first["value"]  # the first print
            actual = transform(levels, start, kind, entry.frequency)
            if actual is None:
                findings.append(Finding("actual_unavailable", sid, first["period"]))
                continue
            prev_start = _step(
                start, {"M": 1, "Q": 3}.get(entry.frequency, 1) * _lag(entry.frequency, kind)
            )
            inputs_known = [released]
            if kind != "level" and prev_start in at_release:
                inputs_known.append(at_release[prev_start]["known_at"])
            for spec in wanted:
                exp = _expected(
                    spec, sid, entry, start, released, kind, vint, nowcasts, survey, findings
                )
                if exp is None:
                    continue
                expected, exp_known, exp_source, *used = exp
                row_params = {**dict(spec.params), **(used[0] if used else {})}
                flag = row_params.pop("flag", None)
                if not exp_known < released:
                    raise ValueError(
                        f"{sid} {first['period']} {spec.method}: expectation known "
                        f"{exp_known} is not before the release {released}"
                    )
                surprise = actual - expected
                key = (spec.method, spec.version)
                past = history.setdefault(key, [])
                if spec.params.get("scale") == "mad":
                    years = int(spec.params["scale_years"])
                    scale, row_params["scale_n"] = _mad_scale(past, released, years, min_history)
                else:
                    scale = _std_scale(past, released, min_history)
                std = surprise / scale if scale else None
                if flag is None:  # an unstable forecast never sets the scale of the others
                    past.append((released, surprise))
                if not wanted_row:
                    continue
                known = max([*inputs_known, exp_known])
                out.append(
                    {
                        "valid_date": start,
                        "known_at": known,
                        "known_at_kind": (
                            "collected"
                            if first["known_at_basis"] in ("fetch_time", "backfill_fetch")
                            else "published"
                        ),
                        "known_at_basis": first["known_at_basis"],
                        "rule_version": rule_version,
                        "source_code": "macro_data",
                        "source_doc_id": None,
                        "series_id": sid,
                        "reference_period": first["period"],
                        "round": _round(entry, first),
                        "release_id": entry.release_id or "unknown",
                        "released_at": released,
                        "actual": actual,
                        "expected": expected,
                        "surprise": surprise,
                        "surprise_std": std,
                        "method": spec.method,
                        "method_version": spec.version,
                        "expectation_source": exp_source,
                        "expectation_known_at": exp_known,
                        "expectation_flag": flag,
                        "params_json": json.dumps(
                            {**row_params, "min_history": min_history}, sort_keys=True
                        ),
                    }
                )
    out.sort(key=lambda r: (r["series_id"], r["valid_date"], r["method"], r["method_version"]))
    table = pa.Table.from_pylist(out, schema=MACRO_SURPRISES.schema)
    if table.num_rows:
        table = conform(MACRO_SURPRISES, table)
    return SurpriseResult(table, findings)


def _std_scale(past, released: datetime, min_history: int) -> float | None:
    """Standard deviation of every surprise released before."""
    values = [s for r, s in past if r < released]
    return stdev(values) if len(values) >= min_history else None


def _mad_scale(past, released: datetime, years: int, min_history: int) -> tuple[float | None, int]:
    """(robust scale, surprises used): 1.4826 × the median absolute deviation about the median
    of the surprises released before, over the last ``years`` (366 days each) or, when they hold
    fewer, the last ``min_history`` (quarterly series). None under ``min_history`` or when 0."""
    before = [(r, s) for r, s in past if r < released]
    if len(before) < min_history:
        return None, len(before)
    recent = [s for r, s in before if r >= released - timedelta(days=366 * years)]
    values = recent if len(recent) >= min_history else [s for _, s in before[-min_history:]]
    middle = median(values)
    return MAD_TO_STD * median(abs(s - middle) for s in values) or None, len(values)


def _expected(spec, sid, entry, start, released, kind, vint, nowcasts, survey, findings):
    before = released - EPSILON
    if spec.method == "naive":
        return _naive(spec, sid, entry, start, before, kind, vint, findings)
    if spec.method == "nowcast" and nowcasts is not None:
        row = nowcasts.asof(before).get(start)
        if row is None:
            findings.append(Finding("nowcast_missing", sid, start.isoformat()))
            return None
        return row["value"], row["known_at"], NOWCAST_FOR[sid][1]
    if spec.method == "survey" and survey is not None:
        if entry.frequency != "Q":
            return None  # survey surprises on quarterly releases only (spec §9)
        h2_rows, h1_rows = survey
        cands = [
            r
            for r in h2_rows
            if r["valid_date"] == start and r["known_at"] <= before and r["status"] != "withdrawn"
        ]
        if not cands:
            return None
        h2 = max(cands, key=lambda r: r["known_at"])
        jumpoff = [
            r
            for r in h1_rows
            if r["vintage_label"] == h2["vintage_label"]
            and r["valid_date"] == _step(start, 3)
            and r["known_at"] <= before
            and r["status"] != "withdrawn"
        ]
        h1 = max(jumpoff, key=lambda r: r["known_at"]) if jumpoff else None
        if h1 is None or not h1["value"]:
            findings.append(Finding("survey_jumpoff_missing", sid, h2["vintage_label"] or ""))
            return None
        levels = {_step(start, 3): h1["value"], start: h2["value"]}
        expected = transform(levels, start, kind, "Q")
        if expected is None:
            return None
        return expected, max(h2["known_at"], h1["known_at"]), SURVEY_FOR[sid][2]
    return None


def _prev(start: date, frequency: str) -> date:
    if frequency == "W":
        return start - timedelta(days=7)
    return _step(start, {"M": 1, "Q": 3}.get(frequency, 1))


def _naive(spec, sid, entry, start, before, kind, vint, findings):
    vintage = vint.asof(before)
    if not vintage:
        return None
    if entry.frequency not in ("M", "Q", "W"):
        findings.append(Finding("naive_unsupported_frequency", sid, entry.frequency))
        return None
    if entry.frequency == "W" and kind != "level":
        findings.append(Finding("naive_unsupported_frequency", sid, f"W {kind}"))
        return None
    floor = start - timedelta(days=366 * int(spec.params["window_years"]))
    levels = {d: r["value"] for d, r in vintage.items()}
    periods = sorted(d for d in levels if floor <= d < start)
    if not periods or periods[-1] != _prev(start, entry.frequency):
        findings.append(Finding("naive_gap", sid, start.isoformat()))
        return None
    if spec.params.get("holes") == "drop_rows":
        return _naive_on_grid(spec, sid, entry, start, floor, kind, vintage, levels, findings)
    # a consecutive run ending just before the period: a missing period never compresses lags
    run = [periods[-1]]
    for d in reversed(periods[:-1]):
        if _prev(run[-1], entry.frequency) != d:
            break
        run.append(d)
    periods = run[::-1]
    ys = [transform(levels, d, kind, entry.frequency) for d in periods]
    while ys and (ys[0] is None or not math.isfinite(ys[0])):
        ys.pop(0)  # the first period has no predecessor for a growth transform
    if any(y is None or not math.isfinite(y) for y in ys):
        findings.append(Finding("naive_gap", sid, start.isoformat()))
        return None
    max_p = int(spec.params["max_p"])
    try:
        fit = fit_ar(np.array(ys), max_p=max_p, min_obs_per_param=MIN_OBS_PER_PARAM)
    except ValueError:
        findings.append(Finding("naive_short_history", sid, f"{start} ({len(ys)} points)"))
        return None
    y = np.array(ys)
    known = max(vintage[d]["known_at"] for d in periods)
    return forecast_one(fit, y), known, "ar_bic"


def _naive_on_grid(spec, sid, entry, start, floor, kind, vintage, levels, findings):
    """Version 2: the window is the calendar grid back to ``floor``; a period missing from the
    vintage, or without the base of its transform, is a hole (NaN)."""
    grid = [_prev(start, entry.frequency)]
    while (d := _prev(grid[-1], entry.frequency)) >= floor:
        grid.append(d)
    grid.reverse()
    values = (transform(levels, d, kind, entry.frequency) for d in grid)
    y = np.array([math.nan if v is None else v for v in values], dtype=float)
    try:
        fit = fit_ar(
            y, max_p=int(spec.params["max_p"]), min_obs_per_param=MIN_OBS_PER_PARAM, holes=True
        )
    except ValueError:
        n = int(np.isfinite(y).sum())
        findings.append(Finding("naive_short_history", sid, f"{start} ({n} points)"))
        return None
    expected = forecast_one(fit, y)
    if not math.isfinite(expected):  # a lag the forecast needs was never published
        findings.append(Finding("naive_gap", sid, start.isoformat()))
        return None
    known = max(vintage[d]["known_at"] for d in grid if d in vintage)
    unstable = fit.root >= spec.params["max_root"] - spec.params["root_tol"]
    used = {
        "n_obs": fit.n_obs,
        "p": fit.p,
        "root": round(fit.root, 6),
        "flag": "unstable_fit" if unstable else None,
    }
    return expected, known, "ar_bic", used
