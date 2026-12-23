"""The store's connection string and password never leave the process: findings, both JSON
reports, ntfy, stdout and stderr of every command that opens the store."""

import json
from urllib.parse import quote

import duckdb
import pytest
from open_data_store.config import StoreConfig
from open_data_store.publisher import PublishReport
from open_data_store.reader import Store

from macro_data.build import Finding
from macro_data.cli import main
from macro_data.redact import MAX_DETAIL, catalog_secrets, scrub, scrub_findings

HARD = "p@ss w:rd/'q\"x\\y%&#=z"
SERVER = "dbname=lake host=127.0.0.1 port=1 user=lake_publisher"
ESCAPED = HARD.replace("\\", "\\\\").replace("'", "\\'")
ENCODED = quote(HARD, safe="")
# name -> (catalogue string, password)
CATALOGS = {
    "bare": (f"postgres:{SERVER} password=S3CRETpw connect_timeout=2", "S3CRETpw"),
    "bare, special characters": (f"postgres:{SERVER} password=S3%cr@t:/&pw#1", "S3%cr@t:/&pw#1"),
    "quoted": (f"postgres:{SERVER} password='{ESCAPED}' connect_timeout=2", HARD),
    "url": (f"postgres:postgresql://lake_publisher:{ENCODED}@127.0.0.1:1/lake", HARD),
    "url parameter": (
        f"postgres:postgresql://127.0.0.1:1/lake?user=lake_publisher&password={ENCODED}&sslmode=no",
        HARD,
    ),
    "unquoted space": (f"postgres:{SERVER} password=my S3CRETpw", "my S3CRETpw"),
    "raw @ in a url": (
        "postgres:postgresql://lake_publisher:pa@S3CRETpw@127.0.0.1:1/lake",
        "S3CRETpw",
    ),
}
every_catalog = pytest.mark.parametrize("catalog,password", CATALOGS.values(), ids=CATALOGS)


def duckdb_error(catalog: str) -> str:
    """What DuckDB answers when the store is down (recorded on a closed port, 2026-12-22)."""
    dsn = catalog.removeprefix("postgres:")
    why = 'connection to server at "127.0.0.1", port 1 failed: Connection refused\n\tIs the server'
    if "my S3CRETpw" in catalog:
        why = 'missing "=" after "S3CRETpw" in connection info string\n'
    if "pa@S3CRETpw" in catalog:
        why = 'could not translate host name "S3CRETpw@127.0.0.1" to address: Name or service'
    return (
        'IO Error: Failed to attach DuckLake MetaData "__ducklake_metadata_lake" at path + '
        f'"{catalog}"Unable to connect to Postgres at "{dsn}": {why}'
    )


def assert_clean(text: str, password: str) -> None:
    for secret in (password, quote(password, safe=""), json.dumps(password)[1:-1]):
        for i in range(len(secret) - 4):  # no piece of five characters either
            assert secret[i : i + 5] not in text, text
    assert "lake_publisher" not in text  # nor the rest of the connection string


# --- scrub ------------------------------------------------------------------------------------


@every_catalog
@pytest.mark.parametrize(
    "write",
    [
        str,
        repr,  # an exception quoted inside another
        lambda t: repr(RuntimeError(f"publish: {ValueError(t)!r}")),
        json.dumps,
        lambda t: "ATTACH 'ducklake:" + t.replace("'", "''") + "'",
    ],
    ids=["str", "repr", "nested repr", "json", "sql"],
)
def test_scrub_a_store_error(catalog, password, write):
    out = scrub(write(duckdb_error(catalog)), catalog_secrets(catalog))
    assert_clean(out, password)
    assert "***" in out


@every_catalog
def test_scrub_never_cuts_a_secret_in_half(catalog, password):
    text = duckdb_error(catalog)
    for before in range(MAX_DETAIL - len(text), MAX_DETAIL, 3):
        out = scrub("x" * before + text, catalog_secrets(catalog))
        assert len(out) <= MAX_DETAIL
        assert_clean(out, password)


@every_catalog
def test_scrub_the_password_alone(catalog, password):
    secrets = catalog_secrets(catalog)
    for text in (password, quote(password, safe=""), repr(password), {"password": password}):
        assert_clean(scrub(f"refused: {text}", secrets), password)


