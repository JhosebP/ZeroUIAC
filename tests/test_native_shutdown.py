"""Owner-thread shutdown with Tcl only or simulated windows and devices."""
import gc
import json
import threading
import tkinter as tk
import weakref
from types import SimpleNamespace
from queue import Empty, Queue
from tkinter import messagebox, ttk
from unittest.mock import Mock

import pytest

from application.security.control import Control
from domain.models.calibration_profile import CalibrationProfile
from infrastructure.persistence.configuration_repository import ConfigurationRepository
from modules.adaptation.q_learning_agent import QLearningAgent
from modules.adaptation.q_learning_persistence import QLearningPersistence
from presentation import native_privacy as privacy
from presentation.overlay import annotation_overlay as overlay
from tests.test_profile_execution import Action, env, main, select, train, vision, voice
from tests.test_safe_suspension import SimulatedMouse


def noop(*args, **kwargs):
    pass


class Widget:
    def __init__(self, parent, **kwargs):
        self.master = parent
        self.tk = parent.tk
        if "command" in kwargs:
            parent.buttons.append(kwargs["command"])

    pack = bind = configure = focus_set = noop


def test_tcl_released_without_cyclic_gc(monkeypatch):
    # Real interpreter and timer registry. No Tk window or display.
    roots, timers = [], []

    class TclWindow(tk.Tk):
        def __init__(self):
            super().__init__(useTk=False)
            roots.append(weakref.ref(self))
            self.buttons = []

        def destroy(self):
            timers.append(len(self.tk.call("after", "info")))
            self.buttons.clear()
            tk.Misc.destroy(self)

        title = withdraw = deiconify = protocol = mainloop = noop

    monkeypatch.setattr(tk, "Tk", TclWindow)
    monkeypatch.setattr(ttk, "Button", Widget)
    monkeypatch.setattr(ttk, "Label", Widget)
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(3):
            privacy._panel(Control("test"), threading.Event(), threading.Event())
            assert roots[-1]() is None
        assert timers == [0, 0, 0]
    finally:
        if enabled:
            gc.enable()


def test_initial_consent_shown_before_dialog_once_on_owner_thread(monkeypatch):
    from application.security.consent import Consent

    calls, owner = [], []
    stop = threading.Event()

    class Root:
        def __init__(self):
            self.buttons = []
            self.tk = object()
            self.record("create")

        def record(self, name, *args):
            calls.append((name, threading.get_ident(), args))

        def state(self, *args):
            self.record("state", *args)
            return "normal"

        def withdraw(self):
            self.record("withdraw")

        def deiconify(self):
            self.record("deiconify")

        def lift(self):
            self.record("lift")

        def protocol(self, *args):
            self.record("protocol", *args)

        def after(self, ms, callback):
            self.record("after", ms)
            return "timer"

        def after_cancel(self, timer):
            self.record("cancel", timer)

        def mainloop(self):
            self.record("mainloop")
            stop.set()

        def destroy(self):
            self.record("destroy")
            self.buttons.clear()

        def focus_force(self):
            self.record("focus_force")

        def attributes(self, *args):
            self.record("attributes", *args)
            return 0

        title = noop
        configure = noop
        update_idletasks = noop

    def ask(title, message, **kwargs):
        calls.append(("ask", threading.get_ident(), (title, message, kwargs)))
        return True

    monkeypatch.setattr(tk, "Tk", Root)
    monkeypatch.setattr(ttk, "Label", Widget)
    monkeypatch.setattr(ttk, "Button", Widget)
    monkeypatch.setattr(messagebox, "askyesno", ask)
    consent = Consent(SimpleNamespace(session_id="synthetic", profile_id=None), True)

    worker = threading.Thread(target=privacy._panel,
                              args=(consent.control, stop, threading.Event(), consent),
                              name="Privacidad-test")
    worker.start()
    owner.append(threading.get_ident())
    worker.join(4)
    assert not worker.is_alive()

    threads = {ident for _, ident, _ in calls}
    assert threads == {worker.ident} and worker.ident not in owner
    names = [name for name, _, _ in calls]
    assert names[0] == "create" and names.count("withdraw") == 1
    assert names.index("withdraw") < names.index("deiconify") < names.index("lift")
    assert names.index("lift") < names.index("ask")
    assert names.count("deiconify") == 1 and names.count("lift") == 1
    assert names.count("ask") == 2
    assert names.count("destroy") == 1 and names[-1] == "destroy"
    asks = [args for name, _, args in calls if name == "ask"]
    assert all(kwargs["default"] == "no" for _, _, kwargs in asks)
    assert {title for title, _, _ in asks} == {"Permiso para esta ejecución"}
    assert "focus_force" not in names
    assert [args for name, _, args in calls if name == "attributes"] == [
        ("-topmost",), ("-topmost", True), ("-topmost", 0)] * 2
    assert all(isinstance(kwargs["parent"], Root) for _, _, kwargs in asks)


