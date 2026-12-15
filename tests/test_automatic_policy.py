"""Authorized comparisons, session restrictions and engine composition."""
from unittest.mock import Mock, patch

import pytest

from application.interaction.system_mode_manager import UnsafeSystemStateError
from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from modules.adaptation.adaptive_actions import AdaptiveAction as A
from modules.adaptation.adaptive_safety import Verdict, automatic_review
from tests.test_adaptive_safety import VOICE, engine, no_timers, restored, second
from tests.test_profile_execution import env, events, main, select


def view(n, failures, start=0, other=None):
    groups = {"voice/copy": {"attempts": n, "failures": failures}}
    if other is not None:
        groups["voice/paste"] = {"attempts": 5, "failures": other}
    return dict(session="s", profile="p", channels=["voice"], observed=("voice",),
                signal_version="008.3", generation=0, sequence=start + 30, since=start,
                window_start=start, window_end=start + 30, eligible=True, expired=False,
                suspended=False, truncated=False, pending_operations=0, technical_gap=False,
                opportunities=n + (5 if other is not None else 0), groups=groups)


@pytest.mark.parametrize("n,f,m,g,expected", [
    (5, 0, 5, 0, Verdict.ACCEPT),
    (5, 0, 5, 1, Verdict.DISCARD),
    (5, 0, 5, 2, Verdict.DETERIORATION),
    (5, 1, 5, 2, Verdict.DETERIORATION),
    (10, 3, 10, 6, Verdict.DETERIORATION),
    (10, 3, 10, 5, Verdict.DISCARD),
    (5, 0, 10, 2, Verdict.DETERIORATION),
    (5, 0, 11, 2, Verdict.DISCARD),
    (4, 0, 5, 0, Verdict.DISCARD),
    (5, 0, 4, 0, Verdict.DISCARD),
    (5, 1, 10, 2, Verdict.ACCEPT),
    (5, 1, 10, 1, Verdict.ACCEPT),
    (5, 0, 5, 6, Verdict.DISCARD),
])
def test_rates(n, f, m, g, expected):
    assert automatic_review(view(n, f), view(m, g, 30)) == expected


@pytest.mark.parametrize("change", [
    dict(channels=["voice", "head"]), dict(observed=("head",)),
    dict(groups={"voice/paste": {"attempts": 5, "failures": 0}}),
    dict(generation=1), dict(session="other"), dict(profile="other"),
    dict(since=29), dict(truncated=True), dict(expired=True), dict(window_start=29),
    dict(pending_operations=1), dict(technical_gap=True), dict(opportunities=6),
])
def test_incompatible(change):
    assert automatic_review(view(5, 0), view(5, 0, 30) | change) == Verdict.DISCARD


@pytest.mark.parametrize("old,critical,expected", [
    (1, False, Verdict.DISCARD), (0, False, Verdict.DETERIORATION),
    (2, True, Verdict.CRITICAL),
])
def test_all_groups(old, critical, expected):
    assert automatic_review(view(5, 0, other=old),
                            view(5, 2, 30, 0) | dict(critical=critical)) == expected


def active(root):
    r = engine(root)
    r.runtime._review = automatic_review
    assert r.window().changed
    return r


@pytest.mark.parametrize("reward", [0.4, -0.6])
def test_reward_only_diagnostic(tmp_path, reward):
    r = active(tmp_path)
    a = r.runtime
    second(r, 2)
    with patch.object(a.reward_calculator, "calculate", return_value=reward):
        assert a.finalize() is None
    restored(r)
    entry = a.safety_status()["history"][-1]
    assert entry["status"] == "rollback" and entry["diagnostic_reward"] == reward


def test_veto_and_context(tmp_path):
    r = active(tmp_path)
    a = r.runtime
    second(r, 2)
    snapshot = a._session_snapshot()
    a.step()
    restored(r)
    assert a.safety_status()["vetoes"][0]["action"] == VOICE.value
    r.mode.suspend()
    r.mode.activate()
    allowed = a._allowed(snapshot)
    assert VOICE not in allowed and A.NO_CHANGE in allowed
    q = a.q_agent
    del q.choose_action
    q.set_q_value(("next",), VOICE, 100)
    for epsilon in (0, 1):
        q.epsilon = epsilon
        assert q.choose_action(("next",), allowed=allowed) in allowed
    q.update(("s",), VOICE, 1, ("next",), next_allowed=allowed)
    assert q.get_q_value(("s",), VOICE) == pytest.approx(.2)
    a.q_agent.choose_action = Mock(return_value=A.DECREASE_VOICE_WEIGHT)
    a.step()
    assert r.window().changed
    for i in range(5):
        r.now = 91 + i
        r.say()
    r.now = 120
    assert a.finalize() is not None
    assert a.checkpoint.weights.snapshot().voice == .95
    assert VOICE in a._allowed(snapshot)
    other = active(tmp_path)
    assert other.runtime.safety_status()["vetoes"] == []


