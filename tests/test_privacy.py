from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
import json
from main import build_local_api

import pytest
from tests.test_profile_execution import env, main, events, Action, select, voice, vision
from application.security.consent import Consent
from modules.voice.microphone import MicrophoneStream


@pytest.mark.parametrize("denied", ["microphone", "camera"])
def test_refusal(env, denied, monkeypatch):
    key = select(env.service)
    asked = []

    @contextmanager
    def authorize(context, visual):
        permission = Consent(context, visual)
        permission.request(lambda device: not asked.append(device) and device != denied)
        yield permission

    monkeypatch.setattr(main, "authorize", authorize)
    before = {p: p.read_bytes() for p in env.paths.root.rglob("*.json")}
    assert main.main() == 1
    assert asked[-1] == denied
    assert before == {p: p.read_bytes() for p in env.paths.root.rglob("*.json")}
    voice.MicrophoneStream.assert_not_called()
    vision.FaceTracker.assert_not_called()


@pytest.mark.parametrize("suspend", [True, False])
def test_withdraw(env, suspend):
    key = select(env.service, ("voice", "limb"))

    def interact(v, r):
        r.q_agent.choose_action = Mock(return_value=Action.INCREASE_LIMB_WEIGHT)
        events(r)
        assert r.step(force=True).changed
        events(r)
        assert r.checkpoint.weights.snapshot().limb == 1.05
        if suspend:
            r.system_mode_manager.suspend()
        env.consent.withdraw()
        assert not env.consent.allowed("microphone")
        assert env.consent.control.closed
        assert r.checkpoint.weights.snapshot().limb == 1
        with r.system_mode_manager.processing() as active:
            assert not active

    env.interact = interact
    assert main.main() == 0
    data = json.loads((env.paths.profile_root(key) / "adaptation/learning.json").read_bytes())
    assert data["weights"]["limb"] == 1
    assert data["learning"]["epsilon"] == .10
    voice.MicrophoneStream.return_value.stop.assert_called_once()


def test_initialization(env):
    select(env.service)
    main.AnnotationOverlay.return_value.start.side_effect = lambda: env.consent.withdraw()
    assert main.main() == 1
    voice.MicrophoneStream.assert_not_called()
    main.AnnotationOverlay.return_value.stop.assert_called_once()


def test_new_run():
    context = SimpleNamespace(session_id="run", profile_id=None)
    grant = Consent(context, False)
    assert grant.request(lambda device: device == "microphone")
    assert grant.allowed("microphone") and not grant.allowed("camera")
    assert grant.snapshot()["microphone"]["state"] == "sin comprobar"
    assert not Consent(context, False).allowed("microphone")
    grant.withdraw()
    assert not grant.request(lambda _: True)


def test_buffer():
    mic = MicrophoneStream()
    with pytest.raises(PermissionError):
        mic.start()
    mic.permitted = lambda: True
    for _ in range(6):
        mic._callback(bytes(10), 5, None, None)
    assert mic.audio_queue.qsize() == 4
    mic.stop()
    mic._callback(bytes(10), 5, None, None)
    assert mic.audio_queue.empty()


def test_private_dictation(capsys):
    from tests.test_voice_control_service import create_service
    service, _, dictation, _ = create_service()
    dictation.process_audio.return_value = "private synthetic phrase"
    assert service._process_dictation_mode(b"synthetic", Mock()) == "private synthetic phrase"
    assert "private" not in capsys.readouterr().out


def test_integrated_http_denials(env, monkeypatch):
    from tests.control_client import linked, local
    select(env.service)
    captured = []
    main.AnnotationOverlay.return_value.commands_visible = False

    def compose(**kwargs):
        facade, app = build_local_api(**kwargs)
        captured.append(app)
        return facade, app

    monkeypatch.setattr(main, "build_local_api", compose)

    def interact(v, runtime):
        client = local(captured[0])
        before = runtime.q_agent.get_q_table_snapshot(), runtime.q_agent.epsilon
        snapshot = runtime.session_manager.get_snapshot()
        for _ in range(10):
            assert client.post("/api/system/suspend").status_code == 401
        assert runtime.system_mode_manager.is_active()
        assert before == (runtime.q_agent.get_q_table_snapshot(), runtime.q_agent.epsilon)
        assert snapshot["session_id"] == runtime.session_manager.get_snapshot()["session_id"]
        panel = linked(captured[0])
        assert panel.get("/api/status").status_code == 200
        assert panel.post("/api/system/suspend").status_code == 200
        assert env.consent.snapshot()["microphone"]["interaction_suspended"]
        env.consent.withdraw()
        assert panel.post("/api/system/activate").status_code == 401

    env.interact = interact
    assert main.main() == 0


