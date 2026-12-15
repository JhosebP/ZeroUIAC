from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

import pytest

from application.profiles.profile_lifecycle import ProfileLifecycle, ProfileRuntimeBlocked
from application.profiles.profile_service import ProfileNotFound, ProfileService
from domain.models.calibration_profile import CalibrationProfile
from domain.models.individual_profile import SetupMode, SetupStatus
from infrastructure.persistence.json_repository import (
    InvalidDocument, StorageBusy, StorageConflict, StorageIOError, UnsupportedVersion,
)
from infrastructure.persistence.profile_repository import ProfileRepository
from infrastructure.persistence.storage_paths import StoragePaths
from main import main


def historical_bytes(path, paths):
    if path == paths.calibration:
        return json.dumps(CalibrationProfile().to_dict()).encode()
    return b"historical sentinel"


def change(service, method, *args, **kwargs):
    return getattr(service, method)(*args, revision=service.snapshot().revision, **kwargs)


def create(service, name="Synthetic name", mode="manual"):
    return change(service, "create", name, mode)


def voice_only(service, profile):
    return change(service, "configure_manual", profile.profile_id, ["voice"])


def registry_path(root):
    return root / "profiles" / "registry.json"


def test_repeated_names_persist_as_distinct_profiles(tmp_path):
    service = ProfileService(tmp_path)
    first, second = create(service), create(service)
    assert isinstance(first.profile_id, UUID) and first.profile_id != second.profile_id
    change(service, "configure_manual", first.profile_id, ["voice"], microphone_gain=2)
    change(service, "configure_manual", second.profile_id, ["voice"], microphone_gain=3)
    reopened = ProfileService(tmp_path)
    profiles = {profile.profile_id: profile for profile in reopened.list_profiles()}
    assert profiles[first.profile_id].name == profiles[second.profile_id].name
    assert profiles[first.profile_id].calibration.microphone_gain == 2
    assert profiles[second.profile_id].calibration.microphone_gain == 3
    assert reopened.selected() is None
    storage = reopened.profile_storage_root(first.profile_id)
    assert storage == tmp_path / "profiles" / str(first.profile_id) and not storage.exists()


@pytest.mark.parametrize("identifier", ["../other", "123", None, 3])
def test_invalid_uuid_rejected(tmp_path, identifier):
    with pytest.raises(InvalidDocument):
        ProfileService(tmp_path).get(identifier)


@pytest.mark.parametrize("name", [" ", "bad\nname", "x" * 121])
def test_invalid_names(tmp_path, name):
    with pytest.raises(InvalidDocument):
        create(ProfileService(tmp_path), name)


def test_selection_edit_disable_and_reenable(tmp_path):
    service = ProfileService(tmp_path)
    profile = create(service)
    key = profile.profile_id
    with pytest.raises(ProfileNotFound):
        change(service, "select", UUID(int=41))
    with pytest.raises(InvalidDocument):
        change(service, "select", key)
    voice_only(service, profile)
    change(service, "select", key)
    renamed = change(service, "rename", key, "Renamed")
    assert renamed.profile_id == key and renamed.created_at == profile.created_at
    assert ProfileService(tmp_path).selected().name == "Renamed"
    change(service, "set_enabled", key, False)
    assert service.selected() is None
    with pytest.raises(InvalidDocument):
        change(service, "select", key)
    assert service.get(key).status == SetupStatus.READY
    change(service, "set_enabled", key, True)
    change(service, "select", key)
    assert service.selected().profile_id == key
    change(service, "select", None)
    assert service.selected() is None


@pytest.mark.parametrize("channels,settings", [
    ([], {}), (["head"], {}), (["voice", "voice"], {}),
    (["voice"], {"microphone_gain": 0}), (["voice"], {"microphone_sample_rate": True}),
    (["voice"], {"sensitivity_x": float("nan")}), (["voice"], {"dead_zone": -1}),
    (["voice"], {"selected_limb": "invalid"}), (["voice"], {"is_calibrated": True}),
])
def test_manual_validation_does_not_publish_invalid_changes(tmp_path, channels, settings):
    service = ProfileService(tmp_path)
    key = create(service).profile_id
    with pytest.raises(InvalidDocument):
        change(service, "configure_manual", key, channels, **settings)
    assert service.get(key).status == SetupStatus.PENDING