def test_expiry_and_failed_restore(tmp_path):
    r = active(tmp_path)
    r.now = 62
    with patch.object(r.runtime.checkpoint, "restore_generation", side_effect=RuntimeError):
        with pytest.raises(UnsafeSystemStateError):
            r.say()
    assert r.runtime.safety_status()["blocked"]
    r.mode.activate()
    restored(r)


def test_one_confirmation_and_write_error(tmp_path):
    r = active(tmp_path)
    a = r.runtime
    a.checkpoint.save(a.q_agent)
    second(r)
    period = r.session.get_adaptive_snapshot()["reward_period"]
    assert period["interval"] == 1 and period["interval_samples"] == 4
    assert a.finalize() == 1 and a.finalize() is None
    assert a.q_agent.epsilon == pytest.approx(.0995)
    with patch.object(a.checkpoint.store, "save", side_effect=OSError):
        with pytest.raises(OSError):
            a.checkpoint.save(a.q_agent)
    restored(engine(tmp_path, key=a.checkpoint.profile_id))


def test_composed_rollback(env):
    select(env.service)

    def interact(vision, runtime):
        assert runtime._review is automatic_review
        runtime.q_agent.choose_action = Mock(return_value=VOICE)
        events(runtime)
        assert runtime.step(force=True).changed
        events(runtime, failures=2)

    env.interact = interact
    assert main.main() == 0
    runtime = env.runs[-1]
    assert runtime.safety_status()["history"][-1]["status"] == "rollback"
    assert runtime.checkpoint.weights.snapshot().voice == 1
    assert runtime.q_agent.epsilon == .1 and not runtime.q_agent.get_q_table_snapshot()


def test_preserve_nonempty_generation(tmp_path):
    r = active(tmp_path)
    a = r.runtime
    second(r)
    assert a.step().changed
    generation = a.checkpoint.generation
    learned = a.q_agent.get_q_table_snapshot()
    assert learned
    r.window(failed=True)
    assert a.safety_status()["history"][-1]["status"] == "rollback"
    assert a.checkpoint.generation == generation
    assert a.q_agent.get_q_table_snapshot() == learned
    assert a.q_agent.epsilon == pytest.approx(.0995)
    assert a.checkpoint.weights.snapshot().voice == 1.05


def test_real_discard(tmp_path):
    r = active(tmp_path)
    second(r, 1)
    r.runtime.finalize()
    restored(r)
    status = r.runtime.safety_status()
    assert status["history"][-1]["status"] == "discarded"
    assert not status["vetoes"]


def test_configuration_drift_overrides_evidence(tmp_path):
    r = active(tmp_path)
    r.runtime.checkpoint.weights.decrease(EventSource.VOICE)
    second(r)
    r.runtime.finalize()
    restored(r)
    assert not r.runtime.safety_status()["enabled"]


def test_factor_rollback(tmp_path):
    r = engine(tmp_path)
    a = r.runtime
    a._review = automatic_review
    a.q_agent.choose_action.return_value = A.INCREASE_HEAD_SENSITIVITY
    r.now = 25
    r.move(1)
    for _ in range(5):
        r.say()
        r.now += 1
    assert a.step().changed
    assert a.checkpoint.parameters.snapshot().head_sensitivity_factor == 1.05
    r.now = 32
    r.event(InteractionEvent(EventSource.HEAD, EventType.CURSOR_MOVE, payload={
        "mode": "relative", "dx": 1, "dy": 0, "adaptive_factor": 1.05,
        "adaptive_revision": r.mode.settings_revision}))
    for i in range(5):
        r.now += 1
        r.executor.execute.return_value = i >= 2
        r.say()
    r.now = 60
    a.finalize()
    assert a.safety_status()["history"][-1]["status"] == "rollback"
    assert a.checkpoint.parameters.snapshot().head_sensitivity_factor == 1
    restored(r)


def test_diagnostic_error_still_rolls_back(tmp_path):
    r = active(tmp_path)
    second(r, 2)
    with patch.object(r.runtime.reward_calculator, "calculate", side_effect=ValueError):
        r.runtime.finalize()
    restored(r)
    assert r.runtime.safety_status()["history"][-1]["reward_error"] == "ValueError"
