"""Curve dating in the build (spec §17 B1): rule time at publication, tier C first capture."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from macro_data.adapters.treasury import TreasuryAdapter
from macro_data.archive import FetchResult, RawArchive
from macro_data.build import build_observations
from macro_data.catalog import load_catalog
from macro_data.timing import load_rules

FIX = Path(__file__).parent / "fixtures" / "treasury"
CAT = load_catalog()
RULES = load_rules()


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def put(archive, xml: bytes, at, year="2025"):
    archive.put(FetchResult("treasury", f"par:{year}", "par", xml, "x", at, "ok"))


def entry(day: str, ten: str) -> bytes:
    return (
        f'<entry><content type="application/xml"><m:properties>'
        f'<d:NEW_DATE m:type="Edm.DateTime">{day}T00:00:00</d:NEW_DATE>'
        f'<d:BC_10YEAR m:type="Edm.Double">{ten}</d:BC_10YEAR>'
        f"</m:properties></content></entry>"
    ).encode()


def feed(*entries: bytes) -> bytes:
    head = (FIX / "par_2025.xml").read_bytes().split(b"<entry>", 1)[0]
    return head + b"".join(entries) + b"</feed>"


NOW = datetime(2026, 12, 31, tzinfo=UTC)


def build(archive, now=NOW):
    return build_observations(
        archive,
        CAT,
        RULES,
        {"treasury": TreasuryAdapter()},
        source_code="treasury",
        rule_version=1,
        now=now,
    )


@pytest.fixture
def archive(tmp_path):
    return RawArchive(tmp_path / "a")


def ten(res):
    return sorted(
        (r for r in res.table.to_pylist() if r["provider_key"] == "par:10y"),
        key=lambda r: (r["valid_date"], r["known_at"]),
    )


def test_first_capture_is_tier_c_at_fetch_time(archive):
    put(archive, feed(entry("2025-01-02", "4.57"), entry("2025-01-03", "4.60")), utc(2025, 1, 4))
    rows = ten(build(archive))
    assert [(r["pit_tier"], r["known_at_basis"]) for r in rows] == [("C", "backfill_fetch")] * 2
    assert all(r["known_at"] == utc(2025, 1, 4) for r in rows)


def test_curve_known_at_publication_rule_and_observed_at(archive):
    put(archive, feed(entry("2025-01-02", "4.57")), utc(2025, 1, 3, 1))
    put(archive, feed(entry("2025-01-02", "4.57"), entry("2025-01-03", "4.60")), utc(2025, 1, 4, 2))
    new = ten(build(archive))[-1]
    assert new["valid_date"] == date(2025, 1, 3) and new["pit_tier"] == "B"
    # Treasury publishes the same day at 18:00 New York = 23:00 UTC in January
    assert new["known_at"] == utc(2025, 1, 3, 23, 0) and new["known_at_basis"] == "release_rule"
    assert new["observed_at"] == utc(2025, 1, 3, 20, 30)


def test_point_missing_from_a_later_capture_is_dated_at_fetch(archive):
    put(archive, feed(entry("2025-01-02", "4.57")), utc(2025, 1, 3, 1))
    put(archive, feed(entry("2025-01-02", "4.57")), utc(2025, 1, 4, 1))  # 01-03 not there yet
    put(archive, feed(entry("2025-01-02", "4.57"), entry("2025-01-03", "4.60")), utc(2025, 1, 5))
    new = ten(build(archive))[-1]
    assert new["known_at"] == utc(2025, 1, 5) and new["known_at_basis"] == "fetch_time"


def test_new_year_file_does_not_withdraw_last_year(archive):
    put(archive, feed(entry("2025-12-31", "4.50")), utc(2026, 1, 1, 1))
    put(archive, feed(entry("2026-01-02", "4.55")), utc(2026, 1, 3, 1), year="2026")
    rows = ten(build(archive))
    assert all(r["status"] == "ok" for r in rows)
    assert [str(r["valid_date"]) for r in rows] == ["2025-12-31", "2026-01-02"]
    assert rows[1]["pit_tier"] == "B" and rows[1]["known_at"] == utc(2026, 1, 2, 23, 0)


def test_multi_year_backfill_is_tier_c(archive):
    # Two year files fetched seconds apart (a backfill): both are latest-only history
    put(archive, feed(entry("1990-01-02", "7.94")), utc(2026, 12, 20, 10), year="1990")
    put(archive, feed(entry("2025-01-02", "4.57")), utc(2026, 12, 20, 10, 0, 5))
    rows = ten(build(archive))
    assert [(r["pit_tier"], r["known_at_basis"]) for r in rows] == [("C", "backfill_fetch")] * 2


def test_capture_gap_points_are_tier_c(archive):
    put(archive, feed(entry("2025-06-02", "4.40")), utc(2025, 6, 3, 1))
    # next capture 18 months later: points published meanwhile were not observed then
    put(archive, feed(entry("2025-06-02", "4.40"), entry("2025-09-02", "4.20")), utc(2026, 12, 21))
    rows = ten(build(archive))
    late = next(r for r in rows if str(r["valid_date"]) == "2025-09-02")
    assert late["pit_tier"] == "C" and late["known_at"] == utc(2026, 12, 21)
