"""Synthetic regression checks for the independent dashboard review."""
import os
from dataclasses import replace
from threading import Event, Thread
from uuid import uuid4

import pytest

from application.profiles.execution_context import execution_context
from application.profiles.profile_service import ProfileService
from infrastructure.persistence.profile_repository import ProfileRepository
from infrastructure.persistence.storage_paths import StoragePaths
from tests.test_admin_profiles import admin, create
from tests.test_native_shutdown import ui
from tests.test_dashboard_assistant import camera, measure
from tests.test_dashboard_history import page, run, seed, snapshot
from tests.test_profile_execution import Action, env, main, select, train


def prepared(c, service, key, *, own_pose=False):
    base = f"/{key}/assisted/"
    channels = ["voice", "head", "limb"]
    assert c.edit(base+"begin").is_success
    assert c.edit(base+"channels", selected=channels, available=channels).is_success
    if own_pose:
        service.record_assisted_pose(key, [dict(yaw=22, pitch=2, roll=1)],
                                     revision=service.snapshot().revision)
    assert c.edit(base+"limb", lateralidad="derecha").is_success
    assert c.edit(base+"voice", gain=1.2, sample_rate=16000).is_success
    assert c.edit(base+"verify").is_success
    return base


def test_recalibration_with_verified_draft_and_learning(env):
    root = env.paths.root
    key = select(env.service)
    env.interact = lambda v, r: train(r, Action.INCREASE_VOICE_WEIGHT)
    assert main.main() == 0
    learning = env.paths.profile_root(key) / "adaptation" / "learning.json"
    before = learning.read_bytes()
    q = env.runs[0].q_agent.get_persistence_snapshot()
    assert q[0] and q[1] < 0.1
    with env.service.lifecycle.exclusive_context():
        first = admin.__wrapped__(root)
        base = prepared(first, env.service, key)
        old = first.catalog()["revision"]
        first.control.revoke(close=True)
    with env.service.lifecycle.exclusive_context(), env.service.lifecycle.motor(), execution_context(
            env.paths, env.service.lifecycle, False, None) as ctx:
        assert ctx.calibration.get_profile().neutral_yaw == 5
        ctx.calibration.calibrate_neutral([dict(yaw=12, pitch=3, roll=1)]*10)
    with env.service.lifecycle.exclusive_context():
        c = admin.__wrapped__(root)
        p = ProfileService(root).get(key)
        assert p.calibration.neutral_yaw == p.draft.calibration.neutral_yaw == 12
        assert p.draft.pending_steps() == ("verification",)
        assert c.post("/api/profiles"+base+"confirm", json={"revision":old}).status_code == 409
        assert c.edit(base+"confirm").status_code == 409
        assert c.edit(base+"verify").is_success
        fields = c.get(f"/api/profiles/{key}").json()["draft"]["review_fields"]
        assert set(fields) == {"gain", "sample_rate", "limb"}
        assert c.edit(base+"confirm", resolutions={k:"draft" for k in fields}).is_success
        c.control.revoke(close=True)
    assert learning.read_bytes() == before

    def restarted(v, runtime):
        assert v.profile.neutral_yaw == 12 and v.profile.microphone_gain == 1.2
        assert runtime.q_agent.get_persistence_snapshot() == q

    env.interact = restarted
    assert main.main() == 0


def test_independent_changes_and_explicit_review(admin, tmp_path):
    service = ProfileService(tmp_path)
    key = select(service)
    base = prepared(admin, service, key, own_pose=True)
    with service.lifecycle.motor(), execution_context(StoragePaths(tmp_path), service.lifecycle, False, None) as ctx:
        ctx.calibration.calibrate_neutral([dict(yaw=12, pitch=3, roll=0)])
        ctx.calibration.calibrate_cervical_range([dict(yaw=-7, pitch=-1), dict(yaw=9, pitch=8)])
        ctx.calibration.set_microphone_gain(1.8)
    p = ProfileService(tmp_path).get(key)
    assert not p.draft.verified and p.draft.calibration.neutral_yaw == 22
    assert p.draft.calibration.microphone_gain == 1.2
    assert p.draft.calibration.cervical_pitch_max == 8
    assert admin.edit(base+"verify").is_success
    revision = admin.catalog()["revision"]
    assert admin.edit(base+"confirm").status_code == 409
    assert admin.edit(base+"confirm", resolutions={"neutral":"draft"}).status_code == 409
    assert admin.catalog()["revision"] == revision
    decisions = dict(neutral="current", gain="current", sample_rate="draft", limb="draft")
    assert admin.edit(base+"confirm", resolutions=decisions).is_success
    final = ProfileService(tmp_path).get(key).calibration
    assert (final.neutral_yaw, final.neutral_pitch, final.neutral_roll) == (12, 3, 0)
    assert final.cervical_yaw_min == -7 and final.cervical_pitch_max == 8
    assert final.microphone_gain == 1.8 and final.microphone_sample_rate == 16000
    assert final.selected_limb == "derecha"


