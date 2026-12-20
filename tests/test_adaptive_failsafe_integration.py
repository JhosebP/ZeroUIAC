"""Synthetic integration coverage for FailSafe, evidence invalidation and diagnostics."""
from contextlib import nullcontext
from unittest.mock import Mock, patch
from uuid import uuid4

import pyautogui
import pytest

from application.interaction.system_mode_manager import UnsafeSystemStateError
from domain.commands.system_actions import SystemAction as S
from domain.events.event_types import EventSource as E, EventType as T
from domain.events.interaction_event import InteractionEvent
from infrastructure.windows.mouse_controller import MouseController
from main import print_adaptation_summary
from modules.adaptation.adaptive_actions import AdaptiveAction as A
from modules.adaptation.adaptive_safety import Verdict, automatic_review
from tests.test_adaptive_safety import engine, pending, restored, second
from tests.test_automatic_policy import active
from tests.test_evidence_integrity import movement, publish


@pytest.fixture(autouse=True)
def no_timers():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


def diagnostic_entry(runtime_owner):
    status = runtime_owner.runtime.safety_status()
    assert status["history"]
    return status["history"][-1]


def test_step_attributes_confirmed_reward_and_new_proposal(tmp_path, capsys):
    r = active(tmp_path)
    a = r.runtime
    second(r)
    a.q_agent.choose_action.return_value = A.DECREASE_VOICE_WEIGHT
    result = a.step()
    assert result is not None
    assert result.reward is not None
    assert result.evaluation_status == "confirmed"
    assert result.evaluated_action == A.INCREASE_VOICE_WEIGHT
    assert result.action == A.DECREASE_VOICE_WEIGHT
    assert result.changed is True
    assert a.checkpoint.weights.snapshot().voice == pytest.approx(1.0)
    print_adaptation_summary(result)
    output = capsys.readouterr().out
    assert "Transición evaluada: INCREASE_VOICE_WEIGHT (confirmada)" in output
    assert "Acción propuesta: DECREASE_VOICE_WEIGHT" in output
    assert "Recompensa:" in output and "(transición evaluada confirmada: INCREASE_VOICE_WEIGHT)" in output


def test_c01_failsafe_cursor_failure_discards_and_restores(tmp_path):
    r = pending(tmp_path)
    a = r.runtime
    expected = (
        a.q_agent.get_persistence_snapshot(),
        a._origin[1],
        a._origin[2],
        a._origin[3],
    )
    assert a.checkpoint.weights.snapshot().voice == pytest.approx(1.05)
    r.mouse = MouseController()
    r.coordinator.mouse = r.mouse
    r.now = 31
    with patch.object(MouseController, "_recover_cursor_from_corner") as recover, \
            patch.object(MouseController, "get_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)), \
            patch("infrastructure.windows.mouse_controller.pyautogui.position", return_value=(100, 100)), \
            patch(
                "infrastructure.windows.mouse_controller.pyautogui.moveTo",
                side_effect=pyautogui.FailSafeException,
            ):
        r.move(1)
        recover.assert_called_once()
    view = r.session.signal_snapshot()
    assert view["recent"]["cursor_failed"] == 1
    assert view["technical_gap"] and not view["eligible"]
    r.now = 60
    assert a.step() is None
    status = a.safety_status()
    assert status["provisional"] is None
    entry = status["history"][-1]
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == "technically_invalid_evidence"
    assert entry["restored"] is True
    assert (
        a.q_agent.get_persistence_snapshot(),
        a.checkpoint.generation,
        a.action_applier.parameters_manager.snapshot(),
        a.action_applier.channel_weights.snapshot(),
    ) == expected
    restored(r)


