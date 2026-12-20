"""Deterministic withdrawal races. Only synthetic inputs and in-process HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from application.facade.zero_ui_application_facade import ZeroUIApplicationFacade
from application.interaction.engine_resources import EngineResources
from application.interaction.system_mode_manager import SystemModeManager
from application.security.consent import Consent
from modules.voice.microphone import MicrophoneStream
from presentation.api.app import create_app
from tests.control_client import linked, local
from tests.test_adaptive_safety import engine, no_timers
from tests.test_profile_execution import env, main, select, vision, voice
from tests.test_residual_evidence import ready


def permission(runtime=None, release=None):
    profile = runtime.checkpoint.profile_id if runtime else None
    consent = Consent(SimpleNamespace(session_id="synthetic", profile_id=profile), True)
    assert consent.request(lambda _: True)
    res = consent.resources = EngineResources()
    res.consent = consent
    res.runtime = runtime
    res.mode = (runtime.system_mode_manager if runtime else
                SystemModeManager(boundary=consent.boundary, release_held_actions=release))
    return consent


def panel(consent):
    facade = ZeroUIApplicationFacade(
        system_mode_manager=consent.resources.mode, session_manager=Mock(),
        adaptive_parameters_manager=Mock(), adaptive_channel_weights=Mock(),
        q_learning_agent=Mock(), voice_mode_manager=Mock(), zoom_mode_manager=Mock(),
        commands_presenter=Mock(), command_catalog_provider=dict)
    return facade, linked(create_app(facade, control=consent.control))


class Pause:
    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def __call__(self):
        self.entered.set()
        assert self.release.wait(6)


@pytest.mark.parametrize("method", ["step", "finalize"])
@pytest.mark.parametrize("point", ["reward", "before_seal", "after_seal"])
def test_withdraw_wins_until_publication(tmp_path, no_timers, method, point):
    replay = ready(tmp_path, populated=True)
    runtime = replay.runtime
    consent = permission(runtime)
    facade, client = panel(consent)
    saved = runtime.checkpoint.generation
    before = runtime._origin[0]
    assert before[0] and before[1] == .0995 and saved["weights"]["voice"] == 1.05
    assert runtime.checkpoint.weights.snapshot().voice == 1.10
    choices = runtime.q_agent.choose_action.call_count
    pause, activation = Pause(), Pause()
    obj, name = ((runtime.reward_calculator, "calculate") if point == "reward"
                 else (replay.session, "seal_reward_period"))
    original = getattr(obj, name)
    activate = facade.activate

    def intercept(*args):
        if point != "after_seal":
            pause()
        result = original(*args)
        if point == "after_seal":
            assert result
            pause()
        return result

    def admitted():
        activation()
        return activate()

    with patch.object(obj, name, intercept), patch.object(facade, "activate", admitted), ThreadPoolExecutor(4) as pool:
        request = pool.submit(client.post, "/api/system/activate")
        try:
            assert activation.entered.wait(3)
            action = pool.submit(getattr(runtime, method))
            assert pause.entered.wait(3)
            stop = pool.submit(consent.withdraw)
            assert consent.withdrawn.wait(3)
            assert consent.control.closed and not consent.allowed("microphone")
            disable = pool.submit(runtime.set_adaptation_enabled, False)
        finally:
            activation.release.set()
            pause.release.set()
        assert action.result(4) is None
        assert request.result(4).status_code == 503
        stop.result(4)
        disable.result(4)
    assert not consent.resources.errors
    assert runtime.finalize() is None
    assert runtime.q_agent.choose_action.call_count == choices
    assert runtime.q_agent.get_persistence_snapshot() == before
    assert runtime.checkpoint.generation == saved
    assert runtime.safety_status()["provisional"] is None
    assert not runtime.safety_status()["vetoes"]
    assert runtime.checkpoint.weights.snapshot().as_dict() == saved["weights"]
    assert runtime.checkpoint.save(runtime.q_agent)
    again = engine(tmp_path, key=runtime.checkpoint.profile_id).runtime
    assert again.q_agent.get_persistence_snapshot() == before
    assert again.checkpoint.generation == saved
    assert again.checkpoint.parameters.snapshot() == runtime.checkpoint.parameters.snapshot()


@pytest.mark.parametrize("first", ["withdraw", "confirm"])
def test_committed_generation_is_stable(tmp_path, no_timers, first):
    runtime = ready(tmp_path, populated=True).runtime
    consent = permission(runtime)
    origin = runtime.checkpoint.generation
    if first == "confirm":
        runtime.finalize()
    committed = runtime.checkpoint.generation
    assert (origin == committed) == (first == "withdraw")
    consent.withdraw()
    assert runtime.finalize() is None
    assert runtime.checkpoint.generation == committed
    assert runtime.checkpoint.weights.snapshot().as_dict() == committed["weights"]
    assert not runtime.safety_status()["vetoes"]


@pytest.mark.parametrize("operation", ["withdraw", "close", "revoke", "none"])
def test_activation_publication(operation):
    consent = permission()
    mode = consent.resources.mode
    mode.suspend()
    pause = Pause()
    mode.set_before_activation(pause)
    _, client = panel(consent)
    with ThreadPoolExecutor(2) as pool:
        task = pool.submit(client.post, "/api/system/activate")
        try:
            assert pause.entered.wait(3)
            if operation == "withdraw":
                stop = pool.submit(consent.withdraw)
                assert consent.withdrawn.wait(3)
            elif operation == "close":
                mode.begin_close()
            elif operation == "revoke":
                consent.control.revoke()
        finally:
            pause.release.set()
        response = task.result(4)
        if operation == "withdraw":
            stop.result(4)
    allowed = operation in ("revoke", "none")
    assert response.status_code == (200 if allowed else 503)
    assert response.json().get("active", False) is allowed
    assert mode.is_active() is allowed
    with mode.processing() as active:
        assert active is allowed
    if operation != "none":
        assert client.post("/api/system/activate").status_code == 401


def test_busy_control_does_not_delay_release():
    consent = permission()
    mode = consent.resources.mode
    mode.suspend()
    facade, client = panel(consent)
    pause, original = Pause(), facade.activate

    def admitted():
        pause()
        return original()

    with patch.object(facade, "activate", admitted), ThreadPoolExecutor(2) as pool:
        task = pool.submit(client.post, "/api/system/activate")
        assert pause.entered.wait(3)
        with consent.control.lock:
            stop = pool.submit(consent.withdraw)
            try:
                assert consent.withdrawn.wait(3)
                assert not consent.control.valid(client.headers["Authorization"])
            finally:
                pause.release.set()
            assert task.result(3).status_code == 503
            with mode.processing() as active:
                assert not active
        stop.result(3)
    assert not mode.is_active()


def test_concurrent_withdrawals_release_once_before_http_unlock():
    released = Event()
    release = Mock(side_effect=released.set)
    consent = permission(release=release)
    with ThreadPoolExecutor(4) as pool:
        with consent.control.lock:
            tasks = [pool.submit(consent.withdraw) for _ in range(4)]
            assert released.wait(3)
            assert consent.withdrawn.is_set()
            assert not consent.resources.mode.is_active()
        for task in tasks:
            task.result(3)
    release.assert_called_once()


@pytest.mark.parametrize("stage", ["request", "approve", "exchange"])
def test_grants_waiting_for_control_cannot_outlive_engine(stage):
    consent = permission()
    control = consent.control
    control.open_window()
    if stage == "request":
        call = control.request
    else:
        proof = control.request()[1]
        if stage == "approve":
            call = lambda: control.decide(proof["code"], True)
        else:
            assert control.decide(proof["code"], True)
            call = lambda: control.exchange(**proof)
    pause, clock = Pause(), control.clock
    control.clock = lambda: pause() or clock()
    with ThreadPoolExecutor(2) as pool:
        task = pool.submit(call)
        try:
            assert pause.entered.wait(3)
            stop = pool.submit(consent.withdraw)
            assert consent.withdrawn.wait(3)
        finally:
            pause.release.set()
        assert task.result(3) == (False if stage == "approve" else (403, {}))
        stop.result(3)
    assert control.closed


@pytest.mark.parametrize("path", ["/api", "/api/", "/api/unknown", "/api/unknown/subpath"])
@pytest.mark.parametrize("accept", ["text/html", "application/json"])
def test_api_namespace(path, accept):
    app = create_app(Mock())
    headers = {"Accept": accept}
    assert local(app).get(path, headers=headers).status_code == 401
    client = linked(app)
    for request in (client.get, client.post):
        response = request(path, headers=headers)
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}
        assert response.headers["cache-control"] == "no-store"


def test_spa_still_serves_non_api_paths(tmp_path, monkeypatch):
    monkeypatch.setattr("presentation.api.app.FRONTEND_DIR", tmp_path)
    (tmp_path / "index.html").write_text("dashboard")
    (tmp_path / "app.js").write_text("synthetic")
    client = local(create_app(Mock()))
    for url in ["/apiary", "/home"]:
        assert client.get(url, headers={"Accept": "text/html"}).text == "dashboard"
    assert client.get("/app.js").text == "synthetic"
    for url in ["/docs", "/redoc", "/docs/oauth2-redirect", "/openapi.json"]:
        assert client.get(url, headers={"Accept": "text/html"}).status_code == 404


def test_late_camera_and_audio(monkeypatch):
    consent = permission()
    svc = object.__new__(vision.MultimodalVisionService)
    svc.consent, svc.channels, svc._resources = consent, set(), ExitStack()
    svc.process_frame = Mock()
    mic = MicrophoneStream()
    mic.permitted = lambda: consent.allowed("microphone")
    camera = Mock()
    camera.isOpened.side_effect = [True, False]
    camera.read.side_effect = lambda: (consent.withdraw() or True, object())
    monkeypatch.setattr(vision.cv2, "VideoCapture", Mock(return_value=camera))
    monkeypatch.setattr(vision.cv2, "destroyAllWindows", Mock())
    svc.run()
    svc.close()
    camera.read.assert_called_once()
    camera.release.assert_called_once()
    svc.process_frame.assert_not_called()
    mic._callback(b"synthetic", 1, None, None)
    assert mic.audio_queue.empty()
    with pytest.raises(PermissionError):
        mic.start()


def test_failed_persistence_after_withdrawal(env):
    select(env.service)
    released = main.MouseController.return_value.stop_drag

    def withdraw(v, runtime):
        runtime.checkpoint.save = Mock(side_effect=OSError("simulated"))
        env.consent.withdraw()
        assert released.called

    env.interact = withdraw
    assert main.main() == 3
    voice.MicrophoneStream.return_value.stop.assert_called_once()


def test_restore_failure_retains_confirmed_document(tmp_path, no_timers):
    replay = ready(tmp_path, populated=True)
    runtime = replay.runtime
    consent = permission(runtime)
    saved = runtime.checkpoint.generation
    before = runtime._origin[0]
    with patch.object(runtime.checkpoint, "restore_generation", side_effect=RuntimeError("synthetic")):
        consent.withdraw()
        assert runtime.safety_status()["blocked"]
        assert consent.resources.errors
        assert runtime.checkpoint.generation == saved
        assert runtime.q_agent.get_persistence_snapshot() == before
        with replay.mode.processing() as admitted:
            assert not admitted
    runtime.checkpoint.save(runtime.q_agent)
    again = engine(tmp_path, key=runtime.checkpoint.profile_id).runtime
    assert again.checkpoint.generation == saved


def test_engine_shares_one_boundary_on_withdrawal(env):
    select(env.service)

    def withdraw(v, runtime):
        consent = env.consent
        mode = runtime.system_mode_manager
        assert v.consent is consent
        assert mode.boundary is consent.control.boundary is consent.boundary
        assert consent.resources.voice.consent is consent
        consent.withdraw()
        with mode.processing(motion=True, revision=mode.settings_revision) as admitted:
            assert not admitted
        assert not consent.allowed("microphone") and not consent.allowed("camera")

    env.interact = withdraw
    assert main.main() == 0
    main.MouseController.return_value.stop_drag.assert_called_once()


def test_definitive_close_blocks_pending_exchange():
    consent = permission()
    control = consent.control
    control.open_window()
    challenge = control.request()[1]
    assert control.decide(challenge["code"], True)
    consent.resources.mode.begin_close()
    assert control.exchange(**challenge)[0] == 403
    control.open_window()
    assert control.request()[0] == 403
    assert not consent.allowed("camera")