def test_preexisting_verified_copy_needs_resolution(admin, tmp_path):
    service = ProfileService(tmp_path)
    key = select(service)
    base = prepared(admin, service, key)
    # Simulate a catalog persisted by the former runtime without draft reconciliation.
    reg = service.snapshot()
    p = reg.profiles[key]
    reg.profiles[key] = replace(p, calibration=replace(p.calibration, neutral_yaw=12, sensitivity_x=7))
    service.repository.save(reg)
    assert admin.edit(base+"confirm").status_code == 409
    assert admin.edit(base+"confirm", resolutions=dict(
        neutral="current", gain="draft", sample_rate="draft", limb="draft")).is_success
    saved = service.get(key).calibration
    assert (saved.neutral_yaw, saved.sensitivity_x, saved.microphone_gain) == (12,7,1.2)


def test_stale_confirm_cannot_cross_calibration_save(admin, tmp_path, monkeypatch):
    service = ProfileService(tmp_path)
    key = select(service)
    base = prepared(admin, service, key)
    payload = dict(revision=service.snapshot().revision,
                   resolutions=dict(gain="draft", sample_rate="draft", limb="draft"))
    entered, resume = Event(), Event()
    save = ProfileRepository.save

    def pause(repo, registry):
        entered.set()
        assert resume.wait(5)
        return save(repo, registry)

    monkeypatch.setattr(ProfileRepository, "save", pause)
    with service.lifecycle.motor(), execution_context(StoragePaths(tmp_path), service.lifecycle, False, None) as ctx:
        worker = Thread(target=ctx.calibration.calibrate_neutral, args=([dict(yaw=12,pitch=3,roll=1)],))
        worker.start()
        try:
            assert entered.wait(3)
            assert admin.post("/api/profiles"+base+"confirm", json=payload).status_code == 409
        finally:
            resume.set()
            worker.join(3)
        assert not worker.is_alive()
    assert admin.post("/api/profiles"+base+"confirm", json=payload).status_code == 409
    assert service.get(key).calibration.neutral_yaw == 12
    assert admin.edit(base+"cancel").is_success
    assert service.get(key).calibration.neutral_yaw == 12


@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize("when", ["iterate", "close"])
def test_interrupted_enumeration(personal, when, tmp_path, monkeypatch):
    c, store = run(StoragePaths(tmp_path), uuid4() if personal else None)
    assert page(c).json()["items"] == [] and not list(tmp_path.iterdir())
    seed(store, "visible")
    (store.base_directory / "folder.json").mkdir()
    assert len(page(c).json()["items"]) == 1
    before = snapshot(tmp_path)
    original = os.scandir

    class Interrupted:
        def __enter__(self):
            self.directory = original(store.base_directory)
            return self

        def __iter__(self):
            yield from self.directory
            if when == "iterate":
                raise FileNotFoundError("private")

        def __exit__(self, *args):
            self.directory.close()
            if when == "close":
                raise FileNotFoundError("private")

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", lambda p: Interrupted() if p == store.base_directory else original(p))
        response = page(c)
        assert response.status_code == 503 and "private" not in response.text
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("assisted", [True, False])
def test_server_expiry_and_repeat(admin, camera, assisted):
    key = create(admin)
    if assisted:
        assert admin.edit(key+"/assisted/begin").is_success
        assert admin.edit(key+"/assisted/channels", selected=["voice","head"],
                          available=["voice","head"]).is_success
    cap = admin.app.state.capture
    now = [0]
    cap.clock = lambda: now[0]
    ready = measure(admin, key)
    assert ready["remaining_ms"] == 60000
    now[0] = 59
    assert admin.get("/api/profiles"+key+"/capture").json()["remaining_ms"] == 1000

    def apply(ref):
        if assisted:
            return admin.edit(key+"/assisted/pose", reference=ref)
        return admin.edit(key+"/manual", channels=["voice","head"], settings={}, neutral_ref=ref)

    before = admin.catalog()["revision"]
    now[0] = 60
    failure = apply(ready["reference"])
    assert failure.status_code == 409 and failure.json()["detail"] == "measurement_expired"
    assert cap.reference is cap.samples is None
    assert admin.catalog()["revision"] == before
    second = measure(admin, key)["reference"]
    assert apply(ready["reference"]).json()["detail"] == "measurement_invalid"
    assert apply(second).is_success
    assert apply(second).json()["detail"] == "measurement_invalid"