@every_catalog
def test_scrub_knows_the_configured_catalogue(monkeypatch, catalog, password):
    monkeypatch.setenv("OPEN_DATA_STORE_CATALOG", catalog)
    assert_clean(scrub(duckdb_error(catalog)), password)


def test_scrub_an_unknown_password():
    # no catalogue configured: the patterns alone
    for text in (
        "host=h password=S3CRETpw",
        "host=h password = 'S3CRET\\' pw' port=1",
        r"host=h password=S3CRET\ pw port=1",
        "PGPASSWORD=S3CRETpw pg_dump",
        "{'host': 'h', 'password': 'S3CRET pw'}",
        '{"password": "S3CRET pw"}',
        "postgresql://u:S3CRET@pw@h/db",
        "postgresql://h/db?user=u&sslpassword=S3CRETpw",
    ):
        out = scrub(text)
        assert "S3CRET" not in out and "pw" not in out.replace("pg_dump", ""), out


def test_catalog_secrets_reads_the_password():
    assert "my pass" in catalog_secrets("postgres:dbname=l host=c password='my pass'")
    assert HARD in catalog_secrets(CATALOGS["quoted"][0])
    assert HARD in catalog_secrets(CATALOGS["url"][0])
    assert HARD in catalog_secrets(CATALOGS["url parameter"][0])


def test_a_file_catalogue_is_no_secret(monkeypatch):
    monkeypatch.setenv("OPEN_DATA_STORE_CATALOG", "/home/u/store/catalog.ducklake")
    assert catalog_secrets("/home/u/store/catalog.ducklake") == ()
    text = "Could not set lock on file /home/u/store/catalog.ducklake: held by PID 12"
    assert scrub(text) == text


def test_scrub_findings_covers_every_field():
    dirty = "x password=S3CRETpw"
    (f,) = scrub_findings([Finding(dirty, dirty, dirty)])
    assert f == Finding(*["x password=***"] * 3)


# --- commands ---------------------------------------------------------------------------------


