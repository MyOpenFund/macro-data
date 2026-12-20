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
    "check_surprises",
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


def check_ea_first_releases(first: Sequence[Mapping], series_id: str) -> Check:
    """2. Euro-area HICP: first prints from the news releases back to 2015."""
    name = f"{series_id}_first_releases"
    flash = [r for r in first if r["source_code"] == "eurostat_releases"]
    if not flash:
        return Check(name, False, "no first print from eurostat_releases")
    earliest = min(r["period_start"] for r in flash)
    return Check(name, earliest <= date(2015, 3, 1), f"{len(flash)} flashes from {earliest}")


def check_fredmd_vs_alfred(
    pairs: Iterable[tuple[str, str, float, float]], tolerance: float = 0.005
) -> Check:
    """3. FRED-MD vs ALFRED: (series, vintage, fredmd value, alfred value as known then)."""
    pairs = list(pairs)
    bad = [p for p in pairs if abs(p[2] - p[3]) > tolerance * max(abs(p[3]), 1e-9)]
    detail = f"{len(pairs)} compared, {len(bad)} beyond {tolerance:.1%}"
    if bad:
        detail += "; e.g. " + ", ".join(f"{s} {v}" for s, v, *_ in bad[:5])
    return Check("fredmd_vs_alfred", bool(pairs) and not bad, detail)


def check_curves_last_year(last_days: Mapping[str, date | None], year: int) -> Check:
    """4. Curves present for the last full year (the German linker is deferred, chantier 2)."""
    missing = [k for k, d in last_days.items() if d is None or d.year < year]
    return Check(
        "curves_last_year",
        not missing,
        f"{len(last_days) - len(missing)}/{len(last_days)} curves reach {year}"
        + (f"; missing {', '.join(missing)}" if missing else "")
        + "; German 10y linker deferred to chantier 2",
    )


def check_surprises(rows: Sequence[Mapping]) -> Check:
    """5. Surprises: CPI core nowcast from 2013-08 and naive since 2010; US GDP nowcast; every
    expectation known strictly before its release."""
    early = [r for r in rows if not r["expectation_known_at"] < r["released_at"]]

    def first(sid, method):
        days = [r["valid_date"] for r in rows if r["series_id"] == sid and r["method"] == method]
        return min(days) if days else None

    cpi_nc = first("us_cpi_core_sa_index", "nowcast")
    cpi_naive = first("us_cpi_core_sa_index", "naive")
    gdp_nc = first("us_gdp_real", "nowcast")
    ok = (
        not early
        and cpi_nc is not None
        and cpi_nc <= date(2013, 9, 1)
        and cpi_naive is not None
        and cpi_naive <= date(2010, 12, 1)
        and gdp_nc is not None
    )
    return Check(
        "surprises",
        ok,
        f"CPI core nowcast from {cpi_nc}, naive from {cpi_naive}; GDP nowcast from {gdp_nc}; "
        f"{len(early)} expectation(s) not before release",
    )


# FRED-MD columns compared with the ALFRED series of the same name (criterion 3).
FREDMD_PAIRS = (("INDPRO", "INDPRO"), ("UNRATE", "UNRATE"), ("CPIAUCSL", "CPIAUCSL"))


def run(store, *, now: datetime | None = None) -> list[Check]:
    """All checks on a store (the real one on the Mac or the NAS); a check whose data cannot be
    read fails with the reason, the others still run."""
    out = []
    for fn in (_run_checks,):
        try:
            out.extend(fn(store, now or datetime.now(UTC)))
        except (KeyError, ValueError) as exc:
            out.append(Check("acceptance", False, f"data unavailable: {exc}"))
    return out


def _run_checks(store, now: datetime) -> list[Check]:
    from macro_data import read as rd
    from macro_data.surprises import _Vintages

    checks = []
    v = _Vintages(store, "us_cpi_core_sa_index")
    versions = [r for rows in v.rows.values() for r in rows]
    checks.append(
        check_cpi_core_vintages(
            versions, rd.first_release(store, "us_cpi_core_sa_index").to_pylist()
        )
    )
    checks.append(
        check_ea_first_releases(rd.first_release(store, "ea_hicp_yoy").to_pylist(), "ea_hicp_yoy")
    )
    pairs = []
    for mnemonic, alfred_id in (
        ("INDPRO", "INDPRO"),
        ("UNRATE", "UNRATE"),
        ("CPIAUCSL", "CPIAUCSL"),
    ):
        sid_md = f"us_fredmd_{mnemonic.lower()}"
        try:
            md = _Vintages(store, sid_md)
        except KeyError:
            continue
        al = _VintagesOf(store, alfred_id)
        md_rows = [r for rows in md.rows.values() for r in rows]
        for label in sorted({r["vintage_label"] for r in md_rows if r["vintage_label"]})[-3:]:
            at = max(r["known_at"] for r in md_rows if r["vintage_label"] == label)
            vint = {r["valid_date"]: r for r in md_rows if r["vintage_label"] == label}
            known = al(at) if al else {}
            for d, r in sorted(vint.items())[-3:]:
                if d in known and r["value"] is not None:
                    pairs.append((mnemonic, label, r["value"], known[d]["value"]))
    checks.append(check_fredmd_vs_alfred(pairs))
    last = {}
    for sid in ("us_ust_par_10y", "us_ust_real_10y", "ea_yc_aaa_10y", "de_bund_yield_10y"):
        try:
            t = rd.series_asof(store, sid, now, allow_tier_c=True).to_pylist()
        except KeyError:
            t = []
        last[sid] = max((r["period_start"] for r in t), default=None)
    checks.append(check_curves_last_year(last, now.year - 1))
    checks.append(
        check_surprises(
            [
                *rd.surprises(store, method="nowcast", as_of=now).to_pylist(),
                *rd.surprises(store, method="naive", as_of=now).to_pylist(),
            ]
        )
    )
    return checks


def _VintagesOf(store, alfred_id: str):
    """as-of reader of the catalogue series served by ALFRED key ``alfred_id`` (or None)."""
    from macro_data import read as rd
    from macro_data.surprises import _Vintages

    cat = rd.catalog(store, source_code="alfred", provider_key=alfred_id).to_pylist()
    if not cat:
        return None
    v = _Vintages(store, cat[0]["series_id"])
    return v.asof