@pytest.mark.parametrize("answer", [True, False, None, tk.TclError("dialog")])
@pytest.mark.parametrize("initial", [0, 1])
def test_modal_permission_restores_owner(monkeypatch, answer, initial):
    state = [initial]
    root = Mock()
    owner = threading.current_thread()

    def attributes(option, *value):
        assert threading.current_thread() is owner and option == "-topmost"
        if value:
            state.append(value[0])
        return state[-1]

    def ask(title, message, **kwargs):
        assert kwargs == {"parent": root, "default": "no"}
        assert state[-1] and threading.current_thread() is owner
        if isinstance(answer, Exception):
            raise answer
        return answer

    root.attributes.side_effect = attributes
    monkeypatch.setattr(messagebox, "askyesno", ask)
    if isinstance(answer, Exception):
        with pytest.raises(tk.TclError):
            privacy._ask_permission(root, "test", "test")
    else:
        assert privacy._ask_permission(root, "test", "test") is (answer is True)
    assert state == ([1] if initial else [0, True, 0])
    root.focus_force.assert_not_called()


def test_initial_consent_dialog_exception_destroys_owner(monkeypatch):
    from application.security.consent import Consent

    calls, errors = [], []
    stop = threading.Event()

    class Root:
        def __init__(self):
            self.buttons = []
            self.tk = object()
            calls.append(("create", threading.get_ident()))

        def state(self):
            return "normal"

        def deiconify(self):
            calls.append(("deiconify", threading.get_ident()))

        def lift(self):
            calls.append(("lift", threading.get_ident()))

        def destroy(self):
            calls.append(("destroy", threading.get_ident()))
            self.buttons.clear()

        title = withdraw = protocol = noop
        update_idletasks = noop

        def after(self, ms, callback):
            raise AssertionError("no timer before consent")

        mainloop = after

    def ask(*args, **kwargs):
        calls.append(("ask", threading.get_ident()))
        raise RuntimeError("synthetic consent failure")

    monkeypatch.setattr(tk, "Tk", Root)
    monkeypatch.setattr(ttk, "Label", Widget)
    monkeypatch.setattr(ttk, "Button", Widget)
    monkeypatch.setattr(messagebox, "askyesno", ask)
    consent = Consent(SimpleNamespace(session_id="synthetic", profile_id=None), True)

    def run():
        try:
            privacy._panel(consent.control, stop, threading.Event(), consent)
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=run, name="Privacidad-test")
    worker.start()
    worker.join(4)
    assert not worker.is_alive()
    assert len(errors) == 1 and "synthetic consent failure" in str(errors[0])
    names = [name for name, _ in calls]
    assert names.index("deiconify") < names.index("lift") < names.index("ask")
    assert names.count("destroy") == 1 and names[-1] == "destroy"
    assert len({ident for _, ident in calls}) == 1
    assert consent.withdrawn.is_set() and consent.control.closed


def test_failure_during_initial_consent_blocks_startup(env, ui, monkeypatch):
    monkeypatch.setattr(main, "authorize", privacy.authorize)

    def ask(*args, **kwargs):
        raise RuntimeError("synthetic consent failure")

    monkeypatch.setattr(messagebox, "askyesno", ask)
    assert main.main() == 1
    assert ui.destroyed.is_set()
    assert not ui.prompts


