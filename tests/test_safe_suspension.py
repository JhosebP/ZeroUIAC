from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from application.facade import ZeroUIApplicationFacade
from application.interaction.action_executor import ActionExecutor
from application.interaction.multimodal_coordinator import MultimodalCoordinator
from application.interaction.system_mode_manager import (
    SystemModeManager,
    UnsafeSystemStateError,
)
from application.interaction.voice_control_service import VoiceControlService
from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.event_bus.event_bus import EventBus
from main import stop_interaction
from modules.multimodal.fusion_engine import FusionEngine
from modules.voice.voice_mode import VoiceModeManager
from presentation.api import app


class SimulatedMouse:
    def __init__(self):
        self.held = False
        self.releases = 0
        self.fail = False

    def start_drag(self):
        self.held = True
        return True

    def stop_drag(self):
        if not self.held:
            return False
        self.releases += 1
        if self.fail:
            raise OSError("simulated failure")
        self.held = False
        return True


@pytest.fixture
def runtime():
    mouse = SimulatedMouse()
    mode = SystemModeManager(release_held_actions=mouse.stop_drag)
    executor = ActionExecutor(mouse, Mock())
    event_bus = EventBus()
    overlay = Mock()
    coordinator = MultimodalCoordinator(
        event_bus, FusionEngine(), executor, mouse,
        overlay_service=overlay, system_mode_manager=mode, fusion_window=60,
    )
    yield mouse, mode, executor, event_bus, overlay, coordinator
    coordinator.stop()


@pytest.mark.parametrize("held", [True, False])
def test_suspension_is_idempotent_and_activation_does_not_restore_drag(runtime, held):
    mouse, mode, executor, *_ = runtime
    if held:
        executor.execute(SystemAction.START_DRAG)
    mode.suspend()
    mode.suspend()
    assert mode.is_suspended() and not mouse.held
    mode.activate()
    assert mode.is_active() and not mouse.held and mouse.releases == int(held)


def test_voice_reports_failed_release_then_accepts_suspend_retry(runtime):
    mouse, mode, executor, bus, overlay, coordinator = runtime
    voice = VoiceControlService(
        bus, Mock(), Mock(), VoiceModeManager(), system_mode_manager=mode,
    )
    recognizer = Mock()
    executor.execute(SystemAction.START_DRAG)

    def say(phrase):
        recognizer.process_audio.return_value = phrase
        assert voice.process_audio(b"", recognizer) == phrase
        coordinator._flush()

    mouse.fail = True
    say("zero ui suspender")
    assert mouse.held and mode.release_pending
    overlay.show_error_feedback.assert_called_once()
    say("zero ui activar")
    assert mode.is_suspended() and mouse.held
    mouse.fail = False
    say("zero ui suspender")
    assert not mouse.held and not mode.release_pending
    say("zero ui activar")
    assert mode.is_active()
    say("zero ui mostrar comandos")
    say("zero ui ocultar comandos")
    overlay.show_commands.assert_called_once()
    overlay.hide_commands.assert_called_once()


def test_api_reports_failure_and_retries_without_restoring_old_drag(runtime, monkeypatch, tmp_path):
    mouse, mode, executor, *_ = runtime
    facade = ZeroUIApplicationFacade(
        system_mode_manager=mode, session_manager=Mock(),
        adaptive_parameters_manager=Mock(), adaptive_channel_weights=Mock(),
        q_learning_agent=Mock(), voice_mode_manager=Mock(),
        zoom_mode_manager=Mock(), commands_presenter=Mock(),
        command_catalog_provider=lambda: {},
    )
    monkeypatch.setattr(app, "FRONTEND_DIR", tmp_path / "absent")
    executor.execute(SystemAction.START_DRAG)
    mouse.fail = True
    with TestClient(app.create_app(facade)) as client:
        error = client.post("/api/system/suspend")
        assert error.status_code == 503 and "liberar" in error.json()["detail"]
        assert "simulated failure" not in error.text
        assert client.post("/api/system/activate").status_code == 503
        assert mode.is_suspended() and mouse.held
        mouse.fail = False
        assert client.post("/api/system/suspend").json() == {
            "success": True, "active": False, "suspended": True,
        }
        assert client.post("/api/system/activate").json()["active"]
        assert not mouse.held


def test_coordinator_discards_drag_queued_before_suspend_resume(runtime):
    mouse, mode, _, bus, _, coordinator = runtime
    bus.publish(InteractionEvent(
        source=EventSource.VOICE, event_type=EventType.ACTION,
        action=SystemAction.START_DRAG,
    ))
    mode.suspend()
    mode.activate()
    coordinator._flush()
    assert not mouse.held


def test_suspend_waits_for_drag_execution_and_then_releases(runtime):
    mouse, mode, _, bus, _, coordinator = runtime
    entered, allow_drag, suspending = Event(), Event(), Event()
    start_drag = mouse.start_drag

    def start_after_signal():
        entered.set()
        assert allow_drag.wait(5)
        return start_drag()

    def suspend():
        suspending.set()
        mode.suspend()

    mouse.start_drag = start_after_signal
    bus.publish(InteractionEvent(
        source=EventSource.VOICE, event_type=EventType.ACTION,
        action=SystemAction.START_DRAG,
    ))
    with ThreadPoolExecutor(max_workers=2) as pool:
        action = pool.submit(coordinator._flush)
        try:
            assert entered.wait(5)
            pause = pool.submit(suspend)
            assert suspending.wait(5)
            assert not pause.done()
        finally:
            allow_drag.set()
        action.result(timeout=5)
        pause.result(timeout=5)
    assert mode.is_suspended() and not mouse.held and mouse.releases == 1


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_close_releases_drag_even_if_a_service_raises(runtime, cleanup_fails):
    mouse, mode, executor, _, _, coordinator = runtime
    executor.execute(SystemAction.START_DRAG)
    voice = Mock()
    if cleanup_fails:
        voice.stop.side_effect = RuntimeError("simulated cleanup error")
        with pytest.raises(RuntimeError, match="simulated cleanup error"):
            stop_interaction(mode, None, voice, coordinator, Mock())
    else:
        assert stop_interaction(mode, None, voice, coordinator, Mock())
    assert not mouse.held and mouse.releases == 1
    with pytest.raises(UnsafeSystemStateError, match="cerrando"):
        mode.activate()


def test_close_reports_unreleased_drag(runtime, capsys):
    mouse, mode, executor, _, _, coordinator = runtime
    executor.execute(SystemAction.START_DRAG)
    mouse.fail = True
    assert not stop_interaction(mode, None, Mock(), coordinator, Mock())
    assert mouse.held and mode.release_pending and mode.is_suspended()
    assert "ERROR DE CIERRE" in capsys.readouterr().out
