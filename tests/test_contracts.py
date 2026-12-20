import json
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pytest
from open_data_store.contracts.registry import discover_contracts
from open_data_store.contracts.rules import BatchInvalid, conform, validate_contract

from macro_data import contracts as mc

GOLDEN = Path(__file__).parent / "fixtures" / "contract_fingerprints.json"
ALL = mc.contracts()


def obs_row(**over):
    row = {
        "valid_date": date(2026, 11, 1),
        "known_at": datetime(2026, 12, 10, 13, 30, tzinfo=UTC),
        "known_at_kind": "published",
        "known_at_basis": "release_rule",
        "rule_version": 1,
        "source_code": "alfred",
        "source_doc_id": None,
        "provider_key": "CPILFESL",
        "series_id": "us_cpi_core_sa_index",
        "period": "2026-11",
        "frequency": "M",
        "value": 330.1,
        "status": "ok",
        "pit_tier": "A",
        "vintage_label": None,
        "curve_id": None,
        "tenor_months": None,
        "fetch_id": "f1",
        "observed_at": None,
        "initial_backfill": False,
    }
    row.update(over)
    return row


def table(rows):
    return pa.Table.from_pylist(rows, schema=mc.MACRO_OBSERVATIONS.schema)


def test_contracts_valid():
    assert len(ALL) == 5
    for c in ALL:
        validate_contract(c)
        assert c.version == "1.0.0" and c.kind == "fact" and c.owner == "macro-data"
        assert c.entity_column_pair is None


def test_discovered_via_entry_point():
    found = discover_contracts()
    for name in (
        "macro_series",
        "macro_observations",
        "macro_releases",
        "macro_surprises",
        "macro_fetch_log",
    ):
        assert (name, 1) in found


def test_null_value_row_conforms():
    out = conform(mc.MACRO_OBSERVATIONS, table([obs_row(value=None, status="withdrawn")]))
    assert out.num_rows == 1


def test_same_key_two_known_at_ok_same_known_at_dup_refused():
    later = datetime(2026, 12, 15, 13, 30, tzinfo=UTC)
    ok = conform(mc.MACRO_OBSERVATIONS, table([obs_row(), obs_row(known_at=later, value=330.4)]))
    assert ok.num_rows == 2
    with pytest.raises(BatchInvalid) as exc:
        conform(mc.MACRO_OBSERVATIONS, table([obs_row(), obs_row(value=330.4)]))
    assert "duplicate_natural_key:1" in exc.value.reasons


def test_unknown_basis_refused():
    with pytest.raises(BatchInvalid) as exc:
        conform(mc.MACRO_OBSERVATIONS, table([obs_row(known_at_basis="guess")]))
    assert "value_not_allowed:known_at_basis:1" in exc.value.reasons


def test_rule_version_in_keys():
    for c in (mc.MACRO_OBSERVATIONS, mc.MACRO_RELEASES, mc.MACRO_SURPRISES):
        assert "rule_version" in c.natural_key


def test_fingerprints_golden():
    golden = json.loads(GOLDEN.read_text())
    assert {c.name: c.fingerprint() for c in ALL} == golden


def test_release_rounds_and_expectation_source_in_keys():
    assert "round" in mc.MACRO_RELEASES.natural_key
    assert "expectation_source" in mc.MACRO_SURPRISES.natural_key


def test_observed_at_nullable_and_backfill_required():
    c = mc.MACRO_OBSERVATIONS
    assert c.column("observed_at").nullable and c.column("initial_backfill").nullable is False
    ts = datetime(2026, 12, 17, 20, 30, tzinfo=UTC)
    out = conform(c, table([obs_row(observed_at=ts, initial_backfill=True)]))
    assert out["observed_at"][0].as_py() == ts
    with pytest.raises(BatchInvalid):
        conform(c, table([obs_row(initial_backfill=None)]))
