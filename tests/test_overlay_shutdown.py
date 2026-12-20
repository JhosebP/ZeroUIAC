"""OBS-19. Controlled owner loop, no Tk interpreter or native devices."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import launcher
import main
from application.interaction import engine_resources
from infrastructure.persistence.json_repository import StorageBusy
from presentation.overlay import annotation_overlay as overlay
from tests.test_native_shutdown import panel, ui
from tests.test_profile_execution import env, select, voice
from tests.test_safe_release import marker
from tests.test_safe_suspension import SimulatedMouse


@pytest.fixture
def loop(monkeypatch):
    s = SimpleNamespace(ready=threading.Event(), resume=threading.Event(),
                        roots=[], errors=[], scenario="hidden")

    def create(**kwargs):
        window = overlay.AnnotationOverlay(**kwargs)
        s.window = window

        def root_factory():
            root = Mock()
            root.owner = threading.current_thread()
            s.roots.append(root)
            root.after.return_value = "pending"
            root.state.return_value = "withdrawn"
            root.destroy.side_effect = lambda: check_owner(root)
            root.quit.side_effect = lambda: check_owner(root)
            root.after_cancel.side_effect = lambda token: check_owner(root)

            def run():
                try:
                    if s.scenario == "visible":
                        window._sync_commands_panel = lambda: True
                        window._tick()
                        root.deiconify.assert_called_once()
                    s.ready.set()
                    assert window._stop_event.wait(4)
                    if s.scenario == "delayed":
                        assert s.resume.wait(5)
                        root.destroy.side_effect = RuntimeError("late failure")
                    if s.scenario == "pending":
                        return
                    if s.scenario == "callback":
                        root.report_callback_exception(ValueError, None, None)
                    else:
                        root.after.call_args.args[1]()
                    # Model a loop that did not exit on quit. Never block pytest.
                    if not root.destroy.called:
                        s.errors.append("live window without a scheduled callback")
                except BaseException as exc:
                    s.errors.append(repr(exc))
                    raise

            root.mainloop.side_effect = run
            if s.scenario == "partial":
                def fail():
                    s.ready.set()
                    assert window._stop_event.wait(4)
                    raise RuntimeError("partial initialization")
                root.update_idletasks.side_effect = fail
            return root

        monkeypatch.setattr(overlay.tk, "Tk", root_factory)
        return window

    def check_owner(root):
        if root.owner is not threading.current_thread():
            s.errors.append("wrong owner")

    monkeypatch.setattr(overlay, "tk", SimpleNamespace(Tk=None, Canvas=Mock(), TclError=overlay.tk.TclError))
    monkeypatch.setattr(overlay, "ctypes", Mock())
    monkeypatch.setattr(overlay, "pyautogui", Mock())
    monkeypatch.setattr(overlay.AnnotationOverlay, "_make_click_through", lambda self: None)
    monkeypatch.setattr(overlay.AnnotationOverlay, "_get_virtual_screen_bounds", lambda self: (0, 0, 640, 480))
    monkeypatch.setattr(main, "AnnotationOverlay", create)
    s.create = create
    yield s
    assert not s.errors
    for root in s.roots:
        assert not root.owner.is_alive()
        root.destroy.assert_called_once_with()


@pytest.mark.parametrize("scenario", ["hidden", "visible", "pending", "callback", "partial", "immediate"])
def test_owner_shutdown(loop, scenario):
    loop.scenario = scenario
    window = loop.create()
    window.start()
    if scenario != "immediate":
        assert loop.ready.wait(3)
    window.stop()
    window.stop()
    assert window._root is window._thread is window._timer is window._canvas is None
    if scenario == "pending":
        loop.roots[0].after_cancel.assert_called_once_with("pending")
        assert "cancelación del temporizador" in [p for _, p in window._phases]
    if scenario == "hidden":
        phases = [p for _, p in window._phases]
        assert phases[-7:] == ["entrada al callback", "solicitud de quit", "inicio de destroy",
                               "fin de destroy", "retorno de mainloop", "salida de _run",
                               "trabajador terminado"]


@pytest.mark.parametrize("command", ["q", "X", "button", "interrupt"])
def test_engine_shutdown_with_overlay(env, panel, loop, command, monkeypatch):
    mouse = SimulatedMouse()
    monkeypatch.setattr(main, "MouseController", lambda: mouse)

    def interact(v, runtime):
        assert loop.ready.wait(3)
        mouse.start_drag()
        if command == "interrupt":
            raise KeyboardInterrupt
        if command == "q":
            v.exit_requested = True
        else:
            panel.actions.put(command)
            assert panel.destroyed.wait(3)

    env.interact = interact
    result = main.main()
    assert result.reason == {"q": main.EXIT_Q, "interrupt": main.EXIT_INTERRUPT}.get(command, main.EXIT_WITHDRAW)
    assert result.return_to_menu == (command == "q")
    assert not marker(env) and launcher._context_is_released()
    assert not mouse.held and mouse.releases == 1
    voice.MicrophoneStream.return_value.stop.assert_called_once()


def test_late_failure_retains_marker(env, loop, monkeypatch):
    select(env.service)
    loop.scenario = "delayed"
    checks = []
    report = engine_resources._report

    def observe(message, **kwargs):
        if "Esperando al trabajador ZeroUI-Overlay" in message:
            lifecycle = env.service.lifecycle
            for enter in (lifecycle.exclusive_context, lifecycle.stopped):
                with pytest.raises(StorageBusy), enter():
                    pytest.fail("lease lost while overlay was active")
            checks.append((marker(env), launcher._context_is_released(), loop.roots[0].owner.is_alive()))
            loop.resume.set()
        report(message, **kwargs)

    def interact(v, runtime):
        assert loop.ready.wait(3)
        v.exit_requested = True

    env.interact = interact
    monkeypatch.setattr(engine_resources, "_report", observe)
    result = main.main()
    assert checks == [(True, False, True)]
    assert result.reason == main.EXIT_RELEASE_UNKNOWN and not result.return_to_menu
    assert marker(env) and not launcher._context_is_released()
    assert [p for _, p in loop.window._phases][-4:] == [
        "fallo de limpieza", "retorno de mainloop", "salida de _run", "trabajador terminado"]


def test_two_camera_sessions_return_only_after_owner_exits(env, loop, monkeypatch):
    from tests.test_safe_release import engine_with_camera

    select(env.service)
    cv = Mock()
    camera = cv.VideoCapture.return_value
    camera.isOpened.side_effect = [True, False, True, False]
    engine_with_camera(env, monkeypatch, cv)
    choices = iter(["engine", "engine", None])

    def choose():
        for root in loop.roots:
            assert not root.owner.is_alive()
            root.destroy.assert_called_once()
        assert launcher._context_is_released()
        return next(choices)

    monkeypatch.setattr(launcher, "choose", choose)
    assert launcher.launch() == 0
    assert camera.release.call_count == voice.MicrophoneStream.return_value.stop.call_count == 2
    assert len(loop.roots) == 2
    assert loop.roots[0].owner is not loop.roots[1].owner
    assert not marker(env)


def test_stop_does_not_enter_input_barrier(loop):
    manager = Mock()
    manager.processing.side_effect = AssertionError("unexpected admission")
    window = loop.create(system_mode_manager=manager)
    window.start()
    window.stop()
    manager.processing.assert_not_called()


def test_pending_notices_are_spaced(capsys):
    done = Mock()
    done.wait.side_effect = [False, False, True]
    engine_resources.EngineResources()._watch(done)
    assert [call.args for call in done.wait.call_args_list] == [(5,), (60,), (60,)]
    assert capsys.readouterr().out.count("Cierre pendiente") == 2


def test_blocked_callback_reports_once_without_private_values(loop, capsys, monkeypatch):
    from application.interaction.system_mode_manager import SystemModeManager

    loop.scenario = "visible"
    window = loop.create(system_mode_manager=SystemModeManager())
    blocked = threading.Event()

    def private_callback_name(active):
        private_value = "synthetic-sensitive-value"
        blocked.set()
        assert loop.resume.wait(4), private_value

    monkeypatch.setattr(window, "_set_annotations_visible", private_callback_name)
    scope = engine_resources.EngineResources()
    scope.overlay = window
    done = Mock()
    done.wait.side_effect = [False, False, False, True]
    window.start()
    try:
        assert blocked.wait(3)
        window._phase("cierre solicitado")
        window._stop_event.set()
        scope._watch(done)
        out = capsys.readouterr().out
        assert out.count("ZeroUI-Overlay") == 1 and out.count("Cierre pendiente") == 3
        assert "entrada a processing" in out and "cierre solicitado" in out
        assert "_tick_with_state" in out and "private_callback_name" not in out
        assert "synthetic-sensitive-value" not in out
        monkeypatch.setattr(overlay.sys, "_current_frames", Mock(side_effect=RuntimeError))
        assert "cierre solicitado" in window.shutdown_diagnostic()
    finally:
        loop.resume.set()
        window.stop()
    assert "salida de processing" in [p for _, p in window._phases]


def test_history_bounded_and_silent(capsys):
    window = overlay.AnnotationOverlay()
    for _ in range(200):
        window._phase("entrada al callback")
    assert len(window._phases) == 32
    times = [t for t, _ in window._phases]
    assert times == sorted(times)
    assert not capsys.readouterr().out


def test_observer_errors_do_not_prevent_shutdown(loop, capsys):
    window = loop.create()
    window._phases = Mock()
    window._phases.append.side_effect = RuntimeError("private-value")
    window.start()
    scope = engine_resources.EngineResources()
    scope.overlay = window
    window.shutdown_diagnostic = Mock(side_effect=RuntimeError("private-value"))
    window.observe_termination = Mock(side_effect=RuntimeError("private-value"))
    done = Mock()
    done.wait.side_effect = [False, True]
    scope._watch(done)
    scope.close()
    assert not scope.errors and window._thread is None
    assert "private-value" not in capsys.readouterr().out
