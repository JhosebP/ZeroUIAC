"""Deterministic DEV-011 vectors. No camera, voices or OS input."""
from itertools import permutations
from math import dist
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from modules.multimodal.fusion_engine import FusionEngine
from modules.vision.head_cursor_mapper import HeadCursorMapper
from modules.vision.limb_cursor_mapper import LimbCursorMapper
from modules.voice.voice_commands import VOICE_ACTION_MAP
from tests.test_multimodal_vision_service import create_service_without_camera


@pytest.mark.parametrize("loss", ["landmarks", "pose"])
def test_neutral_requires_fresh_window_after_tracking_loss(loss):
    service = create_service_without_camera()
    service.calibration = Mock()
    service.calibration.calibrate_neutral.return_value = False
    service.profile.is_calibrated = False
    frame = SimpleNamespace(shape=(720, 1280, 3))
    service.face_tracker.get_landmarks.return_value = object()
    service.head_pose.estimate.return_value = dict(yaw=12, pitch=2, roll=0)
    for _ in range(10):
        service._process_head(frame)
    if loss == "landmarks":
        service.face_tracker.get_landmarks.return_value = None
    else:
        service.head_pose.estimate.return_value = None
    service._process_head(frame)
    service._calibrate_neutral()
    service.calibration.calibrate_neutral.assert_not_called()
    service.face_tracker.get_landmarks.return_value = object()
    fresh = dict(yaw=1, pitch=0, roll=0)
    service.head_pose.estimate.return_value = fresh
    for _ in range(9):
        service._process_head(frame)
    service._calibrate_neutral()
    service.calibration.calibrate_neutral.assert_not_called()
    service._process_head(frame)
    service._calibrate_neutral()
    service.calibration.calibrate_neutral.assert_called_once_with([fresh] * 10)


def test_head_target_vectors_and_stationary_jitter():
    mapper = HeadCursorMapper(smoothing=1)
    vectors = [(12, 0, -20, 0), (-12, 0, 20, 0), (0, 12, 0, 20),
               (0, -12, 0, -20), (45, -45, -30, -30), (-45, 45, 30, 30)]
    errors = [dist(mapper.calculate(y + 4, p - 3, 4, -3), (dx, dy))
              for y, p, dx, dy in vectors]
    assert max(errors) == 0
    mapper = HeadCursorMapper()
    for i in range(300):
        jitter = (i % 41 - 20) / 10
        assert mapper.calculate(jitter, -jitter, 0, 0) == (0, 0)


@pytest.mark.parametrize("width,height", [(1920, 1080), (1280, 720)])
def test_limb_quantization_reset_and_stability(width, height):
    mapper = LimbCursorMapper(margin=0, smoothing=1, min_movement=0)
    for x in range(11):
        for y in range(11):
            target = (x / 10 * (width - 1), y / 10 * (height - 1))
            actual = mapper.calculate(x / 10, y / 10, width, height)
            assert all(0 <= ideal - pixel < 1 for ideal, pixel in zip(target, actual))
    mapper = LimbCursorMapper()
    mapper.calculate(.9, .9, width, height)
    mapper.reset()
    stable = {mapper.calculate(.5, .5, width, height) for _ in range(100)}
    assert stable == {((width - 1) // 2, (height - 1) // 2)}


@pytest.mark.parametrize("side", ["left", "right"])
def test_limb_tracking_loss_and_reacquisition(side, monkeypatch):
    from application.interaction import multimodal_vision_service as vision
    service = create_service_without_camera()
    del service._limb_has_control
    service.profile.selected_limb = side
    service.gesture_detector = Mock()
    service.gesture_detector.detect.return_value = None
    service.hand_tracker = Mock()
    service.mouse = Mock()
    service.mouse.get_virtual_screen_bounds.return_value = (-1920, 0, 1920, 1080)
    service.limb_mapper = LimbCursorMapper()
    service.hand_stable_frames = service.last_hand_seen_time = 0
    service.required_hand_frames = 2
    service.hand_release_delay = .5
    service.hand_smoothing = .5
    service.limb_min_step = 0
    service.last_limb_position = service.smoothed_hand_x = service.smoothed_hand_y = None
    hand = {"landmarks": object(), "score": 1.0}
    service.hand_tracker.get_selected_hand.side_effect = [hand, hand, None, None, hand, hand]
    service.hand_tracker.get_palm_center_position.side_effect = [dict(x=.8, y=.8), dict(x=.5, y=.5)]
    clock = Mock()
    monkeypatch.setattr(vision, "time", clock)
    for now, count in zip([1, 2, 2.25, 2.51, 3, 4], [0, 1, 1, 1, 1, 2]):
        clock.monotonic.return_value = now
        service._process_limb(object())
        assert service.event_bus.publish.call_count == count
        if now == 2.25:
            assert service._limb_has_control()
        if now == 2.51:
            assert not service._limb_has_control()
            assert service.last_limb_position is None
    assert service.last_limb_position == (-961, 539)
    assert all(call.args[1] == side for call in service.hand_tracker.get_selected_hand.call_args_list)


def test_drag_release_priority_and_local_processing_latency():
    engine = FusionEngine()
    stop = InteractionEvent(source=EventSource.VOICE, event_type=EventType.ACTION,
                            action=VOICE_ACTION_MAP["soltar"], confidence=1.0)
    start = InteractionEvent(source=EventSource.VOICE, event_type=EventType.ACTION,
                             action=VOICE_ACTION_MAP["arrastrar"], confidence=1.0)
    gesture = InteractionEvent(source=EventSource.GESTURE, event_type=EventType.ACTION,
                               action=SystemAction.PASTE, confidence=1.0)
    assert stop.action == SystemAction.STOP_DRAG
    batches = list(permutations((start, gesture, stop)))
    durations = []
    for i in range(1260):
        events = batches[i % len(batches)]
        before = perf_counter_ns()
        result = engine.process_events(events, drag_active=True)
        elapsed = perf_counter_ns() - before
        assert result == [stop]
        if i >= 60:
            durations.append(elapsed)
    durations.sort()
    print(f"fusion n=1200 p50_ns={durations[599]} p95_ns={durations[1139]} max_ns={durations[-1]}")
    engine.channel_manager.disable(EventSource.GESTURE)
    assert engine.process_events([gesture]) == []
