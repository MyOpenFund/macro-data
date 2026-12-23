"""``pg_dump`` of a Postgres DuckLake catalogue before publishing (the store's convention)."""

from __future__ import annotations

import os
import shlex
import subprocess
from datetime import UTC, datetime
from pathlib import Path

__all__ = ["BackupError", "dump_catalog", "libpq_params"]


class BackupError(RuntimeError):
    """The catalogue could not be dumped; the message never carries the password."""


def libpq_params(catalog: str) -> dict[str, str]:
    """``postgres:dbname=x host=y user=z password=w`` → libpq keyword dict (no file catalogue)."""
    if not catalog.startswith("postgres:"):
        raise BackupError("the catalogue is not Postgres: nothing to dump")
    try:
        parts = shlex.split(catalog[len("postgres:") :])
    except ValueError as exc:
        raise BackupError("unreadable catalogue string") from exc
    out = {}
    for p in parts:
        if "=" not in p:
            raise BackupError("unreadable catalogue string")
        k, v = p.split("=", 1)
        out[k] = v
    if "dbname" not in out:
        raise BackupError("catalogue string without dbname")
    return out


def dump_catalog(catalog: str, directory: Path, *, run=subprocess.run) -> Path:
    """Dump to ``<directory>/<dbname>-<UTC stamp>.dump`` (written as ``.part`` then renamed)."""
    params = libpq_params(catalog)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    final = directory / f"{params['dbname']}-{stamp}.dump"
    part = final.with_suffix(".dump.part")
    env = dict(os.environ)
    mapping = {
        "host": "PGHOST",
        "port": "PGPORT",
        "user": "PGUSER",
        "password": "PGPASSWORD",
        "dbname": "PGDATABASE",
    }
    for k, var in mapping.items():
        if k in params:
            env[var] = params[k]
    proc = run(["pg_dump", "-Fc", "-f", str(part)], env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        part.unlink(missing_ok=True)
        msg = proc.stderr or ""
        for secret in {params.get("password"), env.get("PGPASSWORD")} - {None, ""}:
            msg = msg.replace(secret, "***")
        msg = msg[:300]
        raise BackupError(f"pg_dump failed: {msg}")
    part.rename(final)
    return final