def test_manual_head_pending_until_neutral_and_preference_changes_invalidate_selection(tmp_path):
    service = ProfileService(tmp_path)
    key = create(service).profile_id
    initial = change(service, "configure_manual", key, ["voice", "head"], sensitivity_y=3)
    assert initial.status == SetupStatus.PENDING and not initial.calibration.is_calibrated
    complete = change(
        service, "configure_manual", key, ["voice", "head"],
        neutral={"yaw": 1, "pitch": 2, "roll": 3},
    )
    assert complete.status == SetupStatus.READY and complete.calibration.neutral_pitch == 2
    other = voice_only(service, create(service))
    change(service, "select", other.profile_id)
    staged = change(service, "update_preferences", other.profile_id, ["voice", "head"])
    assert staged.status == SetupStatus.PENDING and service.selected() is None


def test_assisted_configures_real_calibration_and_confirms_atomically(tmp_path):
    service = ProfileService(tmp_path)
    key = create(service, mode="assisted").profile_id
    change(service, "begin_assisted", key)
    change(service, "choose_assisted_channels", key, ["head", "limb", "voice"], ["head", "limb", "voice"])
    with pytest.raises(InvalidDocument):
        change(service, "record_assisted_pose", key, [])
    change(service, "record_assisted_pose", key, [
        {"yaw": 1, "pitch": 2, "roll": 0}, {"yaw": 3, "pitch": 4, "roll": 0},
    ])
    change(service, "record_assisted_pose", key, [
        {"yaw": 1, "pitch": 2}, {"yaw": 3, "pitch": 4},
    ], cervical=True)
    change(service, "configure_assisted_limb", key, "izquierda")
    with pytest.raises(InvalidDocument):
        change(service, "verify_assisted", key)
    change(service, "configure_assisted_voice", key, 1.5, 16000)
    reopened = ProfileService(tmp_path)
    assert not reopened.get(key).calibration.is_calibrated
    assert change(reopened, "begin_assisted", key).draft.limb_confirmed
    change(reopened, "verify_assisted", key)
    result = change(reopened, "confirm_assisted", key)
    assert result.mode == SetupMode.ASSISTED and result.status == SetupStatus.READY
    assert result.calibration.neutral_yaw == 2 and result.calibration.cervical_pitch_max == 4
    assert result.calibration.selected_limb == "izquierda" and result.draft is None


def test_assisted_skips_unused_channels_and_can_cancel_without_side_effect(tmp_path):
    service = ProfileService(tmp_path)
    profile = voice_only(service, create(service))
    key = profile.profile_id
    change(service, "select", key)
    change(service, "begin_assisted", key)
    with pytest.raises(InvalidDocument):
        change(service, "choose_assisted_channels", key, ["voice"], ["voice", "head"])
    change(service, "choose_assisted_channels", key, ["voice"], ["voice"])
    with pytest.raises(InvalidDocument):
        change(service, "record_assisted_pose", key, [{"yaw": 1, "pitch": 2, "roll": 3}])
    change(service, "configure_assisted_voice", key, 2, 16000)
    change(service, "verify_assisted", key)
    change(service, "configure_assisted_voice", key, 3, 16000)
    with pytest.raises(InvalidDocument):
        change(service, "confirm_assisted", key)
    change(service, "cancel_assisted", key)
    active = service.selected()
    assert active.calibration.microphone_gain == 1 and not active.calibration.is_calibrated
    assert active.draft is None


def test_voice_only_assisted_completion_does_not_invent_calibration(tmp_path):
    service = ProfileService(tmp_path)
    key = create(service, mode="assisted").profile_id
    change(service, "begin_assisted", key)
    change(service, "choose_assisted_channels", key, ["voice"], ["voice"])
    assert service.configuration_status(key)[1] == ("voice", "verification")
    change(service, "configure_assisted_voice", key, 1, 16000)
    change(service, "verify_assisted", key)
    complete = change(service, "confirm_assisted", key)
    assert complete.status == SetupStatus.READY and not complete.calibration.is_calibrated


def test_failed_save_does_not_publish_selection_or_partial_profile(tmp_path, monkeypatch):
    service = ProfileService(tmp_path)
    profile = voice_only(service, create(service))
    path = registry_path(tmp_path)
    original = path.read_bytes()
    real_replace = os.replace

    def fail(source, target):
        if target == path:
            raise PermissionError("synthetic failure")
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(StorageIOError):
        change(service, "select", profile.profile_id)
    assert path.read_bytes() == original and service.selected() is None
    assert not tuple(path.parent.glob("*.tmp"))


def test_repository_conflict_even_when_callers_bypass_service_lease(tmp_path):
    first, second = ProfileRepository(tmp_path), ProfileRepository(tmp_path)
    profile = create(ProfileService(tmp_path))
    a, b = first.load(), second.load()
    a.profiles[profile.profile_id] = replace(profile, name="New")
    b.profiles[profile.profile_id] = replace(profile, name="Stale")
    first.save(a)
    with pytest.raises(StorageConflict):
        second.save(b)
    with pytest.raises(StorageConflict):
        ProfileService(tmp_path).rename(profile.profile_id, "Another", revision=b.revision)
    assert first.load().profiles[profile.profile_id].name == "New"