@pytest.fixture
def ui(monkeypatch):
    state = SimpleNamespace(calls=[], actions=Queue(), destroyed=threading.Event(),
                            answers=iter([True, True]), prompts=[], fail_destroy=False,
                            expected_runs=1, windows=[])

    class Window:
        def __init__(self):
            self.owner = threading.current_thread()
            state.windows.append(self)
            self.tk = object()
            self.buttons = []
            self.running = True
            self.callback = None
            self.record("create")

        def record(self, name):
            state.calls.append((name, threading.get_ident()))
            assert threading.current_thread() is self.owner

        def protocol(self, name, callback):
            assert name == "WM_DELETE_WINDOW"
            self.close = callback

        def after(self, ms, callback):
            assert self.callback is None
            self.record("after")
            self.callback = callback
            return "timer"

        def after_cancel(self, timer):
            assert timer == "timer" and self.callback
            self.record("cancel")
            self.callback = None

        def mainloop(self):
            while self.running:
                try:
                    action = state.actions.get(timeout=.01)
                except Empty:
                    action = "tick"
                if action == "tick":
                    callback, self.callback = self.callback, None
                    callback()
                elif action == "button":
                    self.buttons[-1]()
                elif action == "X":
                    self.close()
                elif action == "error":
                    self.report_callback_exception(ValueError, None, None)
                else:
                    raise AssertionError(action)

        def quit(self):
            self.record("quit")
            self.running = False

        def destroy(self):
            self.record("destroy")
            assert self.callback is None
            self.buttons.clear()
            self.close = None
            state.destroyed.set()
            if state.fail_destroy:
                raise tk.TclError("synthetic")

        title = withdraw = deiconify = lift = overrideredirect = attributes = noop
        geometry = configure = update_idletasks = noop

    def ask(title, message, **kwargs):
        assert kwargs["parent"].owner is threading.current_thread()
        state.prompts.append(message)
        return next(state.answers)

    monkeypatch.setattr(messagebox, "askyesno", ask)
    monkeypatch.setattr(tk, "Tk", Window)
    monkeypatch.setattr(ttk, "Label", Widget)
    monkeypatch.setattr(ttk, "Button", Widget)
    yield state
    assert [name for name, _ in state.calls].count("destroy") == state.expected_runs
    assert state.calls[-1][0] == "destroy"
    owners = {window.owner for window in state.windows}
    assert len(owners) == len(state.windows) == state.expected_runs
    assert {ident for _, ident in state.calls} == {owner.ident for owner in owners}
    assert all(not owner.is_alive() for owner in owners)


@pytest.fixture
def panel(env, ui, monkeypatch):
    monkeypatch.setattr(main, "authorize", privacy.authorize)
    select(env.service)
    return ui


@pytest.mark.parametrize("commands", [(), ("suspender",), ("suspender", "activar")])
def test_interrupt_in_engine(env, panel, commands, monkeypatch, capsys):
    mouse = SimulatedMouse()
    monkeypatch.setattr(main, "MouseController", lambda: mouse)

    def interact(v, runtime):
        mouse.start_drag()
        for word in commands:
            phrase = "zero ui " + word
            recognizer = Mock()
            recognizer.process_audio.return_value = phrase
            res = v.consent.resources
            assert res.voice.process_audio(b"", recognizer) == phrase
            res.coordinator._flush()
            assert res.mode.is_suspended() == (word == "suspender")
        assert not panel.destroyed.is_set()
        raise KeyboardInterrupt

    env.interact = interact
    assert main.main() == 0
    assert panel.destroyed.is_set()
    assert not mouse.held and mouse.releases == 1
    voice.MicrophoneStream.return_value.stop.assert_called_once()
    output = capsys.readouterr().out
    assert "Interrupción solicitada" in output and "ZeroUI-AC finalizado." in output


@pytest.mark.parametrize("action", ["X", "button"])
def test_panel_exit_cancels_provisional(env, panel, action):
    def interact(v, runtime):
        train(runtime, Action.INCREASE_VOICE_WEIGHT)
        assert runtime.checkpoint.weights.snapshot().voice == 1.05
        panel.actions.put(action)
        assert panel.destroyed.wait(3)
        assert v.consent.withdrawn.is_set() and v.consent.control.closed
        v.consent.withdraw()
        assert runtime.checkpoint.weights.snapshot().voice == 1

    env.interact = interact
    assert main.main() == 0
    assert "cancel" in [name for name, _ in panel.calls]
    data = json.loads(next(env.paths.root.rglob("learning.json")).read_bytes())
    assert data["learning"]["epsilon"] == .1 and data["weights"]["voice"] == 1


@pytest.mark.parametrize("answers", [(False,), (True, False)])
def test_permission_refused(env, panel, answers):
    panel.answers = iter(answers)
    assert main.main() == 1
    assert len(panel.prompts) == len(answers)
    voice.MicrophoneStream.assert_not_called()
    vision.FaceTracker.assert_not_called()


