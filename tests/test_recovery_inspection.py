"""Offline safety marker snapshots, exclusively in pytest storage."""
import pytest

from application.profiles.profile_lifecycle import ProfileLifecycle, ProfileRuntimeBlocked
from infrastructure.persistence.json_repository import JsonRepository
from inspect_recovery import main


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "ZeroUIAC"
    lifecycle = ProfileLifecycle(root)
    with lifecycle.exclusive_context(), lifecycle.motor() as mark:
        mark(release_pending=True)
    for name in ("profile.json", "sessions/test.json", "adaptation/q_learning.json"):
        path = root / "profiles/synthetic" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{"synthetic":true}')
    return lifecycle


def snapshot(root):
    return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def run(root):
    before = snapshot(root)
    try:
        return main(["--root", str(root)])
    finally:
        assert snapshot(root) == before


def test_no_storage_created(tmp_path):
    root = tmp_path / "missing"
    assert run(root) == 2 and not root.exists()


@pytest.mark.parametrize("raw", [
    b'{}', b'not JSON', b'{"schema_version":1,"release_pending":1}',
    b'{"schema_version":1,"release_pending":true,"release_pending":false}',
    b'{"schema_version":1,"release_pending":false,"unknown":0}',
    b'{"schema_version":2,"release_pending":false}',
])
def test_corrupt_never_restores_backup(store, raw):
    marker = store._marker
    marker.backup.write_bytes(b'{"schema_version":1,"release_pending":false}')
    marker.path.write_bytes(raw)
    assert run(marker.root) == 2


def test_missing_primary_with_backup(tmp_path, capsys):
    marker = ProfileLifecycle(tmp_path)._marker
    marker.backup.parent.mkdir()
    marker.backup.write_bytes(b'{"schema_version":1,"release_pending":false}')
    assert run(tmp_path) == 2
    assert "existe respaldo" in capsys.readouterr().out


def test_clean_without_locks_does_not_authorize(tmp_path):
    marker = ProfileLifecycle(tmp_path)._marker
    marker.path.parent.mkdir()
    marker.path.write_bytes(b'{"schema_version":1,"release_pending":false}')
    assert run(tmp_path) == 2


def test_concurrent_inspection_is_rejected(store, monkeypatch, capsys):
    original = JsonRepository._read
    nested = []

    def read(self, path):
        if not nested:
            nested.append(None)
            nested.append(main(["--root", str(store._marker.root)]))
        return original(self, path)

    monkeypatch.setattr(JsonRepository, "_read", read)
    assert run(store._marker.root) == 2
    assert nested == [None, 2] and "ocupada" in capsys.readouterr().out


def test_active_never_recovers(store, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected write or backup recovery")

    for method in ("_replace", "save", "load", "import_document"):
        monkeypatch.setattr(JsonRepository, method, forbidden)
    for enter in (store.stopped, store.motor):
        assert run(store._marker.root) == 2
        assert "sin acreditar" in capsys.readouterr().out
        with pytest.raises(ProfileRuntimeBlocked), enter():
            pytest.fail("ordinary gate bypassed")


def test_clean_is_only_an_inspection(tmp_path):
    lifecycle = ProfileLifecycle(tmp_path)
    with lifecycle.exclusive_context(), lifecycle.motor() as mark:
        mark(release_pending=False)
    assert run(tmp_path) == 0
    with lifecycle.stopped():
        pass


@pytest.mark.parametrize("name", ["_context_lease", "_lease"])
def test_busy_exclusion(store, name, capsys):
    root = store._marker.root
    before = snapshot(root)
    with getattr(store, name).exclusive(wait=False):
        assert main(["--root", str(root)]) == 2
        assert "ocupada" in capsys.readouterr().out
    assert snapshot(root) == before


@pytest.mark.parametrize("change", [True, False])
def test_revision_or_interruption(store, change, monkeypatch, capsys):
    original = JsonRepository._read
    calls = []

    def read(self, path):
        raw = original(self, path)
        calls.append(path)
        if len(calls) == 2:
            if change:
                return raw + b" "
            raise KeyboardInterrupt
        return raw

    monkeypatch.setattr(JsonRepository, "_read", read)
    assert run(store._marker.root) == 2
    assert ("revisión" if change else "interrumpida") in capsys.readouterr().out
    with store.exclusive_context(), store._lease.exclusive(wait=False):
        pass


@pytest.mark.parametrize("option", ["--recover", "--force", "--skip-checks", "--confirm"])
def test_no_mutating_option(store, option):
    with pytest.raises(SystemExit) as error:
        main(["--root", str(store._marker.root), option])
    assert error.value.code == 2