@pytest.mark.parametrize("failure", [True, False])
def test_drag_withdrawal_offline(env, failure):
    select(env.service)
    mouse = main.MouseController.return_value
    mouse.held = True

    def release():
        mouse.held = False

    mouse.stop_drag.side_effect = release
    main.LocalApiServer.side_effect = RuntimeError("api offline")
    if failure:
        voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("private audio marker")

    def interact(v, runtime):
        env.consent.withdraw()
        assert not mouse.held
        assert env.consent.control.closed

    env.interact = interact
    assert main.main() == (4 if failure else 0)
    assert env.consent.snapshot()["microphone"]["release_unknown"] == failure


def test_open_failure(env, capsys):
    select(env.service, ("voice",))
    voice.MicrophoneStream.return_value.start.side_effect = RuntimeError("private marker")
    assert main.main() == 1
    assert env.consent.snapshot()["microphone"]["available"] is False
    assert "private marker" not in capsys.readouterr().out
    vision.FaceTracker.assert_not_called()


def test_refusal_voice_only(env, monkeypatch):
    select(env.service, ("voice",))

    @contextmanager
    def deny(context, visual):
        assert not visual
        yield Consent(context, visual)

    monkeypatch.setattr(main, "authorize", deny)
    assert main.main() == 1
    voice.MicrophoneStream.assert_not_called()


@pytest.mark.parametrize("path", ["head", "limb", "multimodal", "camera", "face"])
def test_camera_denied_before_open(monkeypatch, path):
    from application.interaction.head_control_service import HeadControlService
    from application.interaction.limb_control_service import LimbControlService
    from modules.vision import camera, face_tracker
    opener = Mock(side_effect=AssertionError("unexpected camera"))
    monkeypatch.setattr(vision.cv2, "VideoCapture", opener)
    denied = Consent(SimpleNamespace(session_id="temporary", profile_id=None), True)
    if path in ("face", "camera"):
        ask = Mock(return_value=False)
        monkeypatch.setattr("tkinter.messagebox.askyesno", ask)
        (camera if path == "camera" else face_tracker).main()
        ask.assert_called_once()
    elif path == "multimodal":
        with pytest.raises(PermissionError):
            vision.MultimodalVisionService.run(SimpleNamespace(consent=denied))
    else:
        cls = HeadControlService if path == "head" else LimbControlService
        with pytest.raises(PermissionError):
            cls.run(object.__new__(cls), consent=denied)
    opener.assert_not_called()


def test_withdraw_slow_release(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from tests.test_engine_integrity import marker
    select(env.service)
    waiting, finish = Event(), Event()

    def slow_release():
        waiting.set()
        finish.wait(8)

    voice.MicrophoneStream.return_value.stop.side_effect = slow_release
    env.interact = lambda v, r: env.consent.withdraw()
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(main.main)
        try:
            assert waiting.wait(3)
            assert env.consent.withdrawn.is_set() and env.consent.control.closed
            assert not task.done() and marker(env)
            assert main.main(unassigned=True) == 1
        finally:
            finish.set()
        assert task.result(timeout=4) == 0


def test_audio_diagnostic(env, capsys):
    select(env.service)
    voice.MicrophoneStream.return_value.read.side_effect = None
    mic = voice.MicrophoneStream.return_value
    start = mic.start

    def configure():
        mic.read.side_effect = RuntimeError("synthetic audio sequence")

    start.side_effect = configure
    assert main.main() == 1
    output = capsys.readouterr()
    assert "synthetic audio sequence" not in output.out + output.err
