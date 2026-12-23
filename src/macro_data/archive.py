"""Immutable raw archive (spec §5, plan Task 5): every fetch kept with its bytes untouched.

Layout under the root::

    <source_code>/<request_key segment>/<kind>/<fetched_at %Y%m%dT%H%M%SZ>-<sha256[:12]>.bin
                                                                                    .json (sidecar)

An answer identical to the newest one of the same request is not stored twice: its sidecar alone is
written and names the payload it repeats (``payload_file``). The sidecar matters: a capture source
proves that a value was absent by the capture before it.

Files are written atomically and never overwritten: a name that exists must hold identical
bytes. Request parameters are stored in the sidecar with any key value replaced by
``<redacted>``. The root comes from ``MACRO_DATA_ARCHIVE`` and must not sit inside a git work tree.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from urllib.parse import quote

__all__ = ["ARCHIVE_ENV", "ArchiveError", "FetchResult", "RawArchive", "SECRET_PARAMS"]

ARCHIVE_ENV = "MACRO_DATA_ARCHIVE"
REDACTED = "<redacted>"
# Request parameters whose values are secrets, case-insensitive.
SECRET_PARAMS = frozenset({"api_key", "apikey", "key", "token", "access_token", "registrationkey"})
_TS_FORMAT = "%Y%m%dT%H%M%S%fZ"


class ArchiveError(ValueError):
    """The archive is misconfigured, inconsistent or would be overwritten."""


def _redact(request: Mapping[str, str]) -> Mapping[str, str]:
    clean = {
        str(k): (REDACTED if str(k).lower() in SECRET_PARAMS else str(v))
        for k, v in request.items()
    }
    return MappingProxyType(dict(sorted(clean.items())))


@dataclass(frozen=True)
class FetchResult:
    """One answer from a provider. ``request_key`` identifies the provider series or file."""

    source_code: str
    request_key: str
    kind: str
    payload: bytes
    content_type: str
    fetched_at: datetime
    status: str
    request: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.fetched_at.tzinfo is None or self.fetched_at.utcoffset() is None:
            raise ValueError("fetched_at must be timezone-aware")
        object.__setattr__(self, "fetched_at", self.fetched_at.astimezone(UTC))
        object.__setattr__(self, "request", _redact(self.request))
        for name in ("source_code", "request_key", "kind"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FetchResult):
            return NotImplemented
        return (
            self.source_code,
            self.request_key,
            self.kind,
            self.payload,
            self.content_type,
            self.fetched_at,
            self.status,
            dict(self.request),
        ) == (
            other.source_code,
            other.request_key,
            other.kind,
            other.payload,
            other.content_type,
            other.fetched_at,
            other.status,
            dict(other.request),
        )

    __hash__ = None  # type: ignore[assignment]


def _segment(value: str) -> str:
    enc = quote(value, safe="")
    return enc.replace(".", "%2E") if set(enc) == {"."} else enc


def _check_not_in_git(root: Path) -> None:
    resolved = root.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise ArchiveError(f"archive root {resolved} is inside a git work tree ({parent})")


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path: Path, data: bytes) -> None:
    """Write atomically and never overwrite; an existing file must be byte-identical."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ArchiveError(f"{path.name} already exists with different content") from None
        else:
            _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


