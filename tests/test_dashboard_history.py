import json
import os
import stat
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.profiles.execution_context import ProfileSessions
from application.security.consent import Consent
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.session_persistence import SessionPersistence
from presentation.api.app import create_app
from tests.control_client import linked


def snapshot(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).digest() if p.is_file() else None
            for p in root.rglob("*")}


def run(paths, owner):
    store = ProfileSessions(paths, owner, None) if owner else SessionPersistence(storage_root=paths.root)
    context = SimpleNamespace(profile_id=owner, sessions=store, session_id="current",
                              directory=store.base_directory.parent)
    consent = Consent(context, False)
    return linked(create_app(None, control=consent.control, consent=consent, context=context)), store


def seed(store, name, *, alien=False):
    store.base_directory.mkdir(parents=True, exist_ok=True)
    doc = dict(session_id=name, started_at="2025-01-01T00:00:00Z", ended_at="2025-01-02T00:00:00Z",
               metrics=dict(total_events=25, private="secret"), description="secret",
               fatigue=dict(level="low", score=0, components={"duration": 0}))
    if isinstance(store, ProfileSessions):
        doc.update(profile_id=store.key, schema_version=1)
        doc["metrics"].update(dict.fromkeys(store.COUNTERS, 0))
    if alien:
        doc["profile_id"] = str(uuid4())
    path = store.base_directory / (name + ".json")
    path.write_text(json.dumps(doc))
    return path


def page(c, cursor=None, limit=20):
    return c.post("/api/history/page", json=dict(limit=limit, cursor=cursor))


def detail(c, name):
    return c.post("/api/history/detail", json=dict(session_id=name))


@pytest.mark.parametrize("personal", [True, False])
def test_primary_only(tmp_path, personal):
    c, store = run(StoragePaths(tmp_path), uuid4() if personal else None)
    assert page(c).json()["items"] == [] and not list(tmp_path.iterdir())
    seed(store, "ready")
    seed(store, "current")
    seed(store, "other", alien=True)
    corrupt = seed(store, "bad")
    corrupt.rename(corrupt.with_suffix(".json.bak"))
    corrupt.write_bytes(b"invalid")
    for name in ["x.lock", "file.corrupt", "file.tmp"]:
        (store.base_directory / name).write_bytes(b"private")
    before = snapshot(tmp_path)
    result = page(c)
    assert [d["session_id"] for d in result.json()["items"]] == ["ready"]
    assert result.json()["excluded_count"] == 3
    d = detail(c, "ready")
    assert "secret" not in d.text and str(tmp_path) not in d.text
    assert d.json()["fatigue"]["coverage"] == "unknown"
    assert all(d.json()[key] is None for key in
               ("duration_seconds", "active_seconds", "suspended_seconds", "idle_seconds"))
    for name in ("bad", "current", "other"):
        assert detail(c, name).status_code == 404
    assert detail(c, "../sessions").status_code == 422
    assert snapshot(tmp_path) == before


def test_isolation_and_cursors(tmp_path):
    paths = StoragePaths(tmp_path)
    a, b = uuid4(), uuid4()
    for key, name in [(a, "a"), (b, "b"), (None, "old")]:
        c, store = run(paths, key)
        seed(store, name)
        seed(store, name + "2")
    before = snapshot(tmp_path)
    for key, expected in [(a, "a"), (b, "b"), (a, "a"), (None, "old")]:
        c, store = run(paths, key)
        first = page(c, limit=1).json()
        assert first["items"][0]["session_id"] == expected
        assert page(c, first["next_cursor"], 1).json()["items"][0]["session_id"] == expected+"2"
        for other in {"a", "b", "old"} - {expected}:
            assert detail(c, other).status_code == 404
        assert c.post("/api/revoke").is_success
        assert page(linked(c.app), first["next_cursor"], 1).status_code == 409
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("mode,attrs", [(stat.S_IFLNK, 0), (stat.S_IFREG, 0x400)])
def test_reject_link_before_read(tmp_path, monkeypatch, mode, attrs):
    c, store = run(StoragePaths(tmp_path), None)
    path = seed(store, "unsafe")
    original = Path.lstat

    def lstat(p):
        if p == path:
            return SimpleNamespace(st_mode=mode, st_file_attributes=attrs, st_nlink=1)
        return original(p)
    monkeypatch.setattr(Path, "lstat", lstat)
    assert detail(c, "unsafe").status_code == 404
    assert page(c).json()["items"] == []


def test_unreadable_history_is_not_empty(tmp_path, monkeypatch):
    from infrastructure.persistence.json_repository import StorageIOError

    c, store = run(StoragePaths(tmp_path), None)

    def unavailable():
        raise StorageIOError("Private diagnostic")

    monkeypatch.setattr(store, "list_session_ids", unavailable)
    response = page(c)
    assert response.status_code == 503
    assert "Private" not in response.text


def test_directory_enumeration_denied_is_not_empty(tmp_path, monkeypatch):
    import os
    c, store = run(StoragePaths(tmp_path), None)
    seed(store, "ready")
    original = os.scandir

    def denied(path):
        if Path(path) == store.base_directory:
            raise PermissionError("Private diagnostic")
        return original(path)

    monkeypatch.setattr(os, "scandir", denied)
    response = page(c)
    assert response.status_code == 503
    assert "Private" not in response.text


def test_non_regular_entries_are_not_enumerated_or_opened(tmp_path, monkeypatch):
    c, store = run(StoragePaths(tmp_path), None)
    seed(store, "ready")
    special = store.base_directory / "special.json"
    original_scandir = os.scandir
    original_lstat = Path.lstat
    original_read_bytes = Path.read_bytes
    opened = []

    class SpecialEntry:
        name = "special.json"

        def is_dir(self, *, follow_symlinks=True):
            return False

        def is_file(self, *, follow_symlinks=True):
            return False

    class Entries:
        def __enter__(self):
            self.directory = original_scandir(store.base_directory)
            return self

        def __iter__(self):
            yield from self.directory
            yield SpecialEntry()

        def __exit__(self, *args):
            self.directory.close()

    def scandir(path):
        if Path(path) == store.base_directory:
            return Entries()
        return original_scandir(path)

    def lstat(self):
        if self == special:
            return SimpleNamespace(st_mode=stat.S_IFIFO, st_file_attributes=0, st_nlink=1)
        return original_lstat(self)

    def read_bytes(self):
        if self == special:
            opened.append(self)
            return b"not-json"
        return original_read_bytes(self)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    response = page(c)
    assert response.status_code == 200
    assert [item["session_id"] for item in response.json()["items"]] == ["ready"]
    assert response.json()["excluded_count"] == 0
    assert detail(c, "special").status_code == 404
    assert opened == []
