"""Real-data acceptance checks (spec §11 acceptance 1–5; plan Task 20).

``run(store)`` reads the store through ``macro_data.read`` and returns one ``Check`` per
criterion; ``macro-data acceptance`` prints them and exits 1 on any failure. Each check is a pure
function over rows, so the same logic is tested on fixtures (CI) and run on the real store (the
Mac, then the NAS). Criterion 6 (a full daily run ``ok``, then a planted missing release
``degraded``) is run by the operator through ``macro-data daily``.

Spot values are not asserted here (they need a human reading the published releases); the checks
verify coverage, the point-in-time ordering and the source agreement the spec asks for.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

__all__ = [
    "Check",
    "check_cpi_core_vintages",
    "check_curves_last_year",
    "check_ea_first_releases",
    "check_fredmd_vs_alfred",
    "check_known_before_release",
    "check_surprises",
    "early_values",
    "known_before_release",
    "run",
]


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


def check_cpi_core_vintages(versions: Sequence[Mapping], first: Sequence[Mapping]) -> Check:
    """1. US core CPI: vintages since ALFRED's start, and the 2008-09 first release present."""
    name = "us_cpi_core_vintages"
    days = sorted({v["known_at"].date() for v in versions})
    sep08 = [r for r in first if r["period"] == "2008-09"]
    if not days:
        return Check(name, False, "no version stored")
    ok = bool(sep08) and days[0] <= date(2008, 10, 31) and len(days) >= 200
    return Check(
        name,
        ok,
        f"{len(days)} vintage days from {days[0]}; 2008-09 first release "
        f"{sep08[0]['value'] if sep08 else 'missing'}",
    )


def _months(d: date) -> int:
    return d.year * 12 + d.month - 1


def check_ea_first_releases(
    first: Sequence[Mapping],
    series_id: str,
    *,
    since: date,
    step_months: int,
    now: date,
    max_gaps: int = 2,
    max_lag_months: int = 7,
) -> Check:
    """2. Euro-area first prints from the news releases: back to ``since``, at most ``max_gaps``
    missing periods (a release excluded for a correction in place leaves one), and recent (the
    latest period at most ``max_lag_months`` before ``now``)."""
    name = f"{series_id}_first_releases"
    flash = sorted({r["period_start"] for r in first if r["source_code"] == "eurostat_releases"})
    if not flash:
        return Check(name, False, "no first print from eurostat_releases")
    have = {_months(d) for d in flash}
    span = range(_months(flash[0]), _months(flash[-1]) + 1, step_months)
    gaps = [m for m in span if m not in have]
    recent = _months(now) - _months(flash[-1]) <= max_lag_months
    ok = flash[0] <= since and len(gaps) <= max_gaps and recent
    return Check(
        name,
        ok,
        f"{len(flash)} periods {flash[0]}..{flash[-1]}; {len(gaps)} missing"
        + ("" if recent else "; latest too old"),
    )


def check_fredmd_vs_alfred(
    pairs: Iterable[tuple[str, str, float, float]],
    tolerance: float = 0.005,
    expected: Sequence[str] = (),
) -> Check:
    """3. FRED-MD vs ALFRED: (series, vintage, fredmd value, alfred value as known then)."""
    pairs = list(pairs)
    bad = [p for p in pairs if abs(p[2] - p[3]) > tolerance * max(abs(p[3]), 1e-9)]
    compared = {p[0] for p in pairs}
    missing = [s for s in expected if s not in compared]
    detail = f"{len(pairs)} compared, {len(bad)} beyond {tolerance:.1%}"
    if bad:
        detail += "; e.g. " + ", ".join(f"{s} {v}" for s, v, *_ in bad[:5])
    if missing:
        detail += f"; not compared: {', '.join(missing)}"
    return Check("fredmd_vs_alfred", bool(pairs) and not bad and not missing, detail)


def check_curves_last_year(
    days: Mapping[str, Sequence[date]], year: int, min_days: int = 200
) -> Check:
    """4. Curves cover the last full year: at least ``min_days`` observation days in ``year``
    (about 250 business days; the German 10y linker is deferred, chantier 2)."""
    counts = {k: sum(1 for d in v if d.year == year) for k, v in days.items()}
    short = [k for k, n in counts.items() if n < min_days]
    return Check(
        "curves_last_year",
        bool(counts) and not short,
        f"{len(counts) - len(short)}/{len(counts)} curves with >= {min_days} days in {year}"
        + (f"; short: {', '.join(f'{k} ({counts[k]})' for k in short)}" if short else "")
        + "; German 10y linker deferred to chantier 2",
    )


