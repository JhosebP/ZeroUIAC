"""Evidence failures and configuration boundaries with no hardware or live timers."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest

from application.interaction.multimodal_vision_service import MultimodalVisionService
from domain.commands.system_actions import SystemAction as S
from domain.events.event_types import EventSource as E, EventType as T
from domain.events.interaction_event import InteractionEvent
from modules.adaptation.adaptive_safety import automatic_review
from tests.test_adaptive_safety import A, engine, no_timers, restored, second
from tests.test_automatic_policy import active


def discarded(r):
    view = r.runtime._session_snapshot()["evidence"]
    assert not view["eligible"] and view["technical_gap"]
    assert view["pending_operations"] == 0
    assert r.runtime.finalize() is None
    restored(r)
    assert not r.runtime.safety_status()["vetoes"]


@pytest.mark.parametrize("stage", [None, "result_unconfirmed", "action_failed", "action_ok"])
def test_observation_loss(tmp_path, stage):
    r = active(tmp_path)
    r.now = 31
    original = r.session.observe

    def broken(name, *args):
        if name == stage:
            raise RuntimeError("measurement")
        original(name, *args)

    with patch.object(r.session, "observe", side_effect=broken):
        r.executor.execute.return_value = {"action_failed": False, "action_ok": True}.get(stage)
        r.say()
    count = r.executor.execute.call_count
    second(r)
    assert r.executor.execute.call_count == count + 5
    discarded(r)


def test_double_failure_is_scoped(tmp_path):
    r = active(tmp_path)
    with patch.object(r.session, "observe", side_effect=ValueError), patch.object(
            r.session, "invalidate_evidence", side_effect=RuntimeError):
        r.say()
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "invalidation_failed"
    discarded(r)
    assert r.session.signal_snapshot()["technical_gap"]
    r.mode.suspend()
    r.mode.activate()
    assert not r.session.signal_snapshot()["technical_gap"]
    r.runtime.step()
    assert r.window().changed
    assert r.window().reward is not None


@pytest.mark.parametrize("change", ["segment", "period"])
def test_late_failure(tmp_path, change):
    r = active(tmp_path)
    token = r.session.evidence_token()
    if change == "segment":
        r.mode.suspend()
        r.mode.activate()
    else:
        second(r)
        assert r.runtime.step().changed
    r.session.fail_evidence(token, "late")
    r.session.parameter_used(token, "voice", None)
    assert r.session.signal_snapshot()["gap_reason"] != "late"
    assert not r.session._signals.last_invalid


def test_fusion_error(tmp_path):
    r = active(tmp_path)
    r.now = 31
    with patch.object(r.coordinator.fusion_engine, "process_events", side_effect=ValueError("fusion")):
        with pytest.raises(ValueError, match="fusion"):
            r.say()
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "fusion_failed"
    discarded(r)


def test_partial_batch(tmp_path):
    r = active(tmp_path)
    r.now = 31
    for source in (E.HEAD, E.VOICE):
        r.bus.publish(InteractionEvent(source, T.ACTION, S.COPY))
    original = r.coordinator._execute_event

    def broken(event):
        original(event)
        raise RuntimeError("after execution")

    with patch.object(r.coordinator.fusion_engine, "process_events", side_effect=lambda items: items), \
            patch.object(r.coordinator, "_execute_event", side_effect=broken):
        r.flush()
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "partial_batch"
    discarded(r)


def test_gap_precedes_cleanup_and_evaluation(tmp_path):
    r = active(tmp_path)
    second(r)
    entered, release = Event(), Event()
    original = r.coordinator._finish_tickets

    def wait(tickets):
        entered.set()
        assert release.wait(4)
        original(tickets)

    with ThreadPoolExecutor(1) as pool, patch.object(r.coordinator, "_finish_tickets", wait), \
            patch.object(r.coordinator.fusion_engine, "process_events", side_effect=ValueError):
        task = pool.submit(r.say)
        try:
            assert entered.wait(3)
            view = r.session.signal_snapshot()
            assert view["pending_operations"] and view["technical_gap"]
            assert r.runtime.finalize() is None
        finally:
            release.set()
        with pytest.raises(ValueError):
            task.result()
    assert not r.session.signal_snapshot()["pending_operations"]
    restored(r)


def test_ordinary_conflict(tmp_path):
    r = active(tmp_path)
    for _ in range(5):
        r.now += 1
        for priority in (0, 1):
            r.bus.publish(InteractionEvent(E.VOICE, T.ACTION, S.COPY, priority=priority))
        r.flush()
    assert r.session.signal_snapshot()["recent"]["discarded"] == 5
    assert r.runtime.finalize() == 1


@pytest.mark.parametrize("bad", ["none", "all", "intermittent", "wrong", "unused", "nan"])
def test_weight_use(tmp_path, bad):
    r = active(tmp_path)
    resolver = r.coordinator.fusion_engine.priority_resolver
    weights = resolver.channel_weights
    if bad == "unused":
        r.coordinator.fusion_engine.process_events = lambda events: events
    values = {"none": [1.05] * 5, "all": [RuntimeError] * 5,
              "intermittent": [1.05, ValueError, 1.05, 1.05, 1.05],
              "wrong": [1.] * 5, "unused": [], "nan": [float("nan")] * 5}
    with patch.object(weights, "get_weight", side_effect=values[bad]):
        second(r)
    assert weights.snapshot().voice == 1.05
    if bad == "none":
        assert r.runtime.finalize() == 1
    else:
        discarded(r)


@pytest.mark.parametrize("source", [E.HEAD, E.LIMB, E.GESTURE])
def test_other_weight_failures(tmp_path, source):
    r = engine(tmp_path, channels=("head", "limb", "voice"))
    r.runtime._review = automatic_review
    assert r.window().changed
    r.now = 31
    with patch.object(r.runtime.checkpoint.weights, "get_weight", side_effect=ValueError):
        r.event(InteractionEvent(source, T.ACTION, S.COPY))
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "neutral_fallback"
    discarded(r)


def movement(root, source):
    r = engine(root, channels=("head", "limb", "voice"))
    r.runtime._review = automatic_review
    r.runtime.q_agent.choose_action.return_value = (
        A.INCREASE_HEAD_SENSITIVITY if source == E.HEAD else A.INCREASE_LIMB_SENSITIVITY)
    r.now = 25
    r.session.observe("cursor_accepted", source.value)
    for _ in range(5):
        r.say()
        r.now += 1
    assert r.runtime.step().changed
    v = object.__new__(MultimodalVisionService)
    v.system_mode_manager, v.event_bus = r.mode, r.bus
    v.adaptive_parameters_manager = r.runtime.checkpoint.parameters
    v.face_tracker, v.head_pose, v.head_mapper = Mock(), Mock(), Mock()
    v.head_pose.estimate.return_value = dict(yaw=2, pitch=1)
    v.pose_history, v.range_calibration = [], False
    v.profile, v.head_zoom_detector = Mock(is_calibrated=True), Mock(is_active=False)
    v.zoom_mode_manager = Mock()
    v.zoom_mode_manager.is_enabled.return_value = False
    v._limb_has_control = lambda: False
    v.mouse = r.mouse
    v.mouse.get_virtual_screen_bounds.return_value = (0, 0, 500, 500)
    v.mouse.move_to.return_value = True
    v.hand_tracker, v.gesture_detector, v.limb_mapper = Mock(), Mock(), Mock()
    v.hand_tracker.get_selected_hand.return_value = dict(score=.9, landmarks=[])
    v.hand_tracker.get_palm_center_position.return_value = dict(x=.1, y=.2)
    v.gesture_detector.detect.return_value = None
    v.hand_stable_frames, v.required_hand_frames = 0, 1
    v.smoothed_hand_x = v.smoothed_hand_y = v.last_limb_position = None
    v.hand_smoothing, v.limb_min_step = .5, 0
    return r, v


def publish(r, v, source, end):
    def calculate(*args, sensitivity_factor):
        r.now = end
        return sensitivity_factor, 0

    getattr(v, source.value + "_mapper").calculate.side_effect = calculate
    with patch("application.interaction.multimodal_vision_service.InteractionEvent",
               side_effect=lambda **kw: InteractionEvent(**kw, timestamp=r.now)):
        getattr(v, "_process_" + source.value)(Mock(shape=(10, 10, 3)))


visual = pytest.mark.parametrize("source", [E.HEAD, E.LIMB])


@visual
@pytest.mark.parametrize("start,end,expected", [
    (60, 60, 1.05), (61, 61, 1.05), (62, 62, 1.), (60, 62, None)])
def test_visual_deadline(tmp_path, source, start, end, expected):
    r, v = movement(tmp_path, source)
    r.now = start
    publish(r, v, source, end)
    revision = r.coordinator._pending_events[0].payload["adaptive_revision"]
    r.coordinator._flush()
    mouse = r.mouse.move_relative if source == E.HEAD else r.mouse.move_to
    if expected is None:
        mouse.assert_not_called()
        assert revision != r.mode.settings_revision
        assert r.mode._motion_after == end
        restored(r)
    else:
        mouse.assert_called_once_with(expected, 0)


@visual
@pytest.mark.parametrize("failure", [False, True])
def test_factor_consumption(tmp_path, source, failure):
    r, v = movement(tmp_path, source)
    r.now = 31
    if failure:
        v.adaptive_parameters_manager = Mock()
        v.adaptive_parameters_manager.snapshot.side_effect = ValueError
    publish(r, v, source, 31)
    r.coordinator._flush()
    second(r)
    if failure:
        discarded(r)
    else:
        assert r.runtime.finalize() is not None


@visual
def test_no_factor_opportunity(tmp_path, source):
    r, _ = movement(tmp_path, source)
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "consumption_unverified"
    discarded(r)


@visual
@pytest.mark.parametrize("cause", ["disable", "pause", "fusion"])
def test_stale_revision(tmp_path, source, cause):
    r, v = movement(tmp_path, source)
    r.now = 31
    publish(r, v, source, 31)
    if cause == "disable":
        r.runtime.set_adaptation_enabled(False)
    elif cause == "pause":
        r.mode.suspend()
        r.mode.activate()
    else:
        original = r.coordinator.fusion_engine.process_events

        def change(events):
            r.runtime.set_adaptation_enabled(False)
            return original(events)

        r.coordinator.fusion_engine.process_events = change
    r.coordinator._flush()
    r.mouse.move_relative.assert_not_called()
    r.mouse.move_to.assert_not_called()
    restored(r)


def test_drag_and_release(tmp_path):
    r = active(tmp_path)
    r.now = 31
    r.say("arrastrar")
    assert r.tracker.snapshot()["drag_active"]
    release = r.mode._release_held_actions = Mock()
    r.now = 62
    r.say("zero ui suspender")
    assert r.mode.is_suspended()
    release.assert_called_once()
    r.say("zero ui activar")
    assert r.mode.is_active()
    restored(r)


def test_invalid_after_confirm_restart_and_isolation(tmp_path):
    r = active(tmp_path)
    second(r)
    a = r.runtime
    assert a.step().changed
    origin = a.q_agent.get_persistence_snapshot()
    assert origin[0]
    with patch.object(a.checkpoint.weights, "get_weight", side_effect=ValueError):
        r.window()
    assert a.q_agent.get_persistence_snapshot() == origin
    a.checkpoint.save(a.q_agent)
    restored(engine(tmp_path))
    again = engine(tmp_path, key=a.checkpoint.profile_id)
    assert again.runtime.q_agent.get_persistence_snapshot() == origin
    assert again.runtime.checkpoint.weights.snapshot().voice == 1.05


def test_positive_diagnostic_and_populated_table(tmp_path):
    r = active(tmp_path)
    second(r)
    a = r.runtime
    assert a.step().changed
    origin = a.q_agent.get_persistence_snapshot()
    with patch.object(a.reward_calculator, "calculate", return_value=.75):
        r.window(failed=True)
    assert a.safety_status()["history"][-1]["diagnostic_reward"] == .75
    assert a.q_agent.get_persistence_snapshot() == origin


def test_concurrent_single_confirmation(tmp_path):
    r = active(tmp_path)
    second(r)
    assert r.session.get_adaptive_snapshot()["reward_period"]["interval_samples"] == 4
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: r.runtime.finalize(), range(2)))
    assert results.count(1.) == results.count(None) == 1
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995)


def test_late_fusion_error_cannot_poison_resume(tmp_path):
    r = active(tmp_path)

    def late(events):
        r.mode.suspend()
        r.mode.activate()
        raise RuntimeError("old batch")

    with patch.object(r.coordinator.fusion_engine, "process_events", side_effect=late):
        with pytest.raises(RuntimeError, match="old batch"):
            r.say()
    snapshot = r.session.signal_snapshot()
    assert not snapshot["technical_gap"] and not snapshot["pending_operations"]
    restored(r)


def test_mixed_motion_revisions(tmp_path):
    r, v = movement(tmp_path, E.HEAD)
    r.now = 31
    publish(r, v, E.HEAD, r.now)
    r.runtime.set_adaptation_enabled(False)
    publish(r, v, E.HEAD, r.now)
    assert len(r.coordinator._pending_events) == 2
    r.coordinator._flush()
    r.mouse.move_relative.assert_called_once_with(1., 0)


def test_verified_executor_exception_remains_a_failure(tmp_path):
    r = active(tmp_path)
    r.now = 31
    with patch.object(r.executor, "execute", side_effect=ValueError):
        r.say()
    second(r)
    evidence = r.runtime._session_snapshot()["evidence"]
    assert evidence["groups"]["voice/copy"] == {"attempts": 6, "failures": 1}
    assert not evidence["technical_gap"]
    r.runtime.finalize()
    restored(r)


def test_silent_invalidation_failure(tmp_path):
    r = active(tmp_path)
    with patch.object(r.session, "observe", side_effect=ValueError), patch.object(
            r.session, "invalidate_evidence", return_value=None):
        r.executor.execute.return_value = None
        r.say()
    second(r)
    assert r.session.signal_snapshot()["gap_reason"] == "invalidation_unconfirmed"
    discarded(r)
