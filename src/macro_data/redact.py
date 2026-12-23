"""No credential leaves the process: every text of a report, a notification or a printed error
goes through ``scrub``.

The store's catalogue is known (``OPEN_DATA_STORE_CATALOG``, or the one a caller passes): its
connection string and its password are replaced wherever a text has them, however it writes them.
Patterns then catch the credentials we do not know (``key=value`` forms, URL userinfo, bearer
tokens).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import fields, replace
from functools import lru_cache
from urllib.parse import quote, unquote

from open_data_store.config import ENV_CATALOG

from macro_data.build import Finding

__all__ = ["MAX_DETAIL", "catalog_secrets", "scrub", "scrub_findings"]

MAX_DETAIL = 2000  # characters kept of a text
_SCAN = 10 * MAX_DETAIL  # characters the patterns read (bounds their work)
_MASK = "***"
_MIN_SECRET = 3  # a shorter value is not replaced by itself (it would blank half the text)
_SECRET = re.compile(
    r"""(?isx)
    (?P<k>password|passwd|pwd|api_key|apikey|token|secret)(?P<sep>['"]?\s*[=:]\s*)
    (?:''(?:[^']|'(?!'))*''|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?:\\.|\S)+)
    """
)
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,20}://[^/\s:@]{0,200}):[^\s]*@")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}")

_DATABASE = re.compile(r"(?i)(?:postgres|postgresql|mysql):")
_URL = re.compile(r"(?:\w+:)?//")
_URL_PASSWORD = re.compile(r"(?s)//[^/@:]*:(.*)@")
_URL_PARAM = re.compile(r"(?i)[?&](?:ssl)?password=([^&]*)")
_QUOTED = re.compile(r"(?s)'(?:\\.|[^'\\])*'")
# A password that is not quoted runs to the next libpq keyword, spaces included.
_CONNINFO_PASSWORD = re.compile(
    r"""(?isx)
    password\s*=\s*('(?:\\.|[^'\\])*'|.*?)
    (?=\s+(?:dbname|host|hostaddr|port|user|options|service|application_name|connect_timeout
            |keepalives\w*|ssl\w+)\s*=|\s*$)
    """
)


@lru_cache(maxsize=16)
def catalog_secrets(catalog: str) -> tuple[str, ...]:
    """What a text must not show of a database catalogue: the connection string, and its password
    as written and as read. A password badly quoted (a space, a raw ``@``) cuts the string for
    libpq, whose error then quotes a piece of it: the pieces count too. A file catalogue has no
    secret."""
    if not _DATABASE.match(catalog):
        return ()
    dsn = catalog.split(":", 1)[1]
    out = [catalog, dsn]
    if _URL.match(dsn):
        found = _URL_PARAM.findall(dsn)
        # the last @ ends the password; look past the ? only for a password that has one
        m = _URL_PASSWORD.search(dsn.split("?", 1)[0]) or (not found and _URL_PASSWORD.search(dsn))
        if m:
            found.append(m.group(1))
        for raw in found:
            out += [raw, unquote(raw), *re.split(r"[@/?:\s]+", raw)]
    else:
        for raw in _CONNINFO_PASSWORD.findall(dsn):
            bare = raw.strip("'\"")
            out += [raw, bare, re.sub(r"(?s)\\(.)", r"\1", bare)]
            if not _QUOTED.fullmatch(raw):
                out += re.split(r"[\s'\"]+", raw)
    return tuple(s for s in dict.fromkeys(out) if len(s) >= _MIN_SECRET)


@lru_cache(maxsize=256)
def _forms(secret: str) -> frozenset[str]:
    """The secret as an error text may write it: URL-encoded, with its quotes doubled (SQL) or
    escaped (libpq, ``repr``, JSON), and one of these inside another."""
    forms = {secret}
    for _ in range(2):
        for s in tuple(forms):
            forms |= {
                quote(s, safe=""),
                s.replace("'", "''"),
                s.replace("\\", "\\\\").replace("'", "\\'"),
                repr(s)[1:-1],
                json.dumps(s)[1:-1],
            }
    return frozenset(forms)


def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """The text without credentials, cut at ``MAX_DETAIL`` characters: the given ``secrets`` and
    those of the configured catalogue and ``PGPASSWORD`` first (before any cut, so none is left
    in half), then ``key=value`` forms (libpq, quoted or DuckDB-doubled quotes), URL userinfo and
    bearer tokens."""
    known = {
        *secrets,
        *catalog_secrets(os.environ.get(ENV_CATALOG, "")),
        os.environ.get("PGPASSWORD", ""),  # libpq reads it when the catalogue string has none
    }
    forms = {f for s in known if len(s) >= _MIN_SECRET for f in _forms(s)}
    for form in sorted(forms, key=len, reverse=True):  # the whole string before its parts
        text = text.replace(form, _MASK)
    text = text[:_SCAN]
    text = _SECRET.sub(lambda m: f"{m.group('k')}{m.group('sep')}{_MASK}", text)
    text = _USERINFO.sub(lambda m: f"{m.group(1)}:{_MASK}@", text)
    return _BEARER.sub(lambda m: f"{m.group(1)} {_MASK}", text)[:MAX_DETAIL]


def scrub_findings(findings: Iterable[Finding], secrets: Iterable[str] = ()) -> list[Finding]:
    """The findings with every field scrubbed."""
    secrets = tuple(secrets)
    return [
        replace(f, **{x.name: scrub(str(getattr(f, x.name)), secrets) for x in fields(f)})
        for f in findings
    ]