def check_surprises(rows: Sequence[Mapping]) -> Check:
    """5. Surprises: CPI core nowcast from 2013-08 and naive since 2010; US GDP nowcast and SPF
    survey; every expectation known strictly before its release."""
    early = [r for r in rows if not r["expectation_known_at"] < r["released_at"]]

    def first(sid, method):
        days = [r["valid_date"] for r in rows if r["series_id"] == sid and r["method"] == method]
        return min(days) if days else None

    cpi_nc = first("us_cpi_core_sa_index", "nowcast")
    cpi_naive = first("us_cpi_core_sa_index", "naive")
    gdp_nc = first("us_gdp_real", "nowcast")
    gdp_sv = first("us_gdp_real", "survey")
    ok = (
        not early
        and cpi_nc is not None
        and cpi_nc <= date(2013, 9, 1)
        and cpi_naive is not None
        and cpi_naive <= date(2010, 12, 1)
        and gdp_nc is not None
        and gdp_sv is not None
    )
    return Check(
        "surprises",
        ok,
        f"CPI core nowcast from {cpi_nc}, naive from {cpi_naive}; GDP nowcast from {gdp_nc}, "
        f"survey from {gdp_sv}; "
        f"{len(early)} expectation(s) not before release",
    )


def early_values(
    vintages: Iterable[Mapping], official: Iterable[Mapping], series_id: str
) -> list[tuple[str, str, str]]:
    """``(series, period, detail)`` for every period whose first vintage from a provider that
    dates by the day is known before its official first release. Rows already corrected that are
    still early count too: the correction is then wrong."""
    released: dict[date, datetime] = {}
    for r in official:
        d = r["valid_date"]
        released[d] = min(released.get(d, r["known_at"]), r["known_at"])
    first: dict[date, Mapping] = {}
    for r in vintages:
        if r["pit_tier"] != "C" and r["value"] is not None:
            d = r["valid_date"]
            if d not in first or r["known_at"] < first[d]["known_at"]:
                first[d] = r
    return [
        (
            series_id,
            r["period"],
            f"{r['source_code']} known {r['known_at']:%Y-%m-%d %H:%M} UTC, "
            f"released {released[d]:%Y-%m-%d %H:%M} UTC",
        )
        for d, r in sorted(first.items())
        if d in released and r["known_at"] < released[d]
    ]


def check_known_before_release(early: Sequence[tuple[str, str, str]]) -> Check:
    """6. No first value of a period dated before its official release, beyond the corrected ones.
    A revision dated too early is not seen: the releases give first values only."""
    shown = "; ".join(f"{s} {p}: {d}" for s, p, d in early[:3])
    return Check("known_before_release", not early, f"{len(early)} value(s) early. {shown}".strip())


# FRED-MD columns compared with the ALFRED series of the same name (criterion 3).
FREDMD_PAIRS = (("INDPRO", "INDPRO"), ("UNRATE", "UNRATE"), ("CPIAUCSL", "CPIAUCSL"))


def run(store, *, now: datetime | None = None) -> list[Check]:
    """All checks on a store (the real one on the Mac or the NAS). Each check runs on its own: one
    whose data cannot be read fails with the reason, the others still run."""
    now = now or datetime.now(UTC)
    out = []
    for name, fn in _CHECKS:
        try:
            out.append(fn(store, now))
        except Exception as exc:  # noqa: BLE001 - a check failing to read is a failed check
            from macro_data.redact import scrub

            out.append(
                Check(name, False, f"data unavailable: {type(exc).__name__}: {scrub(str(exc))}")
            )
    return out


def _cpi(store, now: datetime) -> Check:
    from macro_data import read as rd
    from macro_data.surprises import _Vintages

    v = _Vintages(store, "us_cpi_core_sa_index")
    versions = [r for rows in v.rows.values() for r in rows]
    return check_cpi_core_vintages(
        versions, rd.first_release(store, "us_cpi_core_sa_index").to_pylist()
    )


def _hicp(store, now: datetime) -> Check:
    from macro_data import read as rd

    return check_ea_first_releases(
        rd.first_release(store, "ea_hicp_yoy").to_pylist(),
        "ea_hicp_yoy",
        since=date(2001, 10, 1),
        step_months=1,
        now=now.date(),
        max_lag_months=3,
    )


def _gdp(store, now: datetime) -> Check:
    from macro_data import read as rd

    return check_ea_first_releases(
        rd.first_release(store, "ea_gdp_qoq").to_pylist(),
        "ea_gdp_qoq",
        since=date(2001, 4, 1),
        step_months=3,
        now=now.date(),
        max_lag_months=7,
    )