def test_changed_revision_is_not_expiration(admin, camera):
    key = create(admin)
    ref = measure(admin, key)["reference"]
    assert admin.edit(key+"/rename", name="Changed").is_success
    r = admin.edit(key+"/manual", channels=["voice","head"], settings={}, neutral_ref=ref)
    assert r.status_code == 409 and r.json()["detail"] == "revision_conflict"


def test_capture_progress_and_release_failure(admin, camera):
    key = create(admin)
    cap = admin.app.state.capture
    assert admin.edit(key+"/capture", kind="neutral").status_code == 202
    url = "/api/profiles"+key+"/capture"
    phases = [admin.get(url).json()["phase"]]

    def opened():
        phases.append(admin.get(url).json()["phase"])

    def release():
        phases.append(admin.get(url).json()["phase"])
        raise RuntimeError("synthetic")

    camera.open.side_effect = opened
    camera.release.side_effect = release
    cap.prompt(lambda _: True)
    cap.worker.join(4)
    assert not cap.worker.is_alive()
    assert phases == ["permission","preparing","releasing"]
    assert admin.get(url).json()["release_unknown"]
    assert cap.reference is None


def test_capture_guidance_without_images(admin, monkeypatch):
    import cv2
    from types import SimpleNamespace
    from unittest.mock import Mock
    from modules.vision import face_tracker, head_pose

    key = create(admin)
    video, face, pose = Mock(), Mock(), Mock()
    monkeypatch.setattr(cv2, "VideoCapture", lambda: video)
    monkeypatch.setattr(cv2, "flip", lambda frame, _: frame)
    monkeypatch.setattr(face_tracker, "FaceTracker", lambda: face)
    monkeypatch.setattr(head_pose, "HeadPoseEstimator", lambda: pose)
    video.open.return_value = False
    assert measure(admin, key)["state"] == "unavailable"
    video.release.assert_called_once()
    video.read.assert_not_called()

    phases = []
    def frame():
        status = admin.get("/api/profiles"+key+"/capture").json()
        assert status["state"] == "pending" and status["reference"] is None
        phases.append(status["phase"])
        return True, SimpleNamespace(shape=(480, 640, 3))

    video.open.return_value = True
    video.read.side_effect = frame
    pose.estimate.return_value = dict(yaw=2, pitch=1, roll=0)
    assert measure(admin, key)["state"] == "ready"
    assert phases == ["searching"] + ["measuring"] * 9
    assert video.release.call_count == 2
    face.close.assert_called_once()


def test_camera_unavailable_and_new_request(admin, camera):
    from application.profiles.neutral_capture import CameraUnavailable

    key = create(admin)
    camera.open.side_effect = CameraUnavailable
    result = measure(admin, key)
    assert result["state"] == "unavailable" and result["reference"] is None
    camera.open.side_effect = None
    assert measure(admin, key)["state"] == "ready"


def test_native_owner_raises_camera_prompt_once(admin, camera, ui, monkeypatch):
    import tkinter
    from presentation.native_privacy import _panel

    key = create(admin)
    assert admin.edit(key+"/capture", kind="neutral").status_code == 202
    monkeypatch.setattr(tkinter.Tk, "lift", lambda self: self.record("lift"), raising=False)
    ui.answers = iter([False])
    ui.actions.put("tick")
    ui.actions.put("X")
    cap = admin.app.state.capture
    ready = Event()
    worker = Thread(target=_panel, args=(admin.control, Event(), ready), kwargs={"capture":cap})
    worker.start()
    worker.join(4)
    assert ready.is_set() and not worker.is_alive()
    assert [name for name, _ in ui.calls].count("lift") == 1
    assert len(ui.prompts) == 1
    camera.open.assert_not_called()
    assert cap.worker is None
    assert admin.control.closed
