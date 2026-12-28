import csv
import io
import json
import re
import subprocess
import sys
from datetime import UTC, date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import macro_data.adapters.registry as registry
import macro_data.standalone as standalone
from macro_data.cli import UsageError, main, parse_as_of
from macro_data.pipeline import StepResult
from macro_data.standalone import PullResult, init_local

TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def fixed_result(status="ok") -> PullResult:
    entry = standalone.resolve("us_cpi_sa_index", fetch_meta=False)
    table = pa.table(
        {
            "period": ["2008-09", "2008-10"],
            "period_start": [date(2008, 9, 1), date(2008, 10, 1)],
            "value": [217.021, None],
            "known_at": [
                datetime(2009, 2, 20, 13, 30, tzinfo=UTC),
                datetime(2009, 3, 1, tzinfo=UTC),
            ],
        }
    )
    step = StepResult("read", status=status)
    return PullResult(
        table=table, series_id=entry.series_id, entry=entry, steps=[step], status=status
    )


@pytest.fixture
def fake_pull(monkeypatch):
    calls = []

    def fake(code, **kw):
        calls.append((code, kw))
        return fixed_result(kw.pop("_status", "ok"))

    monkeypatch.setattr(standalone, "pull", fake)
    return calls


def test_parse_as_of():
    assert parse_as_of("2020-03-01") == datetime(2020, 3, 1, 23, 59, 59, 999999, tzinfo=UTC)
    assert parse_as_of("2020-03-01T10:00:00+01:00") == datetime(2020, 3, 1, 9, tzinfo=UTC)
    assert parse_as_of("2020-03-01T10:00:00Z") == datetime(2020, 3, 1, 10, tzinfo=UTC)
    with pytest.raises(UsageError):
        parse_as_of("2020-03-01T10:00:00")
    with pytest.raises(UsageError):
        parse_as_of("yesterday")


def test_pull_cli_stdout_is_csv_only(fake_pull, capsys):
    assert main(["pull", "CPIAUCSL", "--as-of", "2009-03-01"]) == 0
    out, err = capsys.readouterr()
    rows = list(csv.DictReader(io.StringIO(out)))
    assert [r["period"] for r in rows] == ["2008-09", "2008-10"]
    assert rows[0]["period_start"] == "2008-09-01" and rows[1]["value"] == ""
    assert all(TS.match(r["known_at"]) for r in rows)
    assert rows[0]["known_at"] == "2009-02-20T13:30:00Z"
    assert json.loads(err)["command"] == "pull"
    code, kw = fake_pull[0]
    assert code == "CPIAUCSL" and kw["as_of"] == parse_as_of("2009-03-01")
    assert kw["view"] == "asof" and kw["write"] is False


def test_pull_cli_views(fake_pull, capsys):
    main(["pull", "X", "--first-release"])
    main(["pull", "X", "--vintages", "2008-10-01", "2013-12-31"])
    assert fake_pull[0][1]["view"] == "first_release"
    assert fake_pull[1][1]["view"] == "vintages"
    assert fake_pull[1][1]["vintages"] == (date(2008, 10, 1), date(2013, 12, 31))
    with pytest.raises(SystemExit) as exc:
        main(["pull", "X", "--first-release", "--vintages", "2008-10-01", "2013-12-31"])
    assert exc.value.code == 2


def test_pull_cli_out_parquet_roundtrip(fake_pull, tmp_path, capsys):
    out = tmp_path / "x.parquet"
    assert main(["pull", "X", "--out", str(out)]) == 0
    assert pq.read_table(out).to_pylist() == fixed_result().table.to_pylist()
    assert capsys.readouterr().out == ""


def test_pull_cli_out_csv(fake_pull, tmp_path):
    out = tmp_path / "x.csv"
    assert main(["pull", "X", "--out", str(out)]) == 0
    assert out.read_text().splitlines()[0] == "period,period_start,value,known_at"


def test_pull_cli_bad_suffix_exit_1(fake_pull, tmp_path, capsys):
    assert main(["pull", "X", "--out", str(tmp_path / "x.xlsx")]) == 1
    assert "parquet" in capsys.readouterr().err


def test_pull_cli_unknown_code_exit_1(monkeypatch, capsys):
    def unknown(code, **kw):
        raise standalone.UnknownSeries("unknown_fred_series: NOPE is not a FRED series")

    monkeypatch.setattr(standalone, "pull", unknown)
    assert main(["pull", "NOPE"]) == 1
    err = capsys.readouterr().err
    assert "unknown_fred_series" in err and "Traceback" not in err


def test_pull_cli_exit_code_follows_status(monkeypatch, capsys):
    monkeypatch.setattr(standalone, "pull", lambda code, **kw: fixed_result("degraded"))
    assert main(["pull", "X"]) == 3
    assert "2008-09" in capsys.readouterr().out


def _with_router(monkeypatch):
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
    from test_standalone_pull import router

    real = registry.make_adapter
    t = router()

    def make(source, catalog, archive=None, *, transport=None):
        return real(source, catalog, archive, transport=t)

    monkeypatch.setattr(registry, "make_adapter", make)
    monkeypatch.setenv("FRED_API_KEY", "dummy")
    monkeypatch.delenv("MACRO_DATA_USER_CATALOG", raising=False)


def _source_env(monkeypatch, profile):
    for line in profile.env_lines():
        name, value = line.removeprefix("export ").split("=", 1)
        monkeypatch.setenv(name, value.strip("'"))


def test_pull_cli_locked_store(monkeypatch, tmp_path, capsys):
    _with_router(monkeypatch)
    p = init_local(tmp_path / "home")
    _source_env(monkeypatch, p)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys, time; c = duckdb.connect(sys.argv[1]); print('ok', flush=True);"
            " time.sleep(60)",
            p.store_config.catalog,
        ],
        stdout=subprocess.PIPE,
    )
    try:
        assert holder.stdout.readline().strip() == b"ok"
        assert main(["pull", "CPILFESL", "--write"]) == 1
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    err = capsys.readouterr().err
    assert p.store_config.catalog in err and "Traceback" not in err


@pytest.mark.slow
def test_pull_cli_future_and_ancient_as_of(monkeypatch, capsys):
    _with_router(monkeypatch)
    assert main(["pull", "CPILFESL"]) == 0
    now_rows = capsys.readouterr().out
    assert main(["pull", "CPILFESL", "--as-of", "2100-01-01"]) == 0
    assert capsys.readouterr().out == now_rows
    assert main(["pull", "CPILFESL", "--as-of", "1899-01-01"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) <= 1  # header only (or nothing)