@pytest.mark.parametrize("source", [E.HEAD, E.LIMB])
@pytest.mark.parametrize("invalidation", ["confirmed", "unconfirmed"])
def test_c02_factor_fallback_marks_evidence_and_restores(tmp_path, source, invalidation):
    r, vision = movement(tmp_path, source)
    a = r.runtime
    key = source.value + "_sensitivity_factor"
    expected = (
        a.q_agent.get_persistence_snapshot(),
        a._origin[1],
        a._origin[2],
        a._origin[3],
    )
    assert getattr(a.checkpoint.parameters.snapshot(), key) == pytest.approx(1.05)
    r.now = 31
    vision.adaptive_parameters_manager = Mock()
    vision.adaptive_parameters_manager.snapshot.side_effect = ValueError("factor")
    context = (
        patch.object(r.session, "invalidate_evidence", return_value=None)
        if invalidation == "unconfirmed"
        else nullcontext()
    )
    with patch.object(r.mode, "factor_failure", wraps=r.mode.factor_failure) as factor_failure, context:
        publish(r, vision, source, 31)
        factor_failure.assert_called_once()
        snapshot = r.session.signal_snapshot()
        if invalidation == "confirmed":
            assert snapshot["recent"]["measurement_failed"] == 1
        else:
            assert snapshot["recent"].get("measurement_failed", 0) == 0
        assert snapshot["technical_gap"] and not snapshot["eligible"]
        assert snapshot["gap_reason"] == (
            "factor_fallback" if invalidation == "confirmed" else "invalidation_unconfirmed"
        )
        assert r.session._signals.quarantined is (invalidation == "unconfirmed")
        r.coordinator._flush()
        flushed = r.session.signal_snapshot()
        assert flushed["technical_gap"] and not flushed["eligible"]
        assert flushed["pending_operations"] == 0
        assert flushed["gap_reason"] == (
            "consumption_unverified" if invalidation == "confirmed" else "invalidation_unconfirmed"
        )
    second(r)
    assert a.finalize() is None
    status = a.safety_status()
    assert status["provisional"] is None
    entry = status["history"][-1]
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == (
        "unverified_consumption" if invalidation == "confirmed" else "technically_invalid_evidence"
    )
    assert entry["restored"] is True
    assert (
        a.q_agent.get_persistence_snapshot(),
        a.checkpoint.generation,
        a.action_applier.parameters_manager.snapshot(),
        a.action_applier.channel_weights.snapshot(),
    ) == expected
    assert getattr(a.checkpoint.parameters.snapshot(), key) == pytest.approx(1.0)
    restored(r)


@pytest.mark.parametrize("failure", ["raise", "silent"])
def test_c03_restore_failure_blocks_safely(tmp_path, failure):
    r = pending(tmp_path)
    a = r.runtime
    r.now = 62
    context = (
        patch.object(a.checkpoint, "restore_generation", side_effect=RuntimeError("restore"))
        if failure == "raise"
        else patch.object(a.checkpoint.weights, "restore", return_value=None)
    )
    with context:
        with pytest.raises(UnsafeSystemStateError):
            r.say()
        status = a.safety_status()
        assert status["blocked"] is True
        assert status["enabled"] is False
        assert status["effective"] is False
        assert status["state"] == "restore_error"
        entry = status["history"][-1]
        assert entry["status"] == "restore_error"
        assert entry["diagnostic"] == "restore_failure"
        assert entry["restored"] is False
        assert r.mode.is_suspended()
        with pytest.raises(RuntimeError):
            r.mode.activate()
        assert r.mode.is_suspended()
    r.mode.activate()
    restored(r)
    assert not a.safety_status()["effective"]


@pytest.mark.parametrize("trigger", ["factor", "evidence"])
def test_c04_invalidation_without_provisional_keeps_confirmed_state(tmp_path, trigger):
    r = active(tmp_path)
    a = r.runtime
    second(r)
    assert a.finalize() is not None
    assert a.safety_status()["provisional"] is None

    def state():
        return (
            a.q_agent.get_persistence_snapshot(),
            a.q_agent.epsilon,
            a.checkpoint.generation,
            a.action_applier.parameters_manager.snapshot(),
            a.action_applier.channel_weights.snapshot(),
        )

    before = state()
    assert before[1] == pytest.approx(0.0995)
    assert a.q_agent.get_q_table_snapshot()
    if trigger == "factor":
        r.mode.factor_failure()
        expected_gap = "factor_fallback"
    else:
        r.session.fail_evidence(r.session.evidence_token(), "technical")
        expected_gap = "technical"
    view = r.session.signal_snapshot()
    assert view["technical_gap"] and not view["eligible"]
    assert view["gap_reason"] == expected_gap
    assert a.safety_status()["provisional"] is None
    r.now = 61
    assert a.step() is None
    assert a.finalize() is None
    assert state() == before


