"""Controlled launcher return and consecutive synthetic sessions."""
from contextlib import contextmanager
import json
import threading
from unittest.mock import Mock

import pytest

import launcher
import main
from tests.test_native_shutdown import panel, ui
from tests.test_profile_execution import change, env, select, vision, voice

_run_visual = vision.MultimodalVisionService.run


def capture_authorize(monkeypatch):
    base = main.authorize
    consents = []

    @contextmanager
    def authorize(context, visual):
        with base(context, visual) as consent:
            consents.append(consent)
            yield consent

    monkeypatch.setattr(main, "authorize", authorize)
    return consents


def q_session(v, runtime, sessions=None, tokens=None):
    consent = v.consent
    control = consent.control
    session_id, profile_id = control.context
    record = {
        "profile_id": profile_id,
        "session_id": session_id,
        "mode": "unassigned" if profile_id is None else "personalized",
        "channels": sorted(channel.value for channel in v.channels),
        "consent": consent,
        "control": control,
        "runtime": runtime,
        "q_agent": runtime.q_agent,
    }
    control.open_window()
    code, challenge = control.request()
    assert code == 200 and control.decide(challenge["code"], True)
    code, session = control.exchange(**challenge)
    assert code == 200
    record["token"] = session["token"]
    if sessions is not None:
        sessions.append(record)
    if tokens is not None:
        tokens.append((control, record["token"]))
    v.exit_requested = True


def test_consecutive_sessions_a_b_a_are_isolated_and_newly_authorized(env, monkeypatch):
    consents = capture_authorize(monkeypatch)
    select(env.service)
    a = env.service.snapshot().selected_id
    b = select(env.service, ("voice", "limb"))
    change(env.service, "select", a)
    sessions, tokens = [], []
    env.interact = lambda v, r: q_session(v, r, sessions, tokens)

    calls = [0]

    def choose():
        index = calls[0]
        calls[0] += 1
        if index == 0:
            return "engine"
        if index == 1:
            assert env.service.snapshot().selected_id == a
            change(env.service, "select", b)
            return "engine"
        if index == 2:
            assert env.service.snapshot().selected_id == b
            change(env.service, "select", a)
            return "engine"
        return None

    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    assert calls[0] == 4
    assert [s["profile_id"] for s in sessions] == [a, b, a]
    assert [s["mode"] for s in sessions] == ["personalized"] * 3
    assert len({s["session_id"] for s in sessions}) == 3
    assert len({id(s["runtime"]) for s in sessions}) == 3
    assert len({id(s["q_agent"]) for s in sessions}) == 3
    assert len(consents) == 3 and consents == [s["consent"] for s in sessions]
    assert len({id(c) for c in consents}) == 3
    assert len({id(c.control) for c in consents}) == 3
    assert len({id(c.boundary) for c in consents}) == 3
    assert len({token for _, token in tokens}) == 3

    for session in sessions:
        consent = session["consent"]
        assert not consent.allowed("microphone") and not consent.allowed("camera")
        assert consent.control.closed and session["control"].closed
        assert not session["control"].valid("Bearer " + session["token"])
        assert session["control"].session == "revoked"
        resources = consent.resources
        assert resources.closed and not resources.errors
        assert resources.voice.thread is not None and not resources.voice.thread.is_alive()
        assert resources.voice.worker_error is None
        runtime_thread = getattr(resources.runtime, "_thread", None)
        if isinstance(runtime_thread, threading.Thread):
            assert not runtime_thread.is_alive()

    assert len(list((env.paths.profile_root(a) / "sessions").glob("*.json"))) == 2
    assert len(list((env.paths.profile_root(b) / "sessions").glob("*.json"))) == 1
    assert sessions[0]["q_agent"] is not sessions[2]["q_agent"]