@pytest.fixture
def store_down(monkeypatch, tmp_path):
    """Every way to the store fails with the error DuckDB raises when Postgres is down."""

    def setup(catalog: str, reports=tmp_path / "reports"):
        def fail(*a, **k):
            raise duckdb.IOException(duckdb_error(catalog))

        def publish_pending(cfg, *, run_id, tables):
            rep = PublishReport(run_id=run_id, started_at="2026-12-21T20:55:28+00:00")
            rep.fatal = f"IOException: {duckdb_error(catalog)}"
            rep.quarantined = [
                {"batch_id": "0" * 32, "contract": "sources", "reasons": [duckdb_error(catalog)]}
            ]
            return rep

        monkeypatch.setenv("OPEN_DATA_STORE_CATALOG", catalog)
        monkeypatch.setenv("OPEN_DATA_STORE_DATA_ROOT", str(tmp_path / "store"))
        monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "archive"))
        monkeypatch.setenv("MACRO_DATA_REPORTS", str(reports))
        for name in ("MACRO_DATA_BACKUP_DIR", "MACRO_DATA_LANDING", "NTFY_URL"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("MACRO_DATA_ADAPTERS", "bls_calendar,ecb")
        monkeypatch.delenv("MACRO_DATA_CONTACT_EMAIL", raising=False)
        monkeypatch.setattr(Store, "open", fail)
        monkeypatch.setattr("open_data_store.lake.connect", fail)
        monkeypatch.setattr("macro_data.pipeline.publish_pending", publish_pending)
        return reports

    return setup


# Commands that open the store, and the error text each must still show.
COMMANDS = {
    "catalog sync": ["catalog", "sync", "--write"],
    "catalog sync, dry run": ["catalog", "sync"],
    "build": ["build", "--source", "ecb", "--write"],
    "verify": ["verify", "--source", "ecb"],
    "publish": ["publish", "--write"],
    "surprises": ["surprises", "--write"],
    "acceptance": ["acceptance"],
    "daily": ["daily", "--write"],
    "pull": ["pull", "us_cpi_sa_index", "--write"],
}


@pytest.mark.parametrize("argv", COMMANDS.values(), ids=COMMANDS)
@every_catalog
def test_no_command_shows_the_password(store_down, monkeypatch, capsys, catalog, password, argv):
    reports = store_down(catalog)
    monkeypatch.setattr("macro_data.cli.cmd_fetch", lambda a, r: [])  # daily: no network
    assert main(argv) == 1
    out, err = capsys.readouterr()
    written = [p.read_text() for p in reports.glob("*.json")]
    for text in (out, err, *written):
        assert_clean(text, password)
    assert "***" in out + err  # the reason is still there
    if argv[0] in ("publish", "daily"):  # these end with a report, the others with the error
        assert len(written) == (2 if argv[0] == "daily" else 1)
        assert json.loads(out)["status"] == "error"
        assert all("***" in text for text in written)


@every_catalog
def test_daily_check_report_is_scrubbed(
    store_down, monkeypatch, tmp_path, capsys, catalog, password
):
    # the connection string pasted in a numeric variable: open-data-store quotes it in its error,
    # and only the scrub of `_report` stands between that finding and the outputs
    reports = store_down(catalog)
    monkeypatch.setenv("OPEN_DATA_STORE_DATA_INLINING_ROW_LIMIT", catalog)
    monkeypatch.setenv("MACRO_DATA_LANDING", str(tmp_path / "landing"))
    monkeypatch.setenv("FRED_API_KEY", "x")
    assert main(["daily", "--check"]) == 1
    (written,) = [p.read_text() for p in reports.glob("*.json")]
    out = capsys.readouterr().out
    for text in (out, written):
        assert_clean(text, password)
        assert "must be an integer, got" in text and "***" in text


@every_catalog
def test_acceptance_report_of_an_unreadable_store(
    store_down, monkeypatch, capsys, catalog, password
):
    class Unreadable:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def __getattr__(self, name):
            raise duckdb.IOException(duckdb_error(catalog))

    reports = store_down(catalog)
    monkeypatch.setattr(Store, "open", lambda cfg: Unreadable())
    assert main(["acceptance"]) == 1
    (written,) = [p.read_text() for p in reports.glob("*.json")]
    out = capsys.readouterr().out
    assert_clean(out + written, password)
    assert "data unavailable: IOException" in written


@every_catalog
def test_a_busy_store_is_named_without_its_string(store_down, monkeypatch, catalog, password):
    from macro_data.standalone import _check_writable, _open_store

    store_down(catalog)

    def busy(*a, **k):
        raise duckdb.IOException(f"Could not set lock: {catalog}")

    monkeypatch.setattr(Store, "open", busy)
    monkeypatch.setattr("open_data_store.lake.connect", busy)
    monkeypatch.delenv("OPEN_DATA_STORE_CATALOG")  # a caller's own profile
    cfg = StoreConfig.__new__(StoreConfig)
    object.__setattr__(cfg, "catalog", catalog)
    for call in (_check_writable, lambda c: _open_store(c).__enter__()):
        with pytest.raises(ValueError, match="in use by another process") as exc:
            call(cfg)
        assert_clean(str(exc.value), password)


@every_catalog
def test_publish_store_of_a_callers_own_profile(
    store_down, monkeypatch, tmp_path, catalog, password
):
    from macro_data.pipeline import publish_store

    store_down(catalog)
    monkeypatch.delenv("OPEN_DATA_STORE_CATALOG")
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=catalog)
    res = publish_store(cfg, "r", backup_dir=None)
    assert [(f.code, f.provider_key) for f in res.findings] == [
        ("publish_failed", "catalogue"),
        ("batch_refused", "sources"),
    ]
    assert_clean(json.dumps(res.to_dict()), password)


def test_an_unexpected_error_keeps_its_place_and_exit_code(monkeypatch, tmp_path, capsys):
    # was a traceback, exit 1: still says where, without the raw text of the exception chain
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))

    def boom(*a, **k):
        try:
            raise ValueError("inner password=S3CRETpw")
        except ValueError as exc:
            raise RuntimeError(f"outer: {exc!r}") from exc

    monkeypatch.setattr("macro_data.cli.full_catalog", boom)
    assert main(["report", "--source", "ecb"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "S3CRET" not in err
    assert "in boom" in err and "macro-data: error: RuntimeError: outer: " in err


def test_the_password_of_libpq_is_scrubbed(monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "s3cret-of-the-lake")
    assert "s3cret" not in scrub("FATAL: could not log in with s3cret-of-the-lake")
    monkeypatch.setenv("PGPASSWORD", "")
    assert scrub("a plain message") == "a plain message"
