"""Synthetic, deterministic replays. No audio devices, desktop or background timer."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import math
from unittest.mock import Mock, patch

import pytest

from application.interaction.multimodal_coordinator import MultimodalCoordinator
from application.interaction.system_mode_manager import SystemModeManager
from application.interaction.voice_control_service import VoiceControlService
from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.event_bus.event_bus import EventBus
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.adaptive_action_applier import AdaptiveActionApplier
from modules.adaptation.adaptive_channel_weights import AdaptiveChannelWeights
from modules.adaptation.adaptive_parameters import AdaptiveParametersManager
from modules.adaptation.adaptive_runtime_controller import AdaptiveRuntimeController
from modules.adaptation.fatigue_estimator import FatigueEstimator
from modules.adaptation.interaction_outcome_tracker import InteractionOutcomeTracker
from modules.adaptation.session_manager import SessionManager
from modules.adaptation.signal_window import SignalWindow
from modules.multimodal.fusion_engine import FusionEngine
from modules.voice.recognizer import VoiceRecognizer
from modules.voice.voice_mode import VoiceModeManager
from tests.test_profile_execution import env, main, select


class Replay:
    def __init__(self, channels=("voice", "head", "limb")):
        self.now = 0.
        self.tracker = InteractionOutcomeTracker()
        self.session = SessionManager(clock=self.clock, outcome_tracker=self.tracker, channels=channels)
        self.mode = SystemModeManager(self.clock, on_transition=self.session.observe_mode)
        self.bus = EventBus()
        self.executor = Mock()
        self.executor.execute.return_value = True
        self.mouse = Mock()
        self.mouse.move_relative.return_value = True
        self.coordinator = MultimodalCoordinator(
            self.bus, FusionEngine(), self.executor, self.mouse, session_manager=self.session,
            interaction_outcome_tracker=self.tracker, system_mode_manager=self.mode, channels=channels,
        )
        self.voice = VoiceControlService(
            self.bus, Mock(), Mock(), VoiceModeManager(), system_mode_manager=self.mode,
            observe=self.session.observe,
        )
        self.asr = object.__new__(VoiceRecognizer)
        self.asr.confidence_threshold = .8
        self.asr.recognizer = Mock()
        self.session.start_session()
        self.runtime = AdaptiveRuntimeController(
            self.session, AdaptiveActionApplier(AdaptiveParametersManager(), AdaptiveChannelWeights()),
            clock=self.clock, min_user_events=5, system_mode_manager=self.mode,
            review=lambda before, after: "acceptable",
            available=lambda: (*channels, "gesture"),
            interaction_outcome_tracker=self.tracker,
        )
        self.coordinator.fusion_engine.priority_resolver.channel_weights = (
            self.runtime.action_applier.channel_weights)
        self.runtime.q_agent.choose_action = Mock(return_value=AdaptiveAction.NO_CHANGE)
        self.runtime.step()

    def clock(self):
        return self.now

    def flush(self):
        self.coordinator._pending_events = [
            replace(e, timestamp=self.now) for e in self.coordinator._pending_events
        ]
        self.coordinator._flush()

    def say(self, text="copiar", confidence=.95):
        self.asr.recognizer.AcceptWaveform.return_value = text is not None
        self.asr.recognizer.Result.return_value = json.dumps(
            {"text": text, "result": [{"conf": confidence}]}
        )
        self.voice.process_audio(b"synthetic", self.asr)
        self.flush()

    def event(self, event):
        self.bus.publish(event)
        self.flush()

    def move(self, dx):
        self.event(InteractionEvent(EventSource.HEAD, EventType.CURSOR_MOVE,
                                    payload={"mode": "relative", "dx": dx, "dy": 0}))

    def window(self, failed=False, errors=False):
        deadline = self.now + 30
        if self.now == 0:
            self.now = 25
        else:
            self.now += .125  # Inside the open left endpoint of the new window.
        self.executor.execute.return_value = not failed
        for _ in range(5):
            if errors:
                self.event(InteractionEvent(EventSource.VOICE, EventType.STATUS, payload={
                    "level": "error", "message": "synthetic", "reason": "action_not_available",
                }))
            else:
                self.say()
            self.now += 1
        self.now = deadline
        return self.runtime.step()


@pytest.fixture(autouse=True)
def no_timer():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


def replay(n):
    r = Replay(("voice",) if n in (13, 14) else ("voice", "head", "limb"))
    reward = None
    if n in (1, 3, 17):
        assert r.window().reward is None
        reward = r.window(failed=n == 3, errors=n == 17).reward
    elif n == 2:
        r.say()
    elif n == 4:
        r.say("hoy hace sol")
    elif n == 5:
        for _ in range(12):
            r.say(None)
    elif n in (6, 7):
        r.say("zero ui suspender")
        r.say("copiar")
        if n == 7:
            r.say("zero ui activar")
            r.say("copiar")
    elif n == 8:
        r.now = 600
    elif n == 9:
        r.say()
        r.move(1)
    elif n == 10:
        r.move(2)
        r.move(-2)
    elif n in (11, 12):
        r.say("arrastrar")
        r.move(1)
        r.executor.execute.return_value = n == 11
        r.say("soltar")
        r.tracker.finalize_pending_drag()
    elif n == 13:
        r.move(2)
        r.event(InteractionEvent(EventSource.GESTURE, EventType.ACTION, SystemAction.COPY))
    elif n == 14:
        r.say()
        r.now = 1
        r.say()
    elif n == 15:
        r.move(3)
        assert r.runtime.step(force=True) is None
    elif n == 16:
        r.now = 3600
        r.say()
    elif n == 18:
        r.move(1)
        r.move(1e300)
    elif n == 19:
        r.say()
        r.now = 2
        r.say("zero ui suspender")
        r.now = 3602
        r.say("zero ui activar")
        r.now = 3603
        r.say()
        assert r.runtime.step(force=True) is None
    elif n == 20:
        r.window()
        previous = r.session.session_id
        r.session.end_session()
        r = Replay()
        assert r.session.session_id != previous
    else:
        raise AssertionError(n)
    s = r.session.signal_snapshot()
    m = r.session.get_snapshot()["metrics"]
    o = r.tracker.snapshot()
    f = s["fatigue"]
    json.dumps([m, o], allow_nan=False)
    return dict(events=m["total_events"], actions=m["action_events"], voice_errors=m["voice_error_events"],
                failures=o["action_failures"], switches=m["user_channel_switches"],
                corrections=o["correction_events"], drag_ok=o["drag_successes"], drag_fail=o["drag_failures"],
                samples=m["movement_samples"], intervals=m["action_interval_samples"],
                active=s["active_seconds"], paused=s["suspended_seconds"], recent=s["recent"],
                score=f.score, level=f.level, available=f.available_components, reward=reward,
                ignored=s["ignored_commands"], totals=s["totals"])


EXPECTED = [
    dict(events=10, reward=1, failures=0),
    dict(actions=1, failures=0),
    dict(actions=10, failures=5, reward=-1),
    dict(events=0, voice_errors=0),
    dict(actions=0, events=0),
    dict(events=0),
    dict(actions=1),
    dict(events=0, score=None),
    dict(switches=1, failures=0),
    dict(corrections=1, failures=0),
    dict(drag_ok=1, drag_fail=0),
    dict(drag_fail=1, failures=1),
    dict(events=0),
    dict(actions=2, samples=0),
    dict(samples=1, reward=None),
    dict(score=.25, failures=0),
    dict(voice_errors=5, reward=-2.2),
    dict(samples=1, events=2),
    dict(active=3, paused=3600, intervals=0, score=0),
    dict(events=0, recent={}, score=None),
]


@pytest.mark.parametrize("scenario", range(1, 21))
def test_replay(scenario):
    result = replay(scenario)
    for key, value in EXPECTED[scenario-1].items():
        assert result[key] == value
    if scenario == 4:
        assert result["totals"]["voice_unknown"] == 1
    if scenario == 5:
        assert result["totals"]["voice_partial"] == 12
    if scenario in (14, 15):
        assert "movement" not in result["available"]


def test_suspension_ignores_confidence_and_partial_results(capsys):
    r = Replay()
    r.say("zero ui suspender")
    for text in ("copiar", "frase", None):
        r.say(text)
    assert "confianza" not in capsys.readouterr().out.lower()
    assert r.mode.is_suspended()
    assert r.session.signal_snapshot()["ignored_commands"] == 1
    r.say("zero ui activar")
    assert r.mode.is_active()
    r.say(confidence=.1)
    assert r.session.signal_snapshot()["recent"]["voice_low_confidence"] == 1
    assert not r.executor.execute.called


def test_disabled_channels_and_failed_movements_do_not_supply_activity():
    r = Replay(("voice",))
    r.move(1)
    r.mouse.move_relative.assert_not_called()
    r = Replay()
    r.mouse.move_relative.return_value = False
    for _ in range(5):
        r.move(3)
    assert r.runtime.step(force=True) is None
    assert r.session.signal_snapshot()["recent"]["cursor_failed"] == 5
    assert r.tracker.snapshot()["cursor_samples"] == 0


def test_window_cutoff_concurrency_and_capacity():
    r = Replay()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(r.session.observe, ["action_failed"] * (SignalWindow.LIMIT + 1)))
    s = r.session.signal_snapshot()
    assert s["truncated"] and s["action_failure_rate"] is None
    assert s["totals"]["action_failed"] == SignalWindow.LIMIT + 1
    r.now = 30
    assert not r.session.signal_snapshot()["recent"]
    r.say()
    assert r.session.signal_snapshot()["action_failure_rate"] == 0
    r.now = 61
    s = r.session.signal_snapshot()
    assert s["idle_seconds"] == 31 and not s["recent"]
    assert s["action_failure_rate"] is None


def test_reactivation_breaks_direction_and_cadence():
    r = Replay()
    r.move(4)
    r.say()
    r.mode.suspend()
    r.now = 7200
    r.mode.activate()
    r.move(-4)
    r.say()
    assert r.tracker.snapshot()["correction_events"] == 0
    assert r.session.get_snapshot()["metrics"]["action_interval_samples"] == 0
    assert r.session.signal_snapshot()["active_seconds"] == 0


def test_same_manager_restart_resets_observations():
    r = Replay()
    r.say()
    r.session.end_session()
    r.session.start_session()
    assert not r.session.signal_snapshot()["totals"]
    assert r.tracker.snapshot()["action_attempts"] == 0


def test_failed_stop_and_orphan_stop_do_not_duplicate_drags():
    r = Replay()
    r.say("arrastrar")
    r.executor.execute.return_value = False
    r.say("soltar")
    r.say("soltar")
    r.tracker.finalize_pending_drag()
    assert r.tracker.snapshot()["drag_attempts"] == r.tracker.snapshot()["drag_failures"] == 1


def test_fatigue_extreme_input():
    f = FatigueEstimator().estimate({"duration_seconds": 1e300,
        "movement_samples": 2, "average_movement_magnitude": 1e-300,
        "movement_variability": 1e300, "user_channel_switches": 10**400})
    assert math.isfinite(f.score) and 0 <= f.score <= 1


def test_signal_isolation_in_actual_profile_contexts(env):
    seen = []

    def inspect(v, r):
        s = r.session_manager
        assert s.signal_snapshot()["recent"] == {}
        assert s.signal_snapshot()["totals"] == {}
        assert s.signal_snapshot()["outcome_samples"]["actions"] == 0
        seen.append(s.session_id)
        s.observe("action_failed")
        r.interaction_outcome_tracker.record_action_result(SystemAction.COPY, False)

    env.interact = inspect
    first = select(env.service)
    assert main.main() == 0
    assert select(env.service) != first
    assert main.main() == 0
    assert len(set(seen)) == 2


def test_fusion_loser_does_not_create_an_outcome():
    r = Replay()
    for source in (EventSource.GESTURE, EventSource.VOICE):
        r.bus.publish(InteractionEvent(source, EventType.ACTION, SystemAction.COPY))
    r.flush()
    view = r.session.signal_snapshot()
    assert view["recent"]["discarded"] == 1
    assert view["outcomes"]["action_attempts"] == 1
    assert r.session.get_snapshot()["metrics"]["action_events"] == 1


@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), -1, 1.1])
def test_invalid_confidence_is_not_a_command(confidence):
    r = Replay()
    r.say(confidence=confidence)
    assert r.session.signal_snapshot()["recent"]["voice_invalid_result"] == 1
    assert not r.executor.execute.called


def test_session_schema_and_suspension_exposure():
    r = Replay()
    r.say()
    r.now = 10
    r.mode.suspend()
    r.now = 7210
    summary = r.session.end_session()
    assert summary["metrics"]["duration_seconds"] == 7210
    assert summary["metrics"]["active_seconds"] == 10
    assert summary["metrics"]["suspended_seconds"] == 7200
    assert "idle_seconds" not in summary["metrics"]
    assert summary["fatigue"]["components"]["duration"] == 0
    assert summary["fatigue"]["score"] == 0


def test_technical_exception_is_a_single_failed_attempt():
    r = Replay()
    r.executor.execute.side_effect = RuntimeError("synthetic")
    r.say()
    s = r.session.signal_snapshot()
    assert s["recent"]["action_failed"] == s["outcomes"]["action_attempts"] == 1
    assert s["action_failure_rate"] == 1
    assert r.session.get_snapshot()["metrics"]["voice_error_events"] == 0


def test_uncertain_zoom_has_no_positive_outcome():
    r = Replay()
    r.coordinator.zoom_service = Mock()
    r.coordinator.zoom_service.zoom_in.return_value = False
    r.say("acercar")
    s = r.session.signal_snapshot()
    assert s["recent"]["zoom_unconfirmed"] == 1
    assert s["action_failure_rate"] is None and not s["has_activity"]


def test_absolute_jump_does_not_bridge_suspension():
    r = Replay()
    for x in (2, 200):
        r.event(InteractionEvent(EventSource.LIMB, EventType.CURSOR_MOVE,
                                 payload={"mode": "absolute", "x": x, "y": 0}))
        r.mode.suspend()
        r.mode.activate()
    assert r.session.get_snapshot()["metrics"]["movement_samples"] == 0
    assert r.tracker.snapshot()["cursor_samples"] == 0


@pytest.mark.parametrize("score,level", [(0.34999,"low"), (.35,"medium"), (.64999,"medium"), (.65,"high")])
def test_classification_before_rounding(score, level):
    assert FatigueEstimator()._classify(score) == level


@pytest.mark.parametrize("confidence", [None, "0.99", True, -1, 1.1, math.nan, math.inf])
def test_invalid_word_confidence(confidence):
    r = Replay()
    r.say(confidence=confidence)
    assert r.asr.last_status == r.asr.STATUS_INVALID_RESULT
    r.executor.execute.assert_not_called()
    assert not r.session.signal_snapshot()["has_activity"]


def test_minimum_recent_activity_expires():
    r = Replay()
    r.window()
    assert r.session.signal_snapshot()["has_minimum_activity"]
    r.now += 30
    assert not r.session.signal_snapshot()["has_minimum_activity"]
