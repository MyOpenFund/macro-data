import subprocess
from datetime import UTC, datetime

import pytest

from macro_data.archive import ArchiveError, FetchResult, RawArchive


def fr(payload=b"{}", at=datetime(2026, 12, 18, 12, tzinfo=UTC), key="CPILFESL", **request):
    return FetchResult(
        source_code="alfred",
        request_key=key,
        kind="observations",
        payload=payload,
        content_type="application/json",
        fetched_at=at,
        status="ok",
        request=request or {"series_id": key},
    )


@pytest.fixture
def archive(tmp_path):
    return RawArchive(tmp_path / "archive")


def test_put_get_roundtrip(archive):
    r = fr(b'{"a": 1}')
    ref = archive.put(r)
    assert archive.get(ref) == r
    assert archive.put(r) == ref  # same bytes, same ref: idempotent


def test_never_overwrites_different_bytes(archive):
    ref = archive.put(fr(b"one"))
    path = archive.root / ref
    path.write_bytes(b"tampered")
    with pytest.raises(ArchiveError):
        archive.put(fr(b"one"))
    with pytest.raises(ArchiveError):
        archive.get(ref)


def test_a_repeated_answer_keeps_its_record_and_not_its_payload(archive):
    days = [datetime(2026, 12, d, tzinfo=UTC) for d in range(18, 22)]
    refs = [archive.put(fr(p, at=d)) for p, d in zip((b"1", b"1", b"1", b"2"), days, strict=True)]
    assert len(list(archive.root.rglob("*.bin"))) == 2
    assert len(list(archive.root.rglob("*.json"))) == 4
    assert [r.payload for _, r in archive.iter("alfred")] == [b"1", b"1", b"1", b"2"]
    assert [r.fetched_at for _, r in archive.iter("alfred")] == days
    assert [archive.payload_ref(r) for r in refs] == [refs[0], refs[0], refs[0], refs[3]]
    assert archive.put(fr(b"1", at=days[2])) == refs[2]  # idempotent
    # back to an older answer: compared with the newest one only, so stored
    back = archive.put(fr(b"1", at=datetime(2026, 12, 23, tzinfo=UTC)))
    assert archive.payload_ref(back) == back
    # another request never shares a payload
    other = archive.put(fr(b"1", at=days[1], key="PAYEMS"))
    assert archive.payload_ref(other) == other


def test_a_damaged_payload_is_not_repeated(archive):
    first = archive.put(fr(b"one"))
    (archive.root / first).write_bytes(b"tampered")
    again = archive.put(fr(b"one", at=datetime(2026, 12, 19, tzinfo=UTC)))
    assert archive.get(again).payload == b"one"


def test_headers_come_without_payload(archive):
    ref = archive.put(fr(b"1", series_id="CPILFESL", page="0"))
    archive.put(fr(b"2", key="PAYEMS"))
    ((got, header),) = archive.iter_headers("alfred", "observations", "CPILFESL")
    assert got == ref and header.payload == b"" and header.request["page"] == "0"
    assert len(list(archive.iter_headers("alfred"))) == 2


def test_iter_order(archive):
    late = fr(b"2", at=datetime(2026, 12, 19, tzinfo=UTC))
    early = fr(b"1", at=datetime(2026, 12, 18, tzinfo=UTC))
    other = fr(b"3", at=datetime(2026, 12, 17, tzinfo=UTC), key="PAYEMS")
    for r in (late, early, other):
        archive.put(r)
    got = [r.payload for _, r in archive.iter("alfred")]
    assert got == [b"3", b"1", b"2"]
    assert [r.payload for _, r in archive.history("alfred", "CPILFESL", "observations")] == [
        b"1",
        b"2",
    ]
    assert list(archive.iter("alfred", kind="meta")) == []
    assert archive.request_keys("alfred", "observations") == ["CPILFESL", "PAYEMS"]


def test_api_key_redacted(archive):
    r = fr(b"payload", series_id="CPILFESL", api_key="abc")
    assert r.request["api_key"] == "<redacted>"
    archive.put(r)
    for f in archive.root.rglob("*"):
        if f.is_file():
            assert b"abc" not in f.read_bytes(), f
            assert "abc" not in f.name


def test_naive_fetched_at_refused():
    with pytest.raises(ValueError):
        fr(at=datetime(2026, 12, 18, 12))


def test_request_key_cannot_escape(archive):
    ref = archive.put(fr(key="../../etc"))
    assert (archive.root / ref).resolve().is_relative_to(archive.root.resolve())


def test_root_in_git_refused(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(ArchiveError):
        RawArchive(tmp_path / "archive")


def test_env_root(monkeypatch, tmp_path):
    monkeypatch.setenv("MACRO_DATA_ARCHIVE", str(tmp_path / "a"))
    assert RawArchive().root == (tmp_path / "a").absolute()
    monkeypatch.delenv("MACRO_DATA_ARCHIVE")
    with pytest.raises(ArchiveError, match="MACRO_DATA_ARCHIVE"):
        RawArchive()