def _ea_since_2001(series_id: str):
    def check(store, now: datetime) -> Check:
        from macro_data import read as rd

        return check_ea_first_releases(
            rd.first_release(store, series_id).to_pylist(),
            series_id,
            since=date(2001, 10, 1),
            step_months=1,
            now=now.date(),
            max_lag_months=3,
        )

    return check


def _fredmd(store, now: datetime) -> Check:
    from macro_data.surprises import _Vintages

    pairs = []
    for mnemonic, alfred_id in FREDMD_PAIRS:
        md = _Vintages(store, f"us_fredmd_{mnemonic.lower()}")
        al = _VintagesOf(store, alfred_id)
        md_rows = [r for rows in md.rows.values() for r in rows]
        for label in sorted({r["vintage_label"] for r in md_rows if r["vintage_label"]})[-3:]:
            at = max(r["known_at"] for r in md_rows if r["vintage_label"] == label)
            vint = {r["valid_date"]: r for r in md_rows if r["vintage_label"] == label}
            known = al(at) if al else {}
            for d, r in sorted(vint.items())[-3:]:
                if d in known and r["value"] is not None:
                    pairs.append((mnemonic, label, r["value"], known[d]["value"]))
    return check_fredmd_vs_alfred(pairs, expected=[m for m, _ in FREDMD_PAIRS])


CURVES = ("us_ust_par_10y", "us_ust_real_10y", "ea_yc_aaa_10y", "de_bund_yield_10y")


def _curves(store, now: datetime) -> Check:
    from macro_data import read as rd

    days = {}
    for sid in CURVES:
        try:
            t = rd.series_asof(store, sid, now, allow_tier_c=True).to_pylist()
        except KeyError:
            t = []
        days[sid] = [r["period_start"] for r in t]
    return check_curves_last_year(days, now.year - 1)


def _surprises(store, now: datetime) -> Check:
    from macro_data import read as rd

    return check_surprises(
        [
            r
            for method in ("nowcast", "naive", "survey")
            for r in rd.surprises(store, method=method, as_of=now).to_pylist()
        ]
    )


# Series dated by a provider's vintage day -> the series holding its official first releases.
OFFICIAL_RELEASES = {
    "ea_hicp_yoy": "ea_hicp_yoy",
    "ea_unemployment_rate": "ea_unemployment_rate",
    "ea_gdp_real": "ea_gdp_qoq",
}


def known_before_release(store) -> list[tuple[str, str, str]]:
    """``early_values`` of every pair of ``OFFICIAL_RELEASES`` in the store. A new case is for a
    human to check and to add to ``calendar/date_corrections.toml``; nothing corrects it alone.
    Once its row is published, the correction only adds the corrected row beside it (published
    rows are never changed): the early row stays, and is reported, until a ``RULE_VERSION`` bump
    republishes the rows without it."""
    from macro_data import read as rd

    out: list[tuple[str, str, str]] = []
    now = datetime.now(UTC)
    for sid, official in OFFICIAL_RELEASES.items():
        try:
            dated = [s for s in rd._segments(store, sid) if not s["first_release_only"]]
            prints = [s for s in rd._segments(store, official) if s["first_release_only"]]
        except KeyError:  # not in this store's catalogue
            continue
        out += early_values(
            [r for s in dated for r in rd._versions(store, s, now)],
            [r for s in prints for r in rd._versions(store, s, now)],
            sid,
        )
    return out


def _early(store, now: datetime) -> Check:
    return check_known_before_release(known_before_release(store))


_CHECKS = (
    ("us_cpi_core_vintages", _cpi),
    ("ea_hicp_yoy_first_releases", _hicp),
    ("ea_gdp_qoq_first_releases", _gdp),
    *(
        (f"{sid}_first_releases", _ea_since_2001(sid))
        for sid in ("ea_unemployment_rate", "ea_ip_mom", "ea_retail_mom")
    ),
    ("fredmd_vs_alfred", _fredmd),
    ("curves_last_year", _curves),
    ("surprises", _surprises),
    ("known_before_release", _early),
)


def _VintagesOf(store, alfred_id: str):
    """as-of reader of the catalogue series served by ALFRED key ``alfred_id`` (or None)."""
    from macro_data import read as rd
    from macro_data.surprises import _Vintages

    cat = rd.catalog(store, source_code="alfred", provider_key=alfred_id).to_pylist()
    if not cat:
        return None
    v = _Vintages(store, cat[0]["series_id"])
    return v.asof