def test_consecutive_sessions_same_profile_a_a(env, monkeypatch):
    consents = capture_authorize(monkeypatch)
    select(env.service)
    a = env.service.snapshot().selected_id
    sessions = []
    env.interact = lambda v, r: q_session(v, r, sessions)
    choose = Mock(side_effect=["engine", "engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    assert choose.call_count == 3
    assert [s["profile_id"] for s in sessions] == [a, a]
    assert len({s["session_id"] for s in sessions}) == 2
    assert len(consents) == 2 and consents[0] is not consents[1]
    assert len(list((env.paths.profile_root(a) / "sessions").glob("*.json"))) == 2
    assert sessions[0]["runtime"] is not sessions[1]["runtime"]


def test_launcher_does_not_return_to_menu_on_withdrawal(env, monkeypatch):
    select(env.service)
    env.interact = lambda v, r: v.consent.withdraw()
    choose = Mock(side_effect=["engine", "admin"])
    monkeypatch.setattr(launcher, "choose", choose)
    result = launcher.launch()
    assert result == 0
    assert choose.call_count == 1


def test_launcher_does_not_return_to_menu_on_interrupt(env, monkeypatch):
    select(env.service)

    def interrupt(v, runtime):
        raise KeyboardInterrupt

    env.interact = interrupt
    choose = Mock(side_effect=["engine", "admin"])
    monkeypatch.setattr(launcher, "choose", choose)
    result = launcher.launch()
    assert result == 0
    assert choose.call_count == 1


def test_launcher_does_not_return_to_menu_on_release_failure(env, monkeypatch):
    select(env.service)
    env.interact = lambda v, r: setattr(v, "exit_requested", True)
    voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("synthetic mic release")
    choose = Mock(side_effect=["engine", "admin"])
    monkeypatch.setattr(launcher, "choose", choose)
    result = launcher.launch()
    assert int(result) == 4
    assert choose.call_count == 1
    path = env.paths.root / "profiles" / "motor-state.json"
    assert json.loads(path.read_bytes())["release_pending"] is True


def test_consecutive_engine_sessions_destroy_each_tk_owner(env, panel, monkeypatch):
    panel.expected_runs = 2
    panel.answers = iter([True, True, True, True])
    runs = []
    env.interact = lambda v, runtime: (runs.append(v), setattr(v, "exit_requested", True))
    def next_choice():
        if runs:
            assert not panel.windows[-1].owner.is_alive()
            assert runs[-1].consent.resources.closed
            assert not runs[-1].consent.resources.voice.thread.is_alive()
            assert launcher._context_is_released()
        return "engine" if len(runs) < 2 else None

    choose = Mock(side_effect=next_choice)
    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    assert choose.call_count == 3
    names = [name for name, _ in panel.calls]
    assert names.count("create") == 2 and names.count("destroy") == 2
    creates = [i for i, name in enumerate(names) if name == "create"]
    destroys = [i for i, name in enumerate(names) if name == "destroy"]
    assert creates[0] < destroys[0] < creates[1] < destroys[1]
    assert panel.windows[0] is not panel.windows[1]
    assert len(panel.prompts) == 4
    assert len(runs) == 2 and runs[0] is not runs[1]
    assert all(r.consent.control.closed for r in runs)


def test_launcher_rechecks_selected_profile_on_each_engine(env, monkeypatch):
    select(env.service)
    key = env.service.snapshot().selected_id
    runs = []
    env.interact = lambda v, runtime: (runs.append(v), setattr(v, "exit_requested", True))
    calls = [0]

    def choose():
        calls[0] += 1
        if calls[0] == 1:
            return "engine"
        if calls[0] == 2:
            change(env.service, "set_enabled", key, False)
            assert not env.service.get(key).enabled
            assert env.service.snapshot().selected_id is None
            assert launcher._context_is_released()
            return "engine"
        return None

    monkeypatch.setattr(launcher, "choose", choose)
    result = launcher.launch()
    assert result == 0 and calls[0] == 3
    # Disabling clears selection. The next explicit start uses historical mode.
    assert [v.consent.control.context[1] for v in runs] == [key, None]
    assert runs[0].consent is not runs[1].consent
    assert len(list((env.paths.profile_root(key) / "sessions").glob("*.json"))) == 1


def test_withdrawal_during_panel_teardown_overrides_q(env, monkeypatch):
    select(env.service)
    base = main.authorize

    @contextmanager
    def authorize(context, visual):
        with base(context, visual) as consent:
            yield consent
            consent.withdraw()

    monkeypatch.setattr(main, "authorize", authorize)
    env.interact = lambda v, r: setattr(v, "exit_requested", True)
    choose = Mock(side_effect=["engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    choose.assert_called_once()


def test_persistence_failure_after_q_stops_launcher(env, monkeypatch):
    select(env.service)
    env.interact = lambda v, r: setattr(v, "exit_requested", True)
    monkeypatch.setattr(main, "_persist", Mock(return_value=3))
    choose = Mock(side_effect=["engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 3
    choose.assert_called_once()
    assert launcher._context_is_released()


def test_launcher_does_not_return_to_menu_on_unrecognized_completion(env, monkeypatch):
    select(env.service)
    env.interact = lambda v, r: None
    choose = Mock(side_effect=["engine", "admin"])
    monkeypatch.setattr(launcher, "choose", choose)
    result = launcher.launch()
    assert result == 0
    assert choose.call_count == 1


def test_consecutive_sessions_close_and_allow_local_api_port_reuse(env, monkeypatch):
    select(env.service)
    env.interact = lambda v, r: setattr(v, "exit_requested", True)
    events = []
    state = {"bound": False, "instances": []}

    class FakeServer:
        def __init__(self, app, *, on_error=None):
            self.app = app
            self.on_error = on_error
            self.running = False
            state["instances"].append(self)

        def start(self):
            if state["bound"]:
                raise RuntimeError("port still in use")
            state["bound"] = True
            self.running = True
            events.append("start")
            return True

        def stop(self):
            if self.running:
                state["bound"] = False
                self.running = False
                events.append("stop")

    monkeypatch.setattr(main, "build_local_api", lambda **kwargs: (None, object()))
    monkeypatch.setattr(main, "LocalApiServer", FakeServer)
    choose = Mock(side_effect=["engine", "engine", None])
    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    assert len(state["instances"]) == 2
    assert events == ["start", "stop", "start", "stop"]
    assert all(not instance.running for instance in state["instances"])
