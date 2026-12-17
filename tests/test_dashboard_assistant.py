from threading import Event
from unittest.mock import Mock

import pytest

from application.profiles import neutral_capture
from application.profiles.profile_service import ProfileService
from infrastructure.persistence.json_repository import StorageBusy
from application.profiles.profile_lifecycle import ProfileRuntimeBlocked
from tests.test_admin_profiles import admin, create


@pytest.fixture
def camera(admin, monkeypatch):
    sensor = Mock()

    def collect(stack, permitted):
        assert permitted()
        sensor.open()
        stack.callback(sensor.release)
        return [dict(yaw=i, pitch=1, roll=2) for i in range(10)]

    monkeypatch.setattr(neutral_capture, "acquire", collect)
    return sensor


def measure(c, path, approved=True):
    capture = c.app.state.capture
    assert c.edit(path + "/capture", kind="neutral").status_code == 202
    capture.prompt(lambda name: approved)
    if approved:
        capture.worker.join(3)
        assert not capture.worker.is_alive()
    status = c.get("/api/profiles"+path+"/capture")
    assert "yaw" not in status.text
    return status.json()


def test_assistant(admin, camera, tmp_path):
    c = admin
    path = create(c, "assisted")
    step = path+"/assisted/"
    assert c.edit(step+"begin").is_success
    assert c.edit(step+"confirm").status_code == 409
    channels = ["voice", "limb", "head"]
    assert c.edit(step+"channels", available=channels, selected=channels).is_success
    assert measure(c, path, False)["state"] == "denied"
    camera.open.assert_not_called()
    ref = measure(c, path)["reference"]
    camera.release.assert_called_once()
    assert c.edit(step+"pose", reference=ref).is_success
    assert c.edit(step+"pose", reference=ref).status_code == 409
    assert c.edit(step+"limb", lateralidad="izquierda").is_success
    assert c.edit(step+"voice", gain=1.5, sample_rate=16000).is_success
    assert c.edit(step+"verify").is_success
    d = c.get("/api/profiles"+path).json()
    assert d["draft"]["pending"] == [] and not d["neutral_recorded"]
    assert c.edit(step+"confirm").is_success
    p = ProfileService(tmp_path).list_profiles()[0]
    assert p.calibration.neutral_yaw == 4.5 and p.calibration.selected_limb == "izquierda"
    assert p.status.value == "ready" and p.draft is None
    assert c.edit(step+"begin").is_success
    assert c.edit(step+"cancel").is_success
    assert ProfileService(tmp_path).list_profiles()[0].calibration == p.calibration


@pytest.mark.parametrize("case", ["expired", "other", "revoke", "changed", "valid"])
def test_measurement_bound_to_context(admin, camera, case):
    c = admin
    a, b = create(c), create(c)
    capture = c.app.state.capture
    ref = measure(c, a)["reference"]
    settings = c.get("/api/profiles"+a).json()["settings"]
    if case == "expired":
        capture.clock = lambda: capture.deadline
    elif case == "other":
        a = b
    elif case == "revoke":
        c.control.revoke()
        assert capture.samples is None
        return
    elif case == "changed":
        c.edit(a+"/rename", name="nuevo")
    response = c.edit(a+"/manual", settings=settings, channels=["voice", "head"], neutral_ref=ref)
    assert response.status_code == (200 if case == "valid" else 409)


def test_failed_release_keeps_marker(admin, camera, tmp_path):
    path = create(admin)
    camera.release.side_effect = RuntimeError
    assert measure(admin, path)["state"] == "failed"
    with pytest.raises(ProfileRuntimeBlocked):
        with ProfileService(tmp_path).lifecycle.motor():
            pytest.fail()


def test_cancel_while_reading(admin, camera, monkeypatch, tmp_path):
    c = admin
    path = create(c)
    ready, finish = Event(), Event()

    def slow(stack, permitted):
        stack.callback(camera.release)
        ready.set()
        assert finish.wait(3)
        assert not permitted()
        return [dict(yaw=1, pitch=1, roll=2)]

    monkeypatch.setattr(neutral_capture, "acquire", slow)
    capture = c.app.state.capture
    assert c.edit(path+"/capture", kind="neutral").status_code == 202
    capture.prompt(lambda _: True)
    assert ready.wait(3)
    try:
        with pytest.raises(StorageBusy):
            with ProfileService(tmp_path).lifecycle.motor():
                pytest.fail()
        c.control.revoke(close=True)
    finally:
        finish.set()
        capture.close()
    camera.release.assert_called_once()
    assert capture.samples is None


def test_camera_adapter_requires_permission_and_releases(monkeypatch):
    import cv2
    from contextlib import ExitStack
    from types import SimpleNamespace
    from modules.vision import face_tracker, head_pose

    video, face, pose = Mock(), Mock(), Mock()
    monkeypatch.setattr(cv2, "VideoCapture", video)
    monkeypatch.setattr(cv2, "flip", lambda frame, _: frame)
    monkeypatch.setattr(face_tracker, "FaceTracker", face)
    monkeypatch.setattr(head_pose, "HeadPoseEstimator", pose)
    video.return_value.read.return_value = True, SimpleNamespace(shape=(480, 640, 3))
    pose.return_value.estimate.return_value = dict(yaw=1, pitch=2, roll=3, rotation_vector="private")
    with ExitStack() as stack:
        with pytest.raises(PermissionError):
            neutral_capture.acquire(stack, lambda: False)
        video.assert_not_called()
        result = neutral_capture.acquire(stack, lambda: True)
        assert result == [dict(yaw=1, pitch=2, roll=3)] * 10
    video.return_value.release.assert_called_once()
    face.return_value.close.assert_called_once()


def test_withdraw_during_prompt(admin, camera):
    path = create(admin)
    capture = admin.app.state.capture
    assert admin.edit(path + "/capture", kind="neutral").status_code == 202

    def leave(name):
        admin.control.revoke(close=True)
        return True

    capture.prompt(leave)
    assert capture.worker is None
    camera.open.assert_not_called()
