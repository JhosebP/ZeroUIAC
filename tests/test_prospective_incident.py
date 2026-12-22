"""Only synthetic roots, no process or device inspection."""
import pytest

from application.profiles.profile_lifecycle import ProfileLifecycle
from infrastructure.persistence.json_repository import StorageError


def test_expired_writer_cannot_clear_pending(tmp_path):
    life = ProfileLifecycle(tmp_path)
    with life.exclusive_context(), life.motor() as mark:
        mark(release_pending=True)
    before = life._marker.path.read_bytes()
    with pytest.raises(StorageError):
        mark(release_pending=False)
    assert life._marker.path.read_bytes() == before


def test_corruption_during_release_never_restores_clean_backup(tmp_path):
    life = ProfileLifecycle(tmp_path)
    with life.exclusive_context(), life.motor() as mark:
        mark(release_pending=False)
        mark(release_pending=True)
        life._marker.path.write_bytes(b'broken')
        with pytest.raises(StorageError):
            mark(release_pending=False)
        assert life._marker.path.read_bytes() == b'broken'
    with pytest.raises(StorageError), life.stopped():
        pytest.fail("damaged marker bypassed")


def arm(root):
    life = ProfileLifecycle(root)
    with life.exclusive_context(), life.motor() as mark:
        mark(release_pending=True)
    return life


def revision(life):
    import hashlib
    return hashlib.sha256(life._marker.path.read_bytes()).hexdigest()


def test_explicit_preparation_once(tmp_path, capsys):
    from inspect_recovery import main as inspect
    from prepare_incident import main as prepare
    life = arm(tmp_path)
    previous = life._marker.read_source()
    token = revision(life)
    assert inspect(["--root", str(tmp_path)]) == 2
    assert token in capsys.readouterr().out
    args = ["--root", str(tmp_path), "--record-blocked-revision", token]
    assert prepare(args) == 0
    state = life._marker.read_source()
    assert state["incident"] == previous["incident"]
    assert state["audit"]["revision"] == token
    assert state["release_pending"] is True
    assert prepare(args) == 2
    assert prepare(args[:-1] + [revision(life)]) == 2
    assert inspect(["--root", str(tmp_path)]) == 2
    for enter in (life.motor, life.stopped):
        with pytest.raises(StorageError), enter():
            pytest.fail("preparation granted a lease")


@pytest.mark.parametrize("lease", ["_context_lease", "_lease", "_marker"])
def test_preparation_requires_all_locks(tmp_path, lease):
    life = arm(tmp_path)
    token = revision(life)
    with getattr(life, lease).exclusive(), pytest.raises(StorageError):
        life.prepare_incident(token)
    assert revision(life) == token


@pytest.mark.parametrize("pending", [True, False])
def test_historical_marker_untouched(tmp_path, pending):
    import json
    life = arm(tmp_path)
    life._marker.path.write_text(json.dumps({"schema_version": 1, "release_pending": pending}))
    token = revision(life)
    with pytest.raises(StorageError):
        life.prepare_incident(token)
    assert revision(life) == token
    if pending:
        with pytest.raises(StorageError), life.motor():
            pytest.fail("historical barrier bypassed")
    else:
        with life.stopped():
            pass


@pytest.mark.parametrize("published", [False, True])
def test_interrupted_preparation_never_grants_access(tmp_path, monkeypatch, published):
    life = arm(tmp_path)
    replace = life._marker._replace

    def interrupt(path, raw):
        if published:
            replace(path, raw)
        raise KeyboardInterrupt

    monkeypatch.setattr(life._marker, "_replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        life.prepare_incident(revision(life))
    state = life._marker.read_source()
    assert state["release_pending"] is True
    assert (state["audit"] is not None) == published
    with pytest.raises(StorageError), ProfileLifecycle(tmp_path).stopped():
        pytest.fail("interrupted procedure opened storage")


def test_copy_or_changed_revision_rejected(tmp_path):
    a = arm(tmp_path / "a")
    b = arm(tmp_path / "b")
    token = revision(a)
    assert a._marker.read_source()["incident"] != b._marker.read_source()["incident"]
    with pytest.raises(StorageError):
        b.prepare_incident(token)
    b._marker.path.write_bytes(a._marker.path.read_bytes())
    with pytest.raises(StorageError):
        b.prepare_incident(token)
    assert revision(b) == token


def test_unavailable_or_reset_clocks_are_not_proof(tmp_path, monkeypatch):
    from application.profiles import runtime_marker
    monkeypatch.setattr(runtime_marker, "uptime_sample", lambda: None)
    life = arm(tmp_path)
    monkeypatch.setattr(runtime_marker, "uptime_sample", lambda: {"uptime_ms": 2, "awake_ms": 1})
    life.prepare_incident(revision(life))
    with pytest.raises(StorageError), life.motor():
        pytest.fail("timing authorized recovery")


def test_editing_only_flag_or_audit_never_unblocks(tmp_path):
    from infrastructure.persistence.json_repository import encode
    life = arm(tmp_path)
    life.prepare_incident(revision(life))
    state = life._marker.read_source()
    for altered in (dict(state, release_pending=False), dict(state, incident="0"*32)):
        life._marker.path.write_bytes(encode(altered))
        with pytest.raises(StorageError), life.stopped():
            pytest.fail("tampered state admitted")


@pytest.mark.parametrize("sample,expected", [
    (None, "Sin muestras"),
    ({"uptime_ms": 2, "awake_ms": 1}, "Discontinuidad"),
    ({"uptime_ms": 800, "awake_ms": 6}, "Sin discontinuidad"),
])
def test_clock_observation_is_never_a_grant(tmp_path, monkeypatch, capsys, sample, expected):
    from application.profiles import runtime_marker
    from inspect_recovery import main
    monkeypatch.setattr(runtime_marker, "uptime_sample", lambda: {"uptime_ms": 100, "awake_ms": 5})
    life = arm(tmp_path)
    token = revision(life)
    monkeypatch.setattr(runtime_marker, "uptime_sample", lambda: sample)
    assert main(["--root", str(tmp_path)]) == 2
    assert expected in capsys.readouterr().out
    assert revision(life) == token


def test_foreign_thread_cannot_mark_release(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    life = ProfileLifecycle(tmp_path)
    with life.exclusive_context(), life.motor() as mark:
        mark(release_pending=True)
        token = revision(life)
        with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(StorageError):
            pool.submit(mark, release_pending=False).result()
        assert revision(life) == token
        mark(release_pending=False)
    assert life._marker.read_source() == {"schema_version": 1, "release_pending": False}


def test_preparation_without_existing_leases_does_not_create_storage(tmp_path):
    root = tmp_path / "absent"
    with pytest.raises(StorageError):
        ProfileLifecycle(root).prepare_incident("0" * 64)
    assert not root.exists()


def test_revision_changed_immediately_before_publication(tmp_path, monkeypatch):
    life = arm(tmp_path)
    token = revision(life)
    original = life._marker._read
    calls = []

    def changed(path):
        calls.append(path)
        return original(path) + (b" " if len(calls) > 1 else b"")

    monkeypatch.setattr(life._marker, "_read", changed)
    with pytest.raises(StorageError):
        life.prepare_incident(token)
    assert revision(life) == token