def test_incomplete_registry_restores_consistent_previous_snapshot(tmp_path):
    service = ProfileService(tmp_path)
    profile = create(service)
    voice_only(service, profile)
    path = registry_path(tmp_path)
    data = json.loads(path.read_bytes())
    del data["profiles"][str(profile.profile_id)]["calibration"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert service.get(profile.profile_id).status == SetupStatus.PENDING
    assert list(path.parent.glob("*.corrupt"))


def test_inexistent_selection_in_registry_is_not_silently_applied(tmp_path):
    service = ProfileService(tmp_path)
    profile = create(service)
    path = registry_path(tmp_path)
    data = json.loads(path.read_bytes())
    data["selected"] = str(profile.profile_id)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(InvalidDocument):
        service.selected()


def test_unknown_registry_version_remains_intact(tmp_path):
    service = ProfileService(tmp_path)
    create(service)
    path = registry_path(tmp_path)
    path.write_bytes(b'{"schema_version":99,"future":true}')
    with pytest.raises(UnsupportedVersion):
        service.snapshot()
    assert path.read_bytes() == b'{"schema_version":99,"future":true}'


def test_selection_blocked_during_motor_and_after_unconfirmed_release(tmp_path):
    service = ProfileService(tmp_path)
    profile = voice_only(service, create(service))
    revision = service.snapshot().revision
    lifecycle = ProfileLifecycle(tmp_path)
    with lifecycle.motor() as mark:
        mark(release_pending=True)
        with pytest.raises(StorageBusy):
            service.select(profile.profile_id, revision=revision)
    with pytest.raises(ProfileRuntimeBlocked):
        service.select(profile.profile_id, revision=revision)


def test_cross_process_motor_lease_blocks_selection(tmp_path):
    service = ProfileService(tmp_path)
    profile = voice_only(service, create(service))
    child = """
import sys
from application.profiles.profile_lifecycle import ProfileLifecycle
with ProfileLifecycle(sys.argv[1]).motor():
    print("ready", flush=True)
    input()
"""
    with subprocess.Popen(
        [sys.executable, "-B", "-c", child, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            with pytest.raises(StorageBusy):
                change(service, "select", profile.profile_id)
            _, errors = process.communicate("\n", timeout=10)
            assert process.returncode == 0, errors
        finally:
            if process.poll() is None:
                process.kill()
    change(service, "select", profile.profile_id)
    assert service.selected().profile_id == profile.profile_id


def test_damaged_safety_marker_does_not_restore_an_unsafe_old_state(tmp_path):
    lifecycle = ProfileLifecycle(tmp_path)
    with lifecycle.motor() as mark:
        mark(release_pending=False)
        mark(release_pending=True)
    marker = tmp_path / "profiles" / "motor-state.json"
    marker.write_bytes(b"broken")
    with pytest.raises(InvalidDocument):
        with lifecycle.stopped():
            pytest.fail("An older clean marker must not clear the motor restriction.")
    assert marker.read_bytes() == b"broken"


def test_main_respects_selection_and_historical_data_remains_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("main.__file__", str(tmp_path / "synthetic-main.py"))
    paths = StoragePaths()
    historical = [paths.calibration, paths.learning, paths.sessions / "synthetic.json"]
    for path in historical:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(historical_bytes(path, paths))
    calls = []

    def simulate(mark_safety, context, paths, tracker):
        mark_safety(release_pending=True)
        calls.append(context.profile_id)
        mark_safety(release_pending=False)
        return 0

    monkeypatch.setattr("main._run_engine", simulate)
    service = ProfileService()
    assert main() == 0  # No profiles.
    pending = create(service)
    assert main() == 0  # A single pending profile is not auto-selected.
    ready = voice_only(service, pending)
    change(service, "select", ready.profile_id)
    assert main() == 0
    assert main(unassigned=True) == 0
    assert calls == [None, None, ready.profile_id, None]
    assert all(path.read_bytes() == historical_bytes(path, paths) for path in historical)
    assert set(paths.unassigned.rglob("*.json")) == set(historical)


@pytest.fixture
def simulated_start(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("main.__file__", str(tmp_path / "synthetic-main.py"))
    paths = StoragePaths()
    history = [paths.calibration, paths.learning, paths.sessions / "synthetic.json"]
    for path in history:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(historical_bytes(path, paths))
    calls = []

    def simulate(mark_safety, context, paths, tracker):
        mark_safety(release_pending=True)
        calls.append(context.profile_id or "historical")
        mark_safety(release_pending=False)
        return 0

    monkeypatch.setattr("main._run_engine", simulate)
    yield ProfileService(), registry_path(paths.root), calls
    assert set(paths.unassigned.rglob("*.json")) == set(history)
    assert all(path.read_bytes() == historical_bytes(path, paths) for path in history)


@pytest.fixture
def damaged_selection(simulated_start):
    service, path, calls = simulated_start
    key = voice_only(service, create(service)).profile_id
    change(service, "select", key)
    assert main() == 0 and calls == [key]
    calls.clear()
    assert json.loads(path.with_suffix(".json.bak").read_bytes())["selected"] is None
    path.write_bytes(b"broken")
    return service, path, calls, key


def test_h01_blocks_first_and_second_start(damaged_selection, capsys):
    service, path, calls, key = damaged_selection
    assert main() == 1
    assert "--unassigned" in capsys.readouterr().out
    restored = json.loads(path.read_bytes())
    assert restored["selected"] is None and restored["recovery_id"]
    assert service.get(key).status == SetupStatus.READY
    assert main() == 1 and not calls


def test_h01_query_and_unrelated_edit_preserve_block(damaged_selection):
    service, path, calls, key = damaged_selection
    assert service.selected() is None
    recovery = service.snapshot().recovery_id
    change(service, "rename", key, "Edited")
    assert recovery and ProfileService().snapshot().recovery_id == recovery
    assert main() == 1 and not calls


def test_h01_override_is_temporary(damaged_selection):
    service, path, calls, key = damaged_selection
    assert main() == 1
    before = path.read_bytes()
    assert main(unassigned=True) == 0
    assert path.read_bytes() == before
    assert main() == 1 and calls == ["historical"]


def test_h01_override_requires_physical_release(damaged_selection):
    service, path, calls, key = damaged_selection
    assert service.snapshot().recovery_id
    with service.lifecycle.motor() as mark:
        mark(release_pending=True)
    assert main(unassigned=True) == 1 and not calls
    with pytest.raises(ProfileRuntimeBlocked):
        change(service, "select", None)


@pytest.mark.parametrize("personal", [False, True])
def test_h01_explicit_resolution(damaged_selection, personal):
    service, path, calls, key = damaged_selection
    snapshot = service.snapshot()
    assert snapshot.recovery_id
    with pytest.raises(ProfileNotFound):
        service.select(UUID(int=42), revision=snapshot.revision)
    assert service.snapshot().recovery_id == snapshot.recovery_id
    service.select(key if personal else None, revision=snapshot.revision)
    assert ProfileService().snapshot().recovery_id is None
    assert main() == 0
    assert calls == [key if personal else "historical"]


def test_h01_atomic_recovery_write_failure(damaged_selection, monkeypatch):
    service, path, calls, key = damaged_selection
    original = os.replace
    attempts = []

    def fail(source, target):
        if target == path:
            attempts.append(json.loads(Path(source).read_bytes())["recovery_id"])
            raise PermissionError("synthetic failure")
        return original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        assert main() == 1
        assert main() == 1
        assert len(attempts) == 2 and all(attempts)
        assert path.read_bytes() == b"broken"
    assert main() == 1 and not calls
    assert service.snapshot().recovery_id


def test_h01_new_installation_and_clean_v1(simulated_start):
    service, path, calls = simulated_start
    assert main() == 0 and not path.exists()
    path.write_bytes(b'{"schema_version":1,"profiles":{},"selected":null}')
    assert main() == 0 and calls == ["historical", "historical"]


def test_h01_missing_primary_and_repeated_v1_recovery(simulated_start):
    service, path, calls = simulated_start
    assert service.snapshot().revision is None
    path.with_suffix(".json.bak").write_bytes(b'{"schema_version":1,"profiles":{},"selected":null}')
    first = service.snapshot()
    assert first.recovery_id
    path.unlink()
    with pytest.raises(StorageConflict):
        service.select(None, revision=first.revision)
    assert service.snapshot().recovery_id != first.recovery_id
    assert main() == 1 and not calls


def test_h01_recovered_personal_selection_cannot_clear_block_by_disable(simulated_start):
    service, path, calls = simulated_start
    key = voice_only(service, create(service)).profile_id
    change(service, "select", key)
    change(service, "rename", key, "Edited")
    path.write_bytes(b"broken")
    assert service.selected().profile_id == key
    change(service, "set_enabled", key, False)
    assert service.selected() is None and service.snapshot().recovery_id
    assert main() == 1 and not calls
