"""Deterministic safety scenarios. Review outcomes are test inputs, not thresholds."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from application.interaction.system_mode_manager import UnsafeSystemStateError
from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.adaptive_actions import AdaptiveAction as A
from modules.adaptation.adaptive_runtime_controller import AdaptiveRuntimeController
from modules.adaptation.adaptive_safety import Verdict, mask
from modules.adaptation.profile_learning import ProfileLearning
from modules.adaptation.q_learning_agent import QLearningAgent
from tests.test_adaptive_signals import Replay
from tests.test_profile_execution import env, main, select, train


@pytest.fixture(autouse=True)
def no_timers():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


HEAD = A.INCREASE_HEAD_SENSITIVITY
VOICE = A.INCREASE_VOICE_WEIGHT


def engine(root, verdict=Verdict.ACCEPT, key=None, channels=("voice", "head")):
    r = Replay(channels)
    applier = r.runtime.action_applier
    store = ProfileLearning(StoragePaths(root), key or uuid4(), applier.parameters_manager,
                            applier.channel_weights)
    r.review = Mock(return_value=verdict) if verdict else None
    a = r.runtime = AdaptiveRuntimeController(
        r.session, applier, clock=r.clock, min_user_events=5,
        system_mode_manager=r.mode, interaction_outcome_tracker=r.tracker,
        checkpoint=store, review=r.review)
    store.load(a.q_agent)
    a.q_agent.choose_action = Mock(return_value=VOICE)
    a.step()
    return r


def pending(root, verdict=Verdict.ACCEPT):
    r = engine(root, verdict)
    assert r.window().changed
    assert r.runtime.checkpoint.weights.snapshot().voice == 1.05
    return r


def second(r, failures=0):
    for i in range(5):
        r.now = 31 + i
        r.executor.execute.return_value = i >= failures
        r.say()
    r.now = 60


def restored(r):
    a = r.runtime
    assert a.safety_status()["provisional"] is None
    assert a.checkpoint.weights.snapshot().voice == 1
    assert a.q_agent.epsilon == .1
    assert a.q_agent.get_q_table_snapshot() == {}


def test_01_enabled(tmp_path):
    r = engine(tmp_path)
    assert r.runtime.safety_status()["effective"]
    assert r.window().changed
    assert r.runtime.safety_status()["provisional"]["expires"] == 61


def test_02_disabled_still_interacts(tmp_path):
    r = engine(tmp_path)
    r.runtime.set_adaptation_enabled(False)
    assert r.window() is None and r.executor.execute.call_count == 5
    r.runtime.q_agent.choose_action.assert_not_called()
    assert r.runtime.set_adaptation_enabled(True)["effective"]
    r.runtime.step()
    assert r.window().changed


def test_03_cancel_preserves_learned_generation(tmp_path):
    r = pending(tmp_path)
    second(r)
    a = r.runtime
    assert a.step().changed
    confirmed = a.checkpoint.generation
    assert a.checkpoint.weights.snapshot().voice == 1.10
    a.set_adaptation_enabled(False)
    assert a.checkpoint.weights.snapshot().voice == 1.05
    assert a.checkpoint.generation == confirmed
    assert a.q_agent.epsilon == pytest.approx(.0995)
    assert a.q_agent.get_q_table_snapshot()


def test_04_one_step(tmp_path):
    r = pending(tmp_path)
    s = r.runtime.safety_status()["provisional"]
    assert s["previous"]["weights"]["voice"] == 1
    assert s["provisional"]["weights"]["voice"] == 1.05
    assert s["previous"]["factors"] == s["provisional"]["factors"]


def test_05_invalid_effect(tmp_path):
    r = engine(tmp_path)
    a = r.runtime
    def double(action):
        a.checkpoint.weights.increase(EventSource.VOICE)
        return a.checkpoint.weights.increase(EventSource.VOICE)
    a.action_applier.apply = double
    assert r.window() is None
    restored(r)
    assert a.safety_status()["last"] == "rejected"


@pytest.mark.parametrize("action", [A.INCREASE_VOICE_WEIGHT, A.DECREASE_VOICE_WEIGHT])
def test_06_saturation(tmp_path, action):
    r = engine(tmp_path)
    a = r.runtime
    for _ in range(12):
        a.action_applier.apply(action)
    a.checkpoint.confirm(a.q_agent)
    a.q_agent.choose_action.return_value = action
    assert r.window() is None
    assert a.checkpoint.weights.snapshot().voice in (.6, 1.4)
    assert a.safety_status()["last"] == "rejected"


def test_07_disabled_source(tmp_path):
    r = engine(tmp_path, channels=("voice",))
    r.runtime.q_agent.choose_action.return_value = HEAD
    assert r.window() is None
    assert r.runtime.checkpoint.parameters.snapshot().head_sensitivity_factor == 1


def test_08_unobserved_source(tmp_path):
    r = engine(tmp_path)
    r.runtime.q_agent.choose_action.return_value = HEAD
    assert r.window() is None
    assert HEAD not in r.runtime.q_agent.choose_action.call_args.kwargs["allowed"]


def test_09_masked_exploration():
    q = QLearningAgent(epsilon=1, seed=1)
    choices = {q.choose_action(("s",), allowed=[VOICE, A.NO_CHANGE]) for _ in range(50)}
    assert choices == {VOICE, A.NO_CHANGE}


def test_10_masked_exploitation_and_bootstrap():
    q = QLearningAgent(epsilon=0, epsilon_min=0)
    q.set_q_value(("next",), HEAD, 100)
    q.set_q_value(("next",), VOICE, 2)
    allowed = [VOICE, A.NO_CHANGE]
    assert q.choose_action(("next",), allowed=allowed) == VOICE
    q.update(("s",), VOICE, 1, ("next",), next_allowed=allowed)
    assert q.get_q_value(("s",), VOICE) == pytest.approx(.2 * (1 + .9 * 2))


def test_11_accepted(tmp_path):
    r = pending(tmp_path)
    second(r)
    assert r.runtime.finalize() == 1
    assert r.runtime.checkpoint.generation["weights"]["voice"] == 1.05
    assert r.runtime.safety_status()["last"] == "confirmed"


def test_12_injected_deterioration(tmp_path):
    r = pending(tmp_path, Verdict.DETERIORATION)
    second(r, failures=3)
    assert r.runtime.step() is None
    restored(r)
    entry = r.runtime.safety_status()["history"][-1]
    assert entry["status"] == "rollback"
    assert entry["before"]["groups"]["voice/copy"]["failures"] == 0
    assert entry["after"]["groups"]["voice/copy"] == {"attempts": 5, "failures": 3}


def test_13_insufficient(tmp_path):
    r = pending(tmp_path)
    r.now = 35
    r.say()
    assert r.runtime.finalize() is None
    restored(r)
    r.review.assert_not_called()


def test_14_truncated(tmp_path):
    r = pending(tmp_path)
    r.now = 59
    for _ in range(4100):
        r.session.observe("audio_block")
    assert r.session.signal_snapshot()["truncated"]
    assert r.runtime.finalize() is None
    restored(r)


def test_15_different_operations(tmp_path):
    r = pending(tmp_path)
    for i in range(5):
        r.now = 31 + i
        r.event(InteractionEvent(EventSource.VOICE, EventType.ACTION, SystemAction.PASTE))
    assert r.runtime.finalize() is None
    r.review.assert_not_called()
    restored(r)


def test_16_idle(tmp_path):
    r = pending(tmp_path)
    r.now = 60
    assert r.runtime.step() is None
    assert r.runtime.safety_status()["last"] == "discarded"
    restored(r)


def test_17_modality_change(tmp_path):
    r = pending(tmp_path)
    for i in range(5):
        r.now = 31 + i
        r.event(InteractionEvent(EventSource.HEAD, EventType.ACTION, SystemAction.COPY))
    assert r.runtime.finalize() is None
    restored(r)
    assert r.runtime.safety_status()["last"] == "discarded"


def test_18_deadline(tmp_path):
    r = pending(tmp_path)
    r.now = 61
    with r.mode.processing() as active:
        assert active and r.runtime.safety_status()["provisional"]
    r.now = 61.001
    with r.mode.processing() as active:
        assert active
        restored(r)


def test_19_no_worker(tmp_path):
    r = pending(tmp_path)
    r.now = 3600
    seen = []
    r.executor.execute.side_effect = lambda _: seen.append(
        r.runtime.checkpoint.weights.snapshot().voice) or True
    r.say()
    assert seen == [1]
    restored(r)


def test_20_suspend_during_review(tmp_path):
    r = pending(tmp_path)
    second(r)
    entered, release, requested = Event(), Event(), Event()
    def review(*args):
        entered.set()
        assert release.wait(4)
        return Verdict.ACCEPT
    def suspend():
        requested.set()
        r.mode.suspend()
    r.review.side_effect = review
    with ThreadPoolExecutor(2) as pool:
        ongoing = pool.submit(r.runtime.step)
        try:
            assert entered.wait(3)
            other = pool.submit(suspend)
            assert requested.wait(3) and not other.done()
        finally:
            release.set()
        ongoing.result()
        other.result()
    assert r.mode.is_suspended()
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995)


def test_21_activation(tmp_path):
    r = pending(tmp_path)
    r.mode.suspend()
    r.mode.activate()
    restored(r)


def test_22_drag_release(tmp_path):
    r = pending(tmp_path)
    r.now = 31
    r.say("arrastrar")
    release = r.mode._release_held_actions = Mock()
    r.mode.suspend()
    release.assert_called_once()
    assert r.runtime.finalize() is None
    restored(r)


def test_23_failed_restore(tmp_path):
    r = pending(tmp_path)
    r.now = 62
    with patch.object(r.runtime.checkpoint, "restore_generation", side_effect=RuntimeError):
        with pytest.raises(UnsafeSystemStateError):
            r.say()
        assert r.mode.is_suspended() and r.runtime.safety_status()["blocked"]
        with pytest.raises(RuntimeError):
            r.mode.activate()
    r.mode.activate()
    restored(r)
    assert not r.runtime.safety_status()["effective"]


def test_24_write_failure(tmp_path):
    r = pending(tmp_path)
    a = r.runtime
    a.checkpoint.save(a.q_agent)
    second(r)
    assert a.finalize() == 1
    with patch.object(a.checkpoint.store, "save", side_effect=OSError("disk")):
        with pytest.raises(OSError):
            a.checkpoint.save(a.q_agent)
    again = engine(tmp_path, key=a.checkpoint.profile_id)
    restored(again)


def test_25_concurrent_close(tmp_path):
    r = pending(tmp_path)
    second(r)
    with ThreadPoolExecutor(2) as pool:
        rewards = list(pool.map(lambda _: r.runtime.finalize(), range(2)))
    assert rewards.count(1) == 1 and rewards.count(None) == 1
    r.review.assert_called_once()


def test_26_profile_isolation(tmp_path):
    a, b = pending(tmp_path), pending(tmp_path, Verdict.DETERIORATION)
    second(a)
    second(b, 3)
    a.runtime.finalize()
    b.runtime.finalize()
    assert a.runtime.checkpoint.generation["weights"]["voice"] == 1.05
    restored(b)
    assert a.runtime.safety_status()["profile"] != b.runtime.safety_status()["profile"]


def test_27_restart_after_reversal(tmp_path):
    r = pending(tmp_path, Verdict.DETERIORATION)
    second(r, 3)
    a = r.runtime
    a.finalize()
    a.checkpoint.save(a.q_agent)
    restored(engine(tmp_path, key=a.checkpoint.profile_id))


def test_28_manual_configuration(env):
    key = select(env.service)
    before = env.service.get(key)
    env.interact = lambda v, a: train(a, HEAD)
    assert main.main() == 0
    assert env.service.get(key) == before


def test_29_unique_confirmation(tmp_path):
    r = pending(tmp_path)
    second(r)
    a = r.runtime
    with patch.object(a.q_agent, "update", wraps=a.q_agent.update) as update:
        assert a.finalize() == 1
        assert a.finalize() is None
        update.assert_called_once()
    assert a.q_agent.epsilon == pytest.approx(.0995)


def test_30_period_boundary(tmp_path):
    r = pending(tmp_path)
    second(r)
    period = r.session.get_adaptive_snapshot()["reward_period"]
    assert period["interval"] == 1 and period["interval_samples"] == 4
    assert r.runtime.finalize() == 1


def test_policy_pending_is_explicit(tmp_path):
    r = engine(tmp_path, None)
    assert r.window() is None
    assert r.runtime.safety_status()["state"] == "policy_pending"
    assert r.executor.execute.call_count == 5
    restored(r)


def test_bounded_private_snapshots(tmp_path):
    r = engine(tmp_path)
    for i in range(80):
        r.runtime.set_adaptation_enabled(i % 2 == 1)
    snap = r.runtime.safety_status()
    assert len(snap["history"]) == 64
    snap["history"].clear()
    assert len(r.runtime.safety_status()["history"]) == 64


def test_expiration_during_fusion_rejects_stale_choice(tmp_path):
    r = pending(tmp_path)
    previous = r.executor.execute.call_count
    r.now = 60
    original = r.coordinator.fusion_engine.process_events

    def delayed(events):
        selected = original(events)
        r.now = 62
        return selected

    r.coordinator.fusion_engine.process_events = delayed
    r.say()
    assert r.executor.execute.call_count == previous
    restored(r)


def test_critical_verdict_disables_only_adaptation(tmp_path):
    r = pending(tmp_path, Verdict.CRITICAL)
    second(r)
    assert r.runtime.finalize() is None
    assert not r.runtime.safety_status()["enabled"]
    assert r.mode.is_active()
    restored(r)


def test_rejected_proposal_does_not_publish(tmp_path):
    r = engine(tmp_path)
    r.runtime.q_agent.choose_action.return_value = A.INCREASE_LIMB_WEIGHT
    with patch.object(r.runtime.action_applier, "apply") as apply:
        assert r.window() is None
        apply.assert_not_called()
    restored(r)


def test_source_disappears_before_evaluation(tmp_path):
    r = pending(tmp_path)
    second(r)
    r.runtime._available = lambda: ()
    assert r.runtime.finalize() is None
    restored(r)


def test_silent_restore_failure_blocks_input(tmp_path):
    r = pending(tmp_path)
    with patch.object(r.runtime.checkpoint.weights, "restore", return_value=None):
        r.now = 62
        with pytest.raises(UnsafeSystemStateError):
            r.say()
        assert r.mode.is_suspended()
        assert r.runtime.safety_status()["blocked"]
    r.mode.activate()
    restored(r)


def test_disabled_control_via_facade(tmp_path):
    from application.facade.zero_ui_application_facade import ZeroUIApplicationFacade

    r = pending(tmp_path)
    facade = object.__new__(ZeroUIApplicationFacade)
    facade._adaptive_runtime = r.runtime
    assert facade.adaptation_safety()["state"] == "provisional"
    assert facade.set_adaptation_enabled(False)["state"] == "disabled"
    assert r.mode.is_active()
    restored(r)
    assert facade.set_adaptation_enabled(True)["effective"]


def test_no_provider_never_confirms_provisional_at_shutdown(tmp_path):
    r = pending(tmp_path)
    with patch.object(r.runtime.checkpoint, "restore_generation", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            r.runtime.set_adaptation_enabled(False)
        with patch.object(r.runtime.checkpoint, "save") as save:
            status = main._persist(r.session, r.tracker, r.runtime.checkpoint.parameters,
                                   r.runtime.checkpoint.weights, r.runtime.q_agent,
                                   r.runtime.checkpoint, r.runtime)
            assert status == 3
            save.assert_not_called()
