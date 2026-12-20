"""D02: deterministic observations without devices or real profiles."""
from unittest.mock import patch
from uuid import uuid4

import pytest

from infrastructure.persistence.json_repository import InvalidDocument
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.session_persistence import SessionPersistence, validate_session
from tests.test_adaptive_signals import Replay
from tests.test_dashboard_history import detail, run
from tests.test_profile_execution import env, main, select


@pytest.fixture(autouse=True)
def no_timer():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


@pytest.mark.parametrize("changes,end,active,idle", [
    ([], 80667.8, 80667.8, 80667.8),
    ([(5, True), (3605, False)], 3610, 10, 5),
    ([(2, True), (3, True), (7, False), (8, False), (9, True), (12, False)], 15, 7, 3),
    ([(5, True)], 3605, 5, None),
])
def test_times_roundtrip(tmp_path, changes, end, active, idle):
    r = Replay()
    for r.now, paused in changes:
        r.session.observe_mode(paused)
    r.now = end
    live = r.session.get_snapshot()["metrics"]
    summary = r.session.end_session()
    store = SessionPersistence(base_directory=tmp_path)
    store.save(summary)
    m = store.load(summary["session_id"])["metrics"]
    assert m == live
    assert m["duration_seconds"] == end
    assert m["active_seconds"] == active
    assert m["suspended_seconds"] == end - active
    assert m.get("idle_seconds") == idle
    assert summary["fatigue"]["score"] is None


@pytest.mark.parametrize("key,value", [
    ("duration_seconds", -1), ("active_seconds", -1), ("active_seconds", 4),
    ("active_seconds", True), ("suspended_seconds", -1), ("suspended_seconds", None),
    ("idle_seconds", 6), ("idle_seconds", float("inf")), ("idle_seconds", -1),
])
def test_invalid_timing(key, value):
    r = Replay()
    r.now = 5
    doc = r.session.end_session()
    doc["metrics"][key] = value
    with pytest.raises(InvalidDocument):
        validate_session(doc)

@pytest.mark.parametrize("channel", ["voice", "head", "limb"])
def test_single_channel_and_prolonged_idle(channel):
    from domain.events.event_types import EventSource, EventType
    from domain.events.interaction_event import InteractionEvent

    r = Replay((channel,))
    for r.now in (1, 3):
        if channel == "voice":
            r.say()
        else:
            r.session.record_event(InteractionEvent(
                EventSource(channel), EventType.CURSOR_MOVE,
                payload={"mode": "relative", "dx": 2, "dy": 0}, timestamp=r.now))
    r.now = 80667.8
    summary = r.session.end_session()
    assert summary["metrics"]["idle_seconds"] == r.now - 3
    f = summary["fatigue"]
    assert f["coverage"] == "partial"
    assert f["components"]["duration"] == 1
    assert "switching" not in f["components"]
    assert ("voice_error" if channel == "voice" else "movement") in f["components"]


@pytest.mark.parametrize("count,expected", [(0, "unavailable"), (1, "partial"), (4, "full")])
def test_coverage_by_profile(tmp_path, count, expected):
    from presentation.api.dashboard import live_fatigue

    paths = StoragePaths(tmp_path)
    client, store = run(paths, uuid4())
    other, _ = run(paths, uuid4())
    r = Replay()
    store.tracker = r.tracker
    for r.now in range(1, count + 1):
        if r.now <= 2:
            r.say()
        else:
            r.move(r.now)
    r.now = 10
    live = live_fatigue(r.session.signal_snapshot())
    doc = r.session.end_session()
    store.save(doc)
    key = doc["session_id"]
    result = detail(client, key).json()
    assert result["fatigue"] == doc["fatigue"] == live.model_dump()
    assert live.coverage == expected
    assert result["active_seconds"] == 10 and result["suspended_seconds"] == 0
    assert result["idle_seconds"] == 10 - count
    assert detail(other, key).status_code == 404
    doc["fatigue"]["coverage"] = "partial" if count != 1 else "full"
    with pytest.raises(InvalidDocument):
        validate_session(doc)


def test_extreme_fatigue_inputs_saturate_without_reweighting():
    from modules.adaptation.fatigue_estimator import FatigueEstimator

    metrics = dict(duration_seconds=3600, voice_error_rate=1, source_counts={"voice": 1000},
                   average_action_interval_seconds=100, action_interval_samples=2,
                   movement_samples=2, average_movement_magnitude=1, movement_variability=2,
                   user_channel_switches=500, total_events=2000)
    assert FatigueEstimator().estimate(metrics).score == 1
    assert FatigueEstimator().estimate(dict(total_events=1, duration_seconds=80667.8)).score == .25

def test_closing_discard_visible_without_another_step(tmp_path, capsys):
    from main import print_final_decisions
    from tests.test_adaptive_safety import pending

    r = pending(tmp_path)
    before = r.runtime.q_agent.get_persistence_snapshot()
    r.runtime.set_adaptation_enabled(False)
    safety = r.runtime.safety_status()
    assert safety["provisional"] is None
    assert r.runtime.q_agent.get_persistence_snapshot() == before
    print_final_decisions(safety)
    output = capsys.readouterr().out
    assert "Descartes restaurados: 1" in output and "INCREASE_VOICE_WEIGHT" in output
    assert safety["profile"] not in output


def test_bounded_decisions(capsys):
    from main import print_final_decisions
    from modules.adaptation.adaptive_safety import SafetyJournal

    journal = SafetyJournal("private")
    journal.record("discarded", "old", restored=True)
    for _ in range(63):
        journal.record("waiting", "private")
    journal.record("restore_error", "private", restored=False, action="private")
    print_final_decisions(journal.snapshot())
    output = capsys.readouterr().out
    assert "máximo 64" in output and "Descartes restaurados: 0" in output
    assert "Fallos de restauración: 1" in output and "private" not in output

def test_observer_exception_does_not_block_saving(env):
    key = select(env.service)
    with patch.object(main, "print_final_decisions", side_effect=RuntimeError) as observer:
        assert main.main() == 0
        observer.assert_called_once()
    assert len(list((env.paths.profile_root(key) / "sessions").glob("*.json"))) == 1


def test_equivalent_learning_with_legacy_and_extended_metrics(tmp_path):
    from modules.adaptation.session_manager import SessionManager
    from tests.test_reward_period import begin, commands, evaluate

    def replay():
        r = begin(tmp_path, start=1)
        commands(r, 31)
        context, reward, value, state = evaluate(r)
        decisions = [(e["status"], e["reason"]) for e in r.runtime.safety_status()["history"]]
        return (r.first.state_key, context, reward, value, state,
                r.runtime.q_agent.get_persistence_snapshot(), decisions)

    with patch.object(SessionManager, "_timed_metrics", lambda s: s._metrics.snapshot()):
        legacy = replay()
    assert replay() == legacy
    assert legacy[1].fatigue_level == .0593 and legacy[2] == .941
    assert legacy[3] == pytest.approx(.1882)
