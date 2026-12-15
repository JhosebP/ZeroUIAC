"""ZERO-DEV-008: synthetic observations and publication boundaries."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.profile_learning import ProfileLearning
from modules.adaptation.session_persistence import SessionPersistence
from tests.test_adaptive_signals import Replay


@pytest.fixture(autouse=True)
def simulated_timer():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


def personal(root):
    r = Replay()
    a = r.runtime
    r.parameters = a.action_applier.parameters_manager
    store = ProfileLearning(StoragePaths(root), uuid4(), r.parameters,
                            a.action_applier.channel_weights)
    store.load(a.q_agent)
    a.checkpoint = store
    a.q_agent.choose_action.return_value = AdaptiveAction.INCREASE_HEAD_SENSITIVITY
    return r


@pytest.fixture
def pending(tmp_path):
    r = personal(tmp_path)
    r.initial = r.runtime.checkpoint.generation
    assert r.window().changed
    assert r.parameters.snapshot().head_sensitivity_factor == 1.05
    return r


def unchanged(r):
    a = r.runtime
    assert a._pending_id is None
    assert a.q_agent.epsilon == .1
    assert not a.q_agent.get_q_table_snapshot()
    assert a.q_agent.choose_action.call_count == 1
    assert a.checkpoint.generation == r.initial
    assert r.parameters.snapshot().head_sensitivity_factor == 1


def copies(r, count=5):
    for _ in range(count):
        r.say()
        r.now += 1


@pytest.mark.parametrize("count, spacing", [(5, 0), (100, .1), (1100, 0)])
def test_motor_activity_is_not_discrete_evidence(pending, count, spacing):
    r = pending
    r.now = 31
    for _ in range(count):
        r.move(1)
        r.now += spacing
    r.now = 60
    v = r.session.signal_snapshot()
    assert not v["eligible"] and v["opportunities"] == 0
    assert v["truncated"] == (count == 1100)
    if count < 1100:
        assert v["motor_episodes"] == 1
    assert r.runtime.step() is None
    unchanged(r)
    if count == 1100:
        assert sum(v["recent"].values()) == 4096
        r.now = 61
        assert not r.session.signal_snapshot()["truncated"]
        copies(r)
        r.now = 90
        assert r.runtime.step().changed


@pytest.mark.parametrize("source", ["gesture", "head"])
def test_gestures_alone_can_supply_discrete_results(source):
    from application.interaction.multimodal_vision_service import (
        GestureDetector, MultimodalVisionService,
    )

    r = Replay()
    vision = object.__new__(MultimodalVisionService)
    vision.event_bus = r.bus
    overlay = r.coordinator.overlay_service = Mock(is_active=False, MODE_DRAW="draw")
    overlay.mode = "draw"
    overlay.toggle_draw.side_effect = lambda: setattr(overlay, "is_active", not overlay.is_active)
    zoom = r.coordinator.zoom_service = Mock(current_zoom=1.25)
    zoom.zoom_in.return_value = True
    for start in (1, 31):
        for i in range(5):
            r.now = start + i
            if source == "gesture":
                vision._publish_gesture(GestureDetector.GESTURE_DRAW, .95)
            else:
                vision._publish_head_zoom(SystemAction.ZOOM_IN)
            r.flush()
        r.now = start + 29
        result = r.runtime.step()
    # The 26 s gap crosses publication. Only cumulative fatigue retains it.
    assert result.fatigue_score == .0593
    assert result.reward == .941
    stage = "overlay_applied" if source == "gesture" else "zoom_applied"
    assert r.session.signal_snapshot()["by_source"][source][stage] == 5
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995)
    assert r.runtime.finalize() is None
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995)


@pytest.mark.parametrize("n, end", [(0, 60), (4, 60), (5, 3600)])
def test_no_recent_evidence(pending, n, end):
    r = pending
    r.now = 31
    copies(r, n)
    r.now = end
    assert r.runtime.step() is None
    unchanged(r)


@pytest.mark.parametrize("paused", [True, False])
def test_close_preserves_generation(pending, paused):
    r = pending
    if paused:
        r.mode.suspend()
    assert r.runtime.finalize() is None
    unchanged(r)
    r.runtime.checkpoint.save(r.runtime.q_agent)


def test_restore_precedes_first_readmitted_event(pending):
    r = pending
    r.mode.suspend()
    r.mode.activate()
    unchanged(r)
    r.move(1)
    assert r.session.signal_snapshot()["recent"]["cursor_accepted"] == 1


def test_restore_error_blocks_reactivation(pending):
    r = pending
    r.mode.suspend()
    with patch.object(r.runtime.checkpoint, "restore_generation", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            r.mode.activate()
        assert r.mode.is_suspended()
    r.mode.activate()
    unchanged(r)


@pytest.mark.parametrize("stage", [
    "cursor_failed", "cursor_unconfirmed", "overlay_failed", "zoom_unconfirmed",
    "result_unconfirmed", "not_executed", "feedback_failed", "measurement_failed",
])
def test_missing_technical_result_cannot_grant_success(pending, stage):
    r = pending
    r.now = 31
    if stage.startswith("cursor"):
        r.mouse.move_relative.return_value = False if stage == "cursor_failed" else None
        for _ in range(5):
            r.move(1)
    elif stage == "overlay_failed":
        r.coordinator.overlay_service = Mock()
        r.coordinator.overlay_service.toggle_draw.side_effect = RuntimeError("draw")
        r.event(InteractionEvent(EventSource.VOICE, EventType.ACTION, SystemAction.DRAW))
    elif stage == "zoom_unconfirmed":
        r.coordinator.zoom_service = Mock()
        r.coordinator.zoom_service.zoom_in.return_value = False
        r.say("acercar")
    elif stage == "result_unconfirmed":
        r.executor.execute.return_value = None
        r.say()
        r.executor.execute.return_value = True
    elif stage == "feedback_failed":
        r.coordinator.audio_feedback_service = Mock()
        r.coordinator.audio_feedback_service.play_success.side_effect = RuntimeError("audio")
        r.say()
        r.coordinator.audio_feedback_service = None
    elif stage == "measurement_failed":
        with patch.object(r.tracker, "record_action_result", side_effect=RuntimeError):
            r.say()
    else:
        r.event(InteractionEvent(EventSource.GESTURE, EventType.ACTION, SystemAction.ERASER_ON))
    copies(r)
    r.now = 60
    v = r.session.signal_snapshot()
    assert v["recent"][stage] == (5 if stage.startswith("cursor") else 1)
    assert v["technical_gap"] and not v["eligible"]
    assert r.runtime.step() is None
    unchanged(r)


@pytest.mark.parametrize("fusion", [True, False])
def test_concurrent_publication_and_generation(fusion):
    r = Replay()
    copies(r, 4)
    old = r.session.signal_snapshot()
    entered, release = Event(), Event()
    if fusion:
        for src in (EventSource.GESTURE, EventSource.VOICE):
            r.bus.publish(InteractionEvent(src, EventType.ACTION, SystemAction.COPY))
        target, method = r.coordinator.fusion_engine, "process_events"
    else:
        target, method = r.tracker, "record_action_result"
    original = getattr(target, method)

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    with patch.object(target, method, delayed), ThreadPoolExecutor(1) as pool:
        work = pool.submit(r.coordinator._flush if fusion else r.say)
        try:
            assert entered.wait(3)
            v = r.session.signal_snapshot()
            assert v["pending_operations"] and not v["eligible"]
            if fusion:
                r.mode.suspend()
                r.mode.activate()
            else:
                assert v["recent"]["action_ok"] == 5
                assert v["outcome_samples"]["actions"] == 4
        finally:
            release.set()
        work.result()
    v = r.session.signal_snapshot()
    assert not v["pending_operations"]
    assert v["capture_id"] > old["capture_id"]
    if fusion:
        assert v["recent"] == {} and v["generation"] == 2
        assert old["segment_id"] != v["segment_id"]
        assert r.executor.execute.call_count == 4
    else:
        assert v["eligible"] and v["outcome_samples"]["actions"] == 5


def test_fatigue_coverage_roundtrip(tmp_path):
    store = SessionPersistence(base_directory=tmp_path)
    for count in (0, 1):
        r = Replay(("voice",))
        if count:
            r.say()
        summary = r.session.end_session()
        store.save(summary)
        f = store.load(summary["session_id"])["fatigue"]
        assert f["components"] == ({"voice_error": 0} if count else {})
        assert f["score"] == (0 if count else None)


def test_historical_zeros_are_not_reinterpreted(tmp_path):
    summary = Replay().session.end_session()
    summary["fatigue"] = dict(score=0, level="low", components=dict.fromkeys(
        ("voice_error", "duration", "action_interval", "movement", "switching"), 0))
    store = SessionPersistence(base_directory=tmp_path)
    store.save(summary)
    assert store.load(summary["session_id"])["fatigue"] == summary["fatigue"]


def test_profile_evidence_isolation(tmp_path):
    a, b = personal(tmp_path), personal(tmp_path)
    a.window()
    assert a.session.signal_snapshot()["eligible"]
    v = b.session.signal_snapshot()
    assert not v["eligible"] and v["opportunities"] == 0
    assert v["session_id"] != a.session.session_id
    assert a.runtime.checkpoint.profile_id != b.runtime.checkpoint.profile_id


def test_open_drag_is_not_a_completed_result(pending):
    r = pending
    r.now = 31
    copies(r)
    r.say("arrastrar")
    assert r.session.signal_snapshot()["pending_operations"]
    assert r.runtime.finalize() is None
    unchanged(r)


def test_left_boundary_cannot_recycle_results(pending):
    r = pending
    copies(r)
    r.now = 60
    assert r.session.signal_snapshot()["opportunities"] == 4
    assert r.runtime.step() is None
    unchanged(r)


def test_late_worker_cannot_use_unrelated_fresh_commands(pending):
    r = pending
    r.now = 3595
    copies(r)
    assert r.session.signal_snapshot()["eligible"]
    assert r.runtime.step() is None
    unchanged(r)


def test_queued_operation_blocks_confirmation(pending):
    r = pending
    r.now = 31
    copies(r)
    r.bus.publish(InteractionEvent(EventSource.VOICE, EventType.ACTION, SystemAction.COPY))
    assert r.session.signal_snapshot()["pending_operations"] == 1
    assert r.runtime.finalize() is None
    unchanged(r)


def test_technical_failure_already_in_reward_is_evaluated_once(pending):
    r = pending
    result = r.window(failed=True)
    assert result.reward == -1 and result.action_failure_rate == 1
    confirmed = r.runtime.checkpoint.generation
    assert confirmed["learning"]["epsilon"] == pytest.approx(.0995)
    assert r.runtime.finalize() is None
    assert r.runtime.checkpoint.generation == confirmed
    assert r.parameters.snapshot().head_sensitivity_factor == 1.05


@pytest.mark.parametrize("action", [SystemAction.DRAW, SystemAction.ERASE, SystemAction.ERASER_ON])
def test_overlay_requires_confirmed_state(action):
    r = Replay()
    overlay = r.coordinator.overlay_service = Mock(is_active=False)
    r.event(InteractionEvent(EventSource.VOICE, EventType.ACTION, action))
    v = r.session.signal_snapshot()
    assert v["technical_gap"] and v["recent"]["result_unconfirmed"] == 1
    assert not v["has_activity"]

    def apply_mode():
        overlay.is_active = True
        overlay.mode = overlay.MODE_DRAW if action == SystemAction.DRAW else overlay.MODE_ERASE

    overlay.toggle_draw.side_effect = overlay.toggle_erase.side_effect = apply_mode
    r.event(InteractionEvent(EventSource.VOICE, EventType.ACTION, action))
    assert r.session.signal_snapshot()["recent"]["overlay_applied"] == 1


def test_continuous_motion_does_not_start_an_adjustment():
    r = Replay()
    for _ in range(5):
        r.move(2)
    r.now = 30
    assert r.runtime.step() is None
    r.runtime.q_agent.choose_action.assert_not_called()
    assert r.runtime.q_agent.epsilon == .1
