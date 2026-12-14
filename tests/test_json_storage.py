import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

import pytest

from application.calibration.calibration_service import CalibrationService

from domain.models.calibration_profile import CalibrationProfile
from infrastructure.persistence.configuration_repository import ConfigurationRepository
from infrastructure.persistence.json_repository import (
    InvalidDocument, JsonRepository, StorageConflict, StorageIOError,
    UnsafePath, UnsupportedVersion,
)
from infrastructure.persistence.migrate_json import migrate_legacy_storage
from infrastructure.persistence.schema import object_data
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.q_learning_agent import QLearningAgent
from modules.adaptation.q_learning_persistence import QLearningPersistence
from modules.adaptation.session_persistence import SessionPersistence


STATE = ["low", "medium", "low", "none", "short"]


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def summary():
    return {
        "session_id": "synthetic-1",
        "started_at": "2000-01-01T00:00:00+00:00",
        "ended_at": "2000-01-01T00:01:00+00:00",
        "metrics": {"source_counts": {"voice": 0}, "total_events": 0},
        "fatigue": {"level": "unavailable", "score": None, "components": {}},
    }


def test_default_root_is_stable_and_profile_paths_use_uuid(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    first = StoragePaths()
    unrelated = tmp_path / "elsewhere"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    assert ConfigurationRepository().file_path == first.calibration
    assert QLearningPersistence().file_path == first.learning
    assert SessionPersistence().base_directory == first.sessions
    profile = UUID(int=1)
    assert first.profile_root(profile) == tmp_path / "ZeroUIAC" / "profiles" / str(profile)
    with pytest.raises(ValueError):
        first.profile_root("../someone")
    assert not first.root.exists()


def test_missing_calibration_and_version_upgrade(tmp_path):
    path = tmp_path / "calibration.json"
    repo = ConfigurationRepository(path)
    assert repo.load() == CalibrationProfile()
    put(path, {"selected_limb": "izquierda"})
    profile = repo.load()
    assert profile.sensitivity_x == 2.0 and profile.selected_limb == "izquierda"
    repo.save(profile)
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == 1
    assert json.loads(path.with_suffix(".json.bak").read_text(encoding="utf-8")) == {
        "selected_limb": "izquierda"
    }


@pytest.mark.parametrize("data", [
    [], {"neutral_yaw": float("nan")}, {"neutral_pitch": float("inf")},
    {"microphone_sample_rate": True}, {"sensitivity_x": "2"}, {"selected_limb": "other"},
    {"cervical_pitch_min": 1, "cervical_pitch_max": 0}, {"schema_version": 1},
])
def test_rejects_invalid_calibration_and_preserves_source(tmp_path, data):
    path = put(tmp_path / "calibration.json", data)
    original = path.read_bytes()
    with pytest.raises(InvalidDocument):
        ConfigurationRepository(path).load()
    assert path.read_bytes() == original


@pytest.mark.parametrize("version", [2, True, "1"])
def test_unknown_version_is_never_overwritten(tmp_path, version):
    path = put(tmp_path / "calibration.json", {"schema_version": version})
    original = path.read_bytes()
    repo = ConfigurationRepository(path)
    with pytest.raises(UnsupportedVersion):
        repo.load()
    with pytest.raises(UnsupportedVersion):
        repo.save(CalibrationProfile())
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.corrupt"))


@pytest.fixture
def store(tmp_path):
    return JsonRepository(tmp_path / "test.json", tmp_path, object_data)


@pytest.mark.parametrize("operation", ["replace", "fsync"])
def test_failed_atomic_write_leaves_old_data(store, monkeypatch, operation):
    revision = store.save({"value": 1})
    original = store.path.read_bytes()
    real_replace = os.replace

    def fail(*args):
        if operation == "replace" and args[1] != store.path:
            return real_replace(*args)
        raise PermissionError("synthetic failure")

    monkeypatch.setattr(os, operation, fail)
    with pytest.raises(StorageIOError):
        store.save({"value": 2}, expected=revision)
    assert store.path.read_bytes() == original
    assert not list(store.root.glob("*.tmp"))


def test_recovery_is_repeatable_and_archives_corruption_once(store):
    revision = store.save({"value": 1})
    store.save({"value": 2}, expected=revision)
    for _ in range(2):
        store.path.write_bytes(b'{"truncated"')
        assert store.load() == ({"value": 1}, revision)
    archives = list(store.root.glob("*.corrupt"))
    assert len(archives) == 1 and archives[0].read_bytes() == b'{"truncated"'
    store.path.unlink()
    assert store.load() == ({"value": 1}, revision)


@pytest.mark.parametrize("bad_backup", [False, True])
def test_unrecoverable_json_remains_visible(store, bad_backup):
    store.path.write_bytes(b"broken")
    if bad_backup:
        store.backup.write_bytes(b"also broken")
    for _ in range(2):
        with pytest.raises(InvalidDocument):
            store.load()
    assert store.path.read_bytes() == b"broken"
    assert len(list(store.root.glob("*.corrupt"))) == 1 + bad_backup


def test_permission_denial_is_not_treated_as_missing(store, monkeypatch):
    def denied(_):
        raise PermissionError("synthetic failure")

    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(StorageIOError):
        store.load()


def test_unknown_backup_version_is_preserved(tmp_path):
    repo = ConfigurationRepository(tmp_path / "calibration.json")
    profile = repo.load()
    repo.save(profile)
    backup = put(repo.file_path.with_suffix(".json.bak"), {"schema_version": 9})
    original = backup.read_bytes()
    profile.sensitivity_x = 9
    with pytest.raises(UnsupportedVersion):
        repo.save(profile)
    assert backup.read_bytes() == original
    assert repo.load().sensitivity_x == 2.0


def test_stale_calibration_writer_cannot_replace_newer_data(tmp_path):
    first = ConfigurationRepository(tmp_path / "calibration.json")
    second = ConfigurationRepository(first.file_path)
    new, stale = first.load(), second.load()
    new.sensitivity_x, stale.sensitivity_x = 4, 3
    first.save(new)
    with pytest.raises(StorageConflict):
        second.save(stale)
    assert second.load().sensitivity_x == 4


def test_calibration_only_updates_live_profile_after_successful_save(tmp_path):
    service = CalibrationService(ConfigurationRepository(tmp_path / "cal.json"))
    live = service.get_profile()
    with pytest.raises(InvalidDocument):
        service.set_microphone_gain(float("nan"))
    assert live.microphone_gain == 1
    assert service.calibrate_neutral([{"yaw": 2, "pitch": 3, "roll": 4}])
    assert service.get_profile() is live and live.neutral_yaw == 2 and live.is_calibrated


def test_independent_processes_compete_without_losing_updates(tmp_path):
    path = tmp_path / "calibration.json"
    repo = ConfigurationRepository(path)
    parent_profile = repo.load()
    parent_profile.sensitivity_x = 4
    child = """
import sys
from infrastructure.persistence.configuration_repository import ConfigurationRepository
from infrastructure.persistence.json_repository import StorageConflict
repo = ConfigurationRepository(sys.argv[1])
profile = repo.load()
profile.sensitivity_x = 3
print("ready", flush=True)
input()
try:
    repo.save(profile)
    print("saved")
except StorageConflict:
    print("conflict")
"""
    with subprocess.Popen(
        [sys.executable, "-B", "-c", child, str(path)], cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            process.stdin.write("\n")
            process.stdin.flush()
            try:
                repo.save(parent_profile)
                parent_saved = True
            except StorageConflict:
                parent_saved = False
            output, errors = process.communicate(timeout=10)
            assert process.returncode == 0, errors
        finally:
            if process.poll() is None:
                process.kill()
    assert output.strip() == ("conflict" if parent_saved else "saved")
    assert repo.load().sensitivity_x == (4 if parent_saved else 3)


@pytest.mark.parametrize("bad_row", [
    {"state": STATE, "values": {"no_change": 1}},
    {"state": STATE[:4], "values": {}},
    {"state": [*STATE[:4], "invalid"], "values": {}},
    {"state": ["high", *STATE[1:]], "values": {"unknown": 1}},
    {"state": ["high", *STATE[1:]], "values": {"no_change": True}},
])
def test_invalid_q_table_does_not_change_agent(tmp_path, bad_row):
    path = put(tmp_path / "q.json", {"schema_version": 1, "epsilon": 0.8, "q_table": [
        {"state": STATE, "values": {"no_change": 2}}, bad_row,
    ]})
    agent = QLearningAgent()
    agent.set_q_value(tuple(STATE), AdaptiveAction.NO_CHANGE, 7)
    before = agent.get_persistence_snapshot()
    with pytest.raises(InvalidDocument):
        QLearningPersistence(path).load(agent)
    assert agent.get_persistence_snapshot() == before


def test_partial_q_entries_merge_and_preserve_epsilon(tmp_path):
    path = put(tmp_path / "q.json", {"schema_version": 1, "q_table": [
        {"state": STATE, "values": {"no_change": 2}},
    ]})
    agent = QLearningAgent(epsilon=0.3)
    key = tuple(STATE)
    agent.set_q_value(key, AdaptiveAction.INCREASE_HEAD_WEIGHT, 7)
    assert QLearningPersistence(path).load(agent)
    assert agent.get_q_value(key, AdaptiveAction.NO_CHANGE) == 2
    assert agent.get_q_value(key, AdaptiveAction.INCREASE_HEAD_WEIGHT) == 7
    assert agent.epsilon == 0.3


@pytest.mark.parametrize("session_id", ["../out", "CON", "lpt1", "file:stream", "dir/name"])
def test_rejects_hostile_session_ids(tmp_path, session_id):
    repo = SessionPersistence(tmp_path)
    with pytest.raises(InvalidDocument):
        repo.load(session_id)
    with pytest.raises(InvalidDocument):
        repo.save({**summary(), "session_id": session_id})


def test_rejects_hardlinks_and_lexical_escape(tmp_path):
    outside = put(tmp_path / "elsewhere.json", {"x": 1})
    root = tmp_path / "storage"
    root.mkdir()
    link = root / "linked.json"
    os.link(outside, link)
    with pytest.raises(UnsafePath):
        JsonRepository(link, root, object_data).load()
    with pytest.raises(UnsafePath):
        JsonRepository(root / ".." / outside.name, root, object_data)


@pytest.mark.parametrize("field,value", [
    ("started_at", "not a timestamp"), ("ended_at", "1900-01-01T00:00:00+00:00"),
    ("metrics", {"total_events": False}), ("metrics", {"error_rate": 1.1}),
    ("fatigue", {"level": "unavailable", "score": 0.0}),
])
def test_session_validation_applies_on_read_and_write(tmp_path, field, value):
    repo = SessionPersistence(tmp_path)
    document = {**summary(), field: value}
    with pytest.raises(InvalidDocument):
        repo.save(document)
    put(tmp_path / "synthetic-1.json", document)
    with pytest.raises(InvalidDocument):
        repo.load("synthetic-1")


def test_sessions_do_not_overwrite_or_expire(tmp_path):
    repo = SessionPersistence(tmp_path)
    data = summary()
    path = repo.save(data)
    assert repo.save(data) == path
    with pytest.raises(StorageConflict):
        repo.save({**data, "description": "another record"})
    assert repo.retention_days is None
    assert SessionPersistence(tmp_path, retention_days=1).list_session_ids() == ["synthetic-1"]


def test_migration_is_explicit_idempotent_and_reports_conflicts(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    originals = [
        put(legacy / "config" / "user_calibration.json", {"selected_limb": "izquierda"}),
        put(legacy / "data" / "adaptation" / "q_learning.json", {"schema_version": 1}),
        put(legacy / "data" / "sessions" / "synthetic-1.json", summary()),
    ]
    initial = {path: path.read_bytes() for path in originals}
    paths = StoragePaths(target)
    assert paths.legacy_state_requires_import(legacy)
    assert migrate_legacy_storage(legacy, storage_root=target) == {"imported": 3}
    assert not paths.legacy_state_requires_import(legacy)
    assert migrate_legacy_storage(legacy, storage_root=target) == {"unchanged": 3}
    config = ConfigurationRepository(storage_root=target)
    profile = config.load()
    profile.selected_limb = "derecha"
    config.save(profile)
    assert migrate_legacy_storage(legacy, storage_root=target) == {"conflict": 1, "unchanged": 2}
    assert config.load().selected_limb == "derecha"
    assert {path: path.read_bytes() for path in originals} == initial
    assert set(legacy.rglob("*.*")) == set(originals)
    assert not (target / "profiles").exists()
