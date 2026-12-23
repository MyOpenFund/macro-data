import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from macro_data.backup import BackupError, dump_catalog, libpq_params

ROOT = Path(__file__).resolve().parents[1]


def run_entrypoint(cron, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "supercronic").write_text('#!/bin/sh\necho supercronic "$@"\n')
    (fake / "supercronic").chmod(0o755)
    env = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "MACRO_DATA_DAILY_CRON": cron,
        "CRONTAB_FILE": str(tmp_path / "crontab"),
    }
    return subprocess.run(
        ["sh", str(ROOT / "docker" / "entrypoint.sh")], env=env, capture_output=True, text=True
    )


def test_good_cron_writes_crontab(tmp_path):
    p = run_entrypoint("45 6 * * *", tmp_path)
    assert p.returncode == 0, p.stderr
    assert (tmp_path / "crontab").read_text() == "45 6 * * * macro-data daily --write\n"


@pytest.mark.parametrize("cron", ["45 6 * *", "45 6 * * *; rm -rf /", "$(id) * * * *"])
def test_bad_cron_exits_1(cron, tmp_path):
    assert run_entrypoint(cron, tmp_path).returncode == 1


def test_compose_has_no_host_paths():
    text = (ROOT / "deploy" / "nas" / "compose.yaml").read_text()
    volumes = text.split("    volumes:", 1)[1].split("    networks:", 1)[0]
    for line in volumes.splitlines():
        if line.strip().startswith("- "):
            host = line.strip()[2:].split(":", 1)[0]
            assert host.startswith("${"), line  # host side always from .env
    # every password, key or e-mail value comes from .env: "${VAR…}" right after the name
    for m in re.finditer(r"(?i)(password|api_key|email)[\w]*\s*[:=]\s*(\S+)", text):
        assert m.group(2).startswith("${") or m.group(2).startswith("?"), m.group(0)
    env = (ROOT / "deploy" / "nas" / ".env.example").read_text()
    assert "FRED_API_KEY=change-me" in env


def test_libpq_params_and_dump(tmp_path):
    p = libpq_params("postgres:dbname=lake host=catalog user=lake_publisher password=s3cret")
    assert p == {
        "dbname": "lake",
        "host": "catalog",
        "user": "lake_publisher",
        "password": "s3cret",
    }
    with pytest.raises(BackupError):
        libpq_params("/tmp/meta.ducklake")

    class Proc:
        def __init__(self, rc, err=""):
            self.returncode, self.stderr = rc, err

    def ok(args, env, capture_output, text):
        assert env["PGPASSWORD"] == "s3cret" and "s3cret" not in " ".join(args)
        Path(args[-1]).write_bytes(b"dump")
        return Proc(0)

    out = dump_catalog("postgres:dbname=lake host=h user=u password=s3cret", tmp_path, run=ok)
    assert out.exists() and out.suffix == ".dump"
    with pytest.raises(BackupError) as exc:
        dump_catalog(
            "postgres:dbname=lake password=s3cret",
            tmp_path,
            run=lambda *a, **k: Proc(1, "auth failed for s3cret"),
        )
    assert "s3cret" not in str(exc.value)


def test_a_failed_dump_never_shows_the_password_of_libpq(tmp_path, monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "s3cret-of-the-lake")

    def ko(cmd, **kw):
        return SimpleNamespace(returncode=1, stderr="no entry for s3cret-of-the-lake")

    with pytest.raises(BackupError) as exc:
        dump_catalog("postgres:dbname=lake host=h user=u", tmp_path, run=ko)
    assert "s3cret" not in str(exc.value)