def test_c05_confirmed_transition_survives_later_discard(tmp_path):
    r = active(tmp_path)
    a = r.runtime
    second(r)
    assert a.finalize() is not None
    assert a.q_agent.epsilon == pytest.approx(0.0995)
    assert a.checkpoint.weights.snapshot().voice == pytest.approx(1.05)
    confirmed = (
        a.q_agent.get_persistence_snapshot(),
        a.checkpoint.generation,
        a.action_applier.parameters_manager.snapshot(),
        a.action_applier.channel_weights.snapshot(),
    )
    assert a.safety_status()["provisional"] is None
    for i in range(5):
        r.now = 91 + i
        r.session.observe("cursor_accepted", "head")
        r.say()
    r.now = 120
    a.q_agent.choose_action.return_value = A.INCREASE_HEAD_WEIGHT
    proposed = a.step()
    assert proposed is not None and proposed.changed is True
    assert proposed.action == A.INCREASE_HEAD_WEIGHT
    assert proposed.reward is None
    assert proposed.evaluation_status == "not_evaluated"
    weights = a.checkpoint.weights.snapshot()
    assert weights.head == pytest.approx(1.05)
    assert weights.voice == pytest.approx(1.05)
    r.now = 152
    assert a.step() is None
    entry = a.safety_status()["history"][-1]
    assert entry["status"] == "discarded"
    assert entry["reason"] == "expired"
    assert entry["diagnostic"] == "expired_evidence"
    assert entry["restored"] is True
    assert (
        a.q_agent.get_persistence_snapshot(),
        a.checkpoint.generation,
        a.action_applier.parameters_manager.snapshot(),
        a.action_applier.channel_weights.snapshot(),
    ) == confirmed
    assert a.q_agent.epsilon == pytest.approx(0.0995)
    weights = a.checkpoint.weights.snapshot()
    assert weights.head == pytest.approx(1.0)
    assert weights.voice == pytest.approx(1.05)


def test_c06_insufficient_evidence_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    r.now = 35
    r.say()
    assert r.runtime.finalize() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == "insufficient_evidence"
    assert entry["restored"] is True
    restored(r)


def test_c06_expired_evidence_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    r.now = 62
    with r.mode.processing():
        pass
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["reason"] == "expired"
    assert entry["diagnostic"] == "expired_evidence"
    assert entry["restored"] is True
    restored(r)


def test_c06_pending_operation_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    r.now = 60
    ticket = r.session.begin_batch_event()
    try:
        assert r.runtime.finalize() is None
    finally:
        r.session.finish_batch_event(ticket)
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == "pending_operations"
    assert entry["restored"] is True
    restored(r)


def test_c06_deterioration_records_diagnostic(tmp_path):
    r = pending(tmp_path, Verdict.DETERIORATION)
    second(r, failures=3)
    assert r.runtime.finalize() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "rollback"
    assert entry["diagnostic"] == "deterioration"
    assert entry["restored"] is True
    assert r.runtime.safety_status()["vetoes"]
    restored(r)


def test_c06_unverified_consumption_records_diagnostic(tmp_path):
    r, _ = movement(tmp_path, E.HEAD)
    second(r)
    assert r.runtime.finalize() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == "unverified_consumption"
    assert entry["restored"] is True
    restored(r)


def test_c06_incompatible_windows_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    for i in range(5):
        r.now = 31 + i
        r.event(InteractionEvent(E.VOICE, T.ACTION, S.PASTE))
    r.now = 60
    assert r.runtime.finalize() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["diagnostic"] == "incompatible_windows"
    assert entry["restored"] is True
    restored(r)


def test_c06_reactivation_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    r.mode.suspend()
    r.mode.activate()
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["reason"] == "reactivation"
    assert entry["diagnostic"] == "suspension_reactivation"
    assert entry["restored"] is True
    restored(r)