@pytest.mark.parametrize("active", [False, True])
def test_web_state_closed(ui, active):
    control = Control("synthetic")
    with privacy.native_panel(control):
        control.open_window()
        code, request = control.request()
        assert code == 200
        if active:
            assert control.decide(request["code"], True)
            code, session = control.exchange(**request)
            assert code == 200
            header = "Bearer " + session["token"]
            assert control.valid(header)
    assert control.closed and control.exchange(**request)[0] == 403
    if active:
        assert not control.valid(header)


def test_second_interrupt_while_waiting_for_panel(ui, monkeypatch):
    # Only the owner's final signal gets interrupted, never Tk itself.
    finished = threading.Event()
    events = iter([threading.Event(), threading.Event(), threading.Event(), finished])
    monkeypatch.setattr(privacy, "Event", lambda: next(events))
    original_wait = finished.wait
    interrupted = threading.Event()

    def wait(timeout):
        if not interrupted.is_set():
            interrupted.set()
            raise KeyboardInterrupt
        return original_wait(timeout)

    monkeypatch.setattr(finished, "wait", wait)
    original_panel = privacy._panel

    def delay_return(*args):
        original_panel(*args)
        assert interrupted.wait(3)

    monkeypatch.setattr(privacy, "_panel", delay_return)
    with privacy.native_panel(Control("test")):
        pass
    assert interrupted.is_set() and finished.is_set() and ui.destroyed.is_set()


def test_partial_startup(env, panel):
    main.AnnotationOverlay.return_value.start.side_effect = RuntimeError("synthetic")
    assert main.main() == 1
    assert panel.destroyed.is_set()
    main.AnnotationOverlay.return_value.stop.assert_called_once()


def test_error_during_destroy_not_reported_as_success(env, panel, capsys):
    panel.fail_destroy = True
    assert main.main() != 0
    assert "ZeroUI-AC finalizado." not in capsys.readouterr().out


def test_callback_error_exits_owner(ui):
    control = Control("test")
    with pytest.raises(RuntimeError, match="panel"):
        with privacy.native_panel(control):
            ui.actions.put("error")
            assert ui.destroyed.wait(3)
    assert control.closed


@pytest.mark.parametrize("outcome", ["normal", "partial", "destroy_error"])
def test_overlay_cleanup(ui, monkeypatch, outcome):
    window = overlay.AnnotationOverlay()
    monkeypatch.setattr(overlay, "ctypes", Mock())
    monkeypatch.setattr(window, "_get_virtual_screen_bounds", lambda: (0, 0, 640, 480))
    monkeypatch.setattr(window, "_make_click_through", noop)
    ui.fail_destroy = outcome == "destroy_error"
    if outcome == "partial":
        def fail(*args, **kwargs):
            raise tk.TclError("synthetic")
        monkeypatch.setattr(tk, "Canvas", fail)
    else:
        monkeypatch.setattr(tk, "Canvas", Widget)
    window.start()
    if ui.fail_destroy:
        with pytest.raises(RuntimeError, match="sin confirmar"):
            window.stop()
    else:
        window.stop()
        window.stop()
    assert ui.destroyed.is_set()
    assert window._root is window._canvas is window._thread is None


_run_visual = vision.MultimodalVisionService.run


def test_q_in_visual_loop(env, panel, monkeypatch):
    cv = Mock()
    cv.VideoCapture.return_value.read.return_value = True, object()
    cv.VideoCapture.return_value.isOpened.side_effect = [True, False]
    cv.waitKey.return_value = ord("q")

    def interact(v, runtime):
        with monkeypatch.context() as local:
            local.setattr(vision, "cv2", cv)
            local.setattr(v, "process_frame", noop)
            _run_visual(v)

    env.interact = interact
    assert main.main() == 0
    cv.waitKey.assert_called_once()
    cv.VideoCapture.return_value.release.assert_called_once()
    cv.destroyAllWindows.assert_called_once()


def test_temporary_storage_preserves_legacy_guard(env, tmp_path):
    legacy = [tmp_path / "config/user_calibration.json", tmp_path / "data/adaptation/q_learning.json"]
    for path in legacy:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"synthetic sentinel")
    assert main.main(unassigned=True) == 1
    ConfigurationRepository().save(CalibrationProfile())
    assert main.main(unassigned=True) == 1
    voice.MicrophoneStream.assert_not_called()
    QLearningPersistence().save(QLearningAgent())
    assert main.main(unassigned=True) == 0
    assert list(env.paths.sessions.glob("*.json"))
    assert all(p.read_bytes() == b"synthetic sentinel" for p in legacy)
