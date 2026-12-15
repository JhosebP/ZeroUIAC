"""Residual evidence races and per-operation attribution. No device access."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest

from domain.commands.system_actions import SystemAction as S
from domain.events.event_types import EventSource as E, EventType as T
from domain.events.interaction_event import InteractionEvent as EventData
from modules.adaptation.adaptive_safety import automatic_review
from tests.test_adaptive_safety import A, engine, no_timers, restored, second
from tests.test_automatic_policy import active
from tests.test_evidence_integrity import movement, publish


def ready(root, populated=False):
    r = active(root)
    second(r)
    if populated:
        assert r.runtime.step().changed
        for i in range(5):
            r.now = 61 + i
            r.say()
        r.now = 90
    return r


@pytest.mark.parametrize("path", ["step", "finalize"])
@pytest.mark.parametrize("populated", [False, True])
@pytest.mark.parametrize("point", ["reward", "before_seal"])
def test_invalidation_wins(tmp_path, path, populated, point):
    r = ready(tmp_path, populated)
    a = r.runtime
    token = r.session.evidence_token()
    origin = a.checkpoint.generation
    before = a._origin[0]
    assert bool(before[0]) == populated
    entered, release = Event(), Event()
    owner, method = ((a.reward_calculator, "calculate") if point == "reward"
                     else (r.session, "seal_reward_period"))
    original = getattr(owner, method)

    def pause(*args):
        entered.set()
        assert release.wait(4)
        return original(*args)

    with patch.object(owner, method, pause), ThreadPoolExecutor(1) as pool:
        task = pool.submit(getattr(a, path))
        try:
            assert entered.wait(3)
            r.session.fail_evidence(token, "observation_failed")
            view = r.session.signal_snapshot()
            assert view["technical_gap"] and not view["eligible"]
        finally:
            release.set()
        assert task.result() is None
    assert a.checkpoint.generation == origin
    assert a.q_agent.get_persistence_snapshot() == before
    assert not a.safety_status()["vetoes"]
    assert a.checkpoint.weights.snapshot().voice == (1.05 if populated else 1.)
    a.checkpoint.save(a.q_agent)
    again = engine(tmp_path, key=a.checkpoint.profile_id).runtime
    assert again.q_agent.get_persistence_snapshot() == before
    assert again.checkpoint.weights.snapshot() == a.checkpoint.weights.snapshot()


@pytest.mark.parametrize("change", ["pending", "completed", "quarantine", "revision", "drift"])
def test_cut_changed_during_reward(tmp_path, change):
    r = ready(tmp_path)
    a = r.runtime
    pending = []
    original = a.reward_calculator.calculate

    def intervene(ctx):
        if change in ("pending", "completed"):
            ticket = r.session.begin_batch_event()
            if change == "completed":
                r.session.finish_batch_event(ticket)
            else:
                pending.append(ticket)
        elif change == "quarantine":
            with patch.object(r.session, "invalidate_evidence", side_effect=ValueError):
                r.session.fail_evidence(r.session.evidence_token(), "lost")
        elif change == "revision":
            r.mode.invalidate_motion()
        else:
            a.checkpoint.weights.increase(E.VOICE)
        return original(ctx)

    with patch.object(a.reward_calculator, "calculate", intervene):
        assert a.finalize() is None
    for ticket in pending:
        r.session.finish_batch_event(ticket)
    assert r.session.signal_snapshot()["pending_operations"] == 0
    restored(r)


def test_late_invalidation_after_seal(tmp_path):
    r = ready(tmp_path)
    a = r.runtime
    old = r.session.evidence_token()
    original = a.q_agent.update
    entered, release = Event(), Event()

    def update(**kwargs):
        entered.set()
        assert release.wait(4)
        return original(**kwargs)

    with patch.object(a.q_agent, "update", update), ThreadPoolExecutor(1) as pool:
        task = pool.submit(a.step)
        try:
            assert entered.wait(3)
            assert r.session.evidence_token()[2] is None
            r.session.fail_evidence(old, "retired")
        finally:
            release.set()
        assert task.result().changed
    r.session.fail_evidence(old, "retired")
    assert not r.session._signals.last_invalid
    assert a.q_agent.epsilon == pytest.approx(.0995)
    assert r.window().changed
    assert a.q_agent.epsilon == pytest.approx(.0995 * .995)


@pytest.mark.parametrize("operation", ["suspend", "disable", "close", "finalize"])
def test_serialized_confirmation(tmp_path, operation):
    r = ready(tmp_path)
    a = r.runtime
    original = a.reward_calculator.calculate
    entered, started, release = Event(), Event(), Event()

    def wait(ctx):
        entered.set()
        assert release.wait(4)
        return original(ctx)

    def concurrent():
        started.set()
        if operation == "suspend":
            return r.mode.suspend()
        if operation == "disable":
            return a.set_adaptation_enabled(False)
        if operation == "close":
            return r.mode.shutdown()
        return a.finalize()

    with patch.object(a.reward_calculator, "calculate", wait), ThreadPoolExecutor(2) as pool:
        task = pool.submit(a.finalize)
        try:
            assert entered.wait(3)
            other = pool.submit(concurrent)
            assert started.wait(3) and not other.done()
        finally:
            release.set()
        assert task.result() == 1
        other.result()
    assert a.q_agent.epsilon == pytest.approx(.0995)
    assert a.finalize() is None


def test_write_error_after_valid_seal(tmp_path):
    r = ready(tmp_path)
    a = r.runtime
    a.checkpoint.save(a.q_agent)
    assert a.finalize() == 1
    with patch.object(a.checkpoint.store, "save", side_effect=OSError):
        with pytest.raises(OSError):
            a.checkpoint.save(a.q_agent)
    restored(engine(tmp_path, key=a.checkpoint.profile_id))


def head_weight(root):
    r = engine(root)
    r.runtime._review = automatic_review
    r.runtime.q_agent.choose_action.return_value = A.INCREASE_HEAD_WEIGHT
    r.now = 25
    r.move(1)
    for _ in range(5):
        r.say()
        r.now += 1
    assert r.runtime.step().changed
    r.now = 31
    return r


def conflict(r):
    for source, priority in ((E.HEAD, 0), (E.VOICE, 1)):
        r.bus.publish(EventData(source, T.ACTION, S.COPY, priority=priority, conflict_key="action"))
    r.flush()


@pytest.mark.parametrize("first", ["none", "loser", "winner", "both"])
def test_missing_read_cannot_borrow_credit(tmp_path, first):
    r = head_weight(tmp_path)
    if first in ("loser", "both"):
        conflict(r)
        assert r.session.signal_snapshot()["recent"]["discarded"] == 1
        assert "head" not in r.runtime._session_snapshot()["reward_period"]["used"]
    if first in ("winner", "both"):
        r.move(2)
    resolver = r.coordinator.fusion_engine.priority_resolver
    with patch.object(resolver, "_source_score", return_value=1.):
        r.move(1)
    second(r)
    snap = r.runtime._session_snapshot()
    assert snap["evidence"]["technical_gap"] and not snap["evidence"]["eligible"]
    assert r.runtime.finalize() is None
    restored(r)
    assert not r.runtime.safety_status()["vetoes"]


@pytest.mark.parametrize("use", ["loser_only", "winner", "derived", "stale"])
def test_batch_identity(tmp_path, use):
    r = head_weight(tmp_path)
    conflict(r)
    original = r.coordinator.fusion_engine.process_events

    def resolve(events):
        selected = original(events)
        if use == "derived":
            from dataclasses import replace
            return [replace(e) for e in selected]
        if use == "stale":
            r.mode.invalidate_motion()
        return selected

    if use != "loser_only":
        with patch.object(r.coordinator.fusion_engine, "process_events", resolve):
            r.move(1)
    second(r)
    assert r.session.signal_snapshot()["pending_operations"] == 0
    if use == "winner":
        assert r.runtime.finalize() is not None
    else:
        assert r.runtime.finalize() is None
        restored(r)


@pytest.mark.parametrize("source", [E.VOICE, E.HEAD, E.LIMB, E.GESTURE])
@pytest.mark.parametrize("failures", [0, 2])
def test_real_score_and_outcome(tmp_path, source, failures):
    r = engine(tmp_path, channels=("voice", "head", "limb"))
    a = r.runtime
    a._review = automatic_review
    a.q_agent.choose_action.return_value = A("increase_" + source.value + "_weight")
    for start in (25, 31):
        for i in range(5):
            r.now = start + i
            r.executor.execute.return_value = start == 25 or i >= failures
            r.event(EventData(source, T.ACTION, S.COPY))
        if start == 25:
            r.now = 30
            assert a.step().changed
    r.now = 60
    snap = a._session_snapshot()
    assert snap["reward_period"]["used"][source.value] == 1.05
    assert snap["evidence"]["groups"][source.value + "/copy"]["failures"] == failures
    a.finalize()
    assert a.safety_status()["history"][-1]["status"] == ("rollback" if failures else "confirmed")
    if failures:
        restored(r)


@pytest.mark.parametrize("source", [E.HEAD, E.LIMB])
@pytest.mark.parametrize("invalidate", [False, True])
def test_visual_factor_seal(tmp_path, source, invalidate):
    r, v = movement(tmp_path, source)
    r.now = 31
    publish(r, v, source, 31)
    r.coordinator._flush()
    second(r)
    a = r.runtime
    key = source.value + "_sensitivity_factor"
    assert a._session_snapshot()["reward_period"]["used"][key] == 1.05
    original = a.reward_calculator.calculate

    def calculate(ctx):
        if invalidate:
            r.session.fail_evidence(r.session.evidence_token(), "late")
        return original(ctx)

    with patch.object(a.reward_calculator, "calculate", calculate):
        a.finalize()
    assert getattr(a.checkpoint.parameters.snapshot(), key) == (1 if invalidate else 1.05)
    if invalidate:
        restored(r)


@pytest.mark.parametrize("fault", ["unconfirmed", "neutral", "pending"])
def test_failed_accreditation(tmp_path, fault):
    r = active(tmp_path)
    r.now = 31
    if fault == "unconfirmed":
        r.executor.execute.return_value = None
        r.say()
    elif fault == "neutral":
        with patch.object(r.runtime.checkpoint.weights, "get_weight", side_effect=ValueError):
            r.say()
    else:
        old = r.session.parameter_used
        entered, release = Event(), Event()

        def wait(*args, **kwargs):
            entered.set()
            assert release.wait(4)
            return old(*args, **kwargs)

        with patch.object(r.session, "parameter_used", wait), ThreadPoolExecutor(1) as pool:
            task = pool.submit(r.say)
            try:
                assert entered.wait(3)
                assert r.session.signal_snapshot()["pending_operations"]
                r.session.fail_evidence(r.session.evidence_token(), "concurrent")
            finally:
                release.set()
            task.result()
    second(r)
    assert not r.session.signal_snapshot()["pending_operations"]
    assert r.runtime.finalize() is None
    restored(r)


@pytest.mark.parametrize("scope", ["period", "segment", "profile"])
def test_foreign_use_ignored(tmp_path, scope):
    r = ready(tmp_path)
    token = r.session.evidence_token()
    if scope == "period":
        assert r.runtime.step().changed
    elif scope == "segment":
        r.mode.suspend()
        r.mode.activate()
    else:
        r = active(tmp_path)
    event = EventData(E.VOICE, T.ACTION, S.COPY)
    r.session.parameter_used(token, "voice", 1.05, event=event, stage="action_ok",
                             revision=r.mode.settings_revision)
    assert not r.runtime._session_snapshot().get("reward_period", {}).get("used")
    assert not r.session._signals.last_invalid


def test_drag_release_and_cancel(tmp_path):
    r = active(tmp_path)
    r.now = 31
    r.say("arrastrar")
    assert r.session.signal_snapshot()["pending_operations"]
    r.mode._release_held_actions = Mock()
    r.mode.suspend()
    r.mode._release_held_actions.assert_called_once()
    assert r.runtime.finalize() is None
    restored(r)


@pytest.mark.parametrize("reason", ["invalid", "expired"])
def test_diagnostic_cannot_create_stale_veto(tmp_path, reason):
    r = active(tmp_path)
    second(r, 2)
    a = r.runtime

    def diagnostic(context):
        if reason == "invalid":
            r.session.fail_evidence(r.session.evidence_token(), "late")
        else:
            r.now = 61.001
        return .75

    with patch.object(a.reward_calculator, "calculate", diagnostic):
        assert a.finalize() is None
    restored(r)
    assert not a.safety_status()["vetoes"]


def test_checkpoint_failure_after_seal(tmp_path):
    r = ready(tmp_path, populated=True)
    a = r.runtime
    snapshot = a._origin[0]
    generation = a.checkpoint.generation
    confirm = a.checkpoint.confirm

    def fail(agent):
        confirm(agent)
        raise RuntimeError("commit failure")

    with patch.object(a.checkpoint, "confirm", fail), pytest.raises(RuntimeError, match="commit failure"):
        a.finalize()
    assert a.checkpoint.generation == generation
    assert a.q_agent.get_persistence_snapshot() == snapshot
    assert a.finalize() is None


@pytest.mark.parametrize("source", [E.HEAD, E.LIMB])
def test_copied_motion_cannot_borrow_factor(tmp_path, source):
    from dataclasses import replace

    r, vision = movement(tmp_path, source)
    r.now = 31
    publish(r, vision, source, 31)
    resolve = r.coordinator.fusion_engine.process_events
    with patch.object(r.coordinator.fusion_engine, "process_events",
                      side_effect=lambda events: [replace(e) for e in resolve(events)]):
        r.coordinator._flush()
    second(r)
    snap = r.runtime._session_snapshot()
    assert not snap["reward_period"]["used"]
    assert snap["evidence"]["gap_reason"] == "unverified_operation"
    assert r.runtime.finalize() is None
    assert getattr(r.runtime.checkpoint.parameters.snapshot(),
                   source.value + "_sensitivity_factor") == 1.
    restored(r)