def test_c06_closing_cancellation_records_diagnostic(tmp_path):
    r = pending(tmp_path)
    second(r)
    r.review.side_effect = lambda *_: (r.mode.begin_close(), Verdict.ACCEPT)[1]
    assert r.runtime.step() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["reason"] == "closing"
    assert entry["diagnostic"] == "closing_cancellation"
    assert entry["restored"] is True
    restored(r)


def test_c06_transaction_error_records_diagnostic_and_restores(tmp_path):
    r = pending(tmp_path)
    second(r)
    a = r.runtime
    expected = (
        a.q_agent.get_persistence_snapshot(),
        a._origin[1],
        a._origin[2],
        a._origin[3],
    )
    with patch.object(a.q_agent, "update", side_effect=RuntimeError("commit")):
        with pytest.raises(RuntimeError, match="commit"):
            a.finalize()
    entry = diagnostic_entry(r)
    assert entry["status"] == "discarded"
    assert entry["reason"] == "transaction_error"
    assert entry["diagnostic"] == "transaction_error"
    assert entry["restored"] is True
    assert (
        a.q_agent.get_persistence_snapshot(),
        a.checkpoint.generation,
        a.action_applier.parameters_manager.snapshot(),
        a.action_applier.channel_weights.snapshot(),
    ) == expected
    restored(r)


def test_c06_waiting_invalid_reference_is_recorded_without_repetition(tmp_path):
    r = active(tmp_path)
    a = r.runtime
    second(r)
    assert a.finalize() is not None
    for i, action in enumerate((S.COPY, S.COPY, S.COPY, S.PASTE, S.PASTE)):
        r.now = 91 + i
        r.event(InteractionEvent(E.VOICE, T.ACTION, action))
    r.now = 120
    start = len(a.safety_status()["history"])
    assert a.step() is None
    entry = diagnostic_entry(r)
    assert entry["status"] == "waiting"
    assert entry["reason"] == "invalid_reference"
    assert entry["diagnostic"] == "invalid_reference"
    count = len(a.safety_status()["history"])
    assert count == start + 1
    assert a.step() is None
    assert len(a.safety_status()["history"]) == count
    assert a.safety_status()["provisional"] is None
    assert a.q_agent.epsilon == pytest.approx(0.0995)


def test_c06_observer_failure_does_not_alter_safety_or_learning(tmp_path):
    key = uuid4()

    def summary(status):
        provisional = status["provisional"]
        return (
            status["blocked"],
            status["enabled"],
            status["last"],
            status["effective"],
            status["state"],
            provisional["action"] if provisional else None,
            tuple(
                (entry.get("status"), entry.get("reason"), entry.get("diagnostic"), entry.get("restored"))
                for entry in status["history"]
            ),
        )

    def run(name, observer):
        base = tmp_path / name
        base.mkdir()
        r = engine(base, key=key)
        r.runtime._review = automatic_review
        assert r.window().changed
        r.runtime.on_adaptation = observer
        second(r)
        result = r.runtime.step()
        return r, result

    observed, observed_result = run("observed", Mock(side_effect=RuntimeError("console")))
    control, control_result = run("control", None)
    assert observed_result == control_result
    assert observed_result is not None
    assert observed.runtime.get_last_error() is None
    assert observed.runtime.safety_status()["blocked"] is False
    assert summary(observed.runtime.safety_status()) == summary(control.runtime.safety_status())
    assert (
        observed.runtime.q_agent.get_q_table_snapshot(),
        observed.runtime.q_agent.epsilon,
        observed.runtime.checkpoint.generation,
        observed.runtime.checkpoint.parameters.snapshot(),
        observed.runtime.checkpoint.weights.snapshot(),
    ) == (
        control.runtime.q_agent.get_q_table_snapshot(),
        control.runtime.q_agent.epsilon,
        control.runtime.checkpoint.generation,
        control.runtime.checkpoint.parameters.snapshot(),
        control.runtime.checkpoint.weights.snapshot(),
    )