class RawArchive:
    def __init__(self, root: Path | str | None = None) -> None:
        if root is None:
            env = os.environ.get(ARCHIVE_ENV)
            if not env:
                raise ArchiveError(f"no archive root: pass one or set {ARCHIVE_ENV}")
            root = env
        self.root = Path(root).absolute()
        _check_not_in_git(self.root)

    def put(self, r: FetchResult) -> str:
        """Archive one fetch; returns its reference (relative to root; the payload has that path
        unless it repeats the newest one of the same request)."""
        digest = hashlib.sha256(r.payload).hexdigest()
        directory = self.root / _segment(r.source_code) / _segment(r.request_key) / r.kind
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"{r.fetched_at.strftime(_TS_FORMAT)}-{digest[:12]}"
        sidecar = {
            "source_code": r.source_code,
            "request_key": r.request_key,
            "kind": r.kind,
            "content_type": r.content_type,
            "fetched_at": r.fetched_at.isoformat(),
            "status": r.status,
            "request": dict(r.request),
            "payload_sha256": digest,
        }
        repeated = self._repeats(directory, r, digest)
        if repeated is None:
            _publish(directory / f"{stem}.bin", r.payload)  # payload first
        elif repeated != f"{stem}.bin":
            sidecar["payload_file"] = repeated
        _publish(directory / f"{stem}.json", json.dumps(sidecar, sort_keys=True, indent=2).encode())
        return (directory / f"{stem}.bin").relative_to(self.root).as_posix()

    def _repeats(self, directory: Path, r: FetchResult, digest: str) -> str | None:
        """File holding the payload of the newest fetch of this request before ``r``, when it is
        the same payload (names sort by fetch time)."""
        stamp = r.fetched_at.strftime(_TS_FORMAT)
        for sidecar in sorted(directory.glob("*.json"), reverse=True):
            if sidecar.name[: len(stamp)] > stamp:
                continue
            meta = json.loads(sidecar.read_text())
            if meta["request_key"] != r.request_key:
                continue  # case-collision neighbour
            name = meta.get("payload_file", f"{sidecar.stem}.bin")
            if meta["payload_sha256"] != digest:
                return None
            path = directory / name  # a damaged or missing file is never pointed at
            return name if path.exists() and path.read_bytes() == r.payload else None
        return None

    def get(self, ref: str) -> FetchResult:
        """One archived fetch, its payload checked against the recorded hash."""
        meta, path = self._meta(ref)
        try:
            payload = (path.parent / meta.get("payload_file", path.name)).read_bytes()
        except FileNotFoundError:
            raise ArchiveError(f"corrupted archive: payload missing for {ref}") from None
        if hashlib.sha256(payload).hexdigest() != meta["payload_sha256"]:
            raise ArchiveError(f"corrupted archive: payload sha256 mismatch for {ref}")
        return self._result(meta, payload)

    def payload_ref(self, ref: str) -> str:
        """Path (relative to root) of the file that holds the payload of ``ref``."""
        name = self._meta(ref)[0].get("payload_file")
        return ref if name is None else f"{ref.rsplit('/', 1)[0]}/{name}"

    def _meta(self, ref: str) -> tuple[dict, Path]:
        path = (self.root / ref).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ArchiveError(f"reference outside the archive: {ref}")
        return json.loads(path.with_suffix(".json").read_text()), path

    @staticmethod
    def _result(meta: dict, payload: bytes) -> FetchResult:
        return FetchResult(
            source_code=meta["source_code"],
            request_key=meta["request_key"],
            kind=meta["kind"],
            payload=payload,
            content_type=meta["content_type"],
            fetched_at=datetime.fromisoformat(meta["fetched_at"]),
            status=meta["status"],
            request=meta["request"],
        )

    def _entries(self, pattern_root: Path, glob: str) -> list[tuple[datetime, str]]:
        out = []
        if not pattern_root.is_dir():
            return out
        for sidecar in pattern_root.glob(glob):
            meta = json.loads(sidecar.read_text())
            ref = sidecar.with_suffix(".bin").relative_to(self.root).as_posix()
            out.append((datetime.fromisoformat(meta["fetched_at"]), ref))
        out.sort()
        return out

    def iter(self, source_code: str, kind: str | None = None) -> Iterator[tuple[str, FetchResult]]:
        """Every fetch of a source (optionally one kind), ordered by fetched_at then ref."""
        glob = f"*/{_segment(kind)}/*.json" if kind else "*/*/*.json"
        for _, ref in self._entries(self.root / _segment(source_code), glob):
            yield ref, self.get(ref)

    def iter_headers(
        self, source_code: str, kind: str | None = None, request_key: str | None = None
    ) -> Iterator[tuple[str, FetchResult]]:
        """As ``iter`` (of one request with ``request_key``) without reading the payloads, which
        are left empty: ``get(ref)`` returns one in full. A long archive does not fit in memory."""
        key = _segment(request_key) if request_key else "*"
        glob = f"{key}/{_segment(kind) if kind else '*'}/*.json"
        for _, ref in self._entries(self.root / _segment(source_code), glob):
            r = self._result(self._meta(ref)[0], b"")
            if request_key is None or r.request_key == request_key:
                yield ref, r

    def history(
        self, source_code: str, request_key: str, kind: str
    ) -> Iterator[tuple[str, FetchResult]]:
        """Fetches of one provider series and kind, ordered by fetched_at then ref."""
        base = self.root / _segment(source_code) / _segment(request_key) / kind
        for _, ref in self._entries(base, "*.json"):
            r = self.get(ref)
            if r.request_key == request_key:  # case-collision neighbour otherwise
                yield ref, r

    def request_keys(self, source_code: str, kind: str) -> list[str]:
        """Sorted distinct request keys archived for a source and kind (read from sidecars)."""
        base = self.root / _segment(source_code)
        if not base.is_dir():
            return []
        found = set()
        for sidecar in base.glob(f"*/{_segment(kind)}/*.json"):
            found.add(json.loads(sidecar.read_text())["request_key"])
        return sorted(found)
