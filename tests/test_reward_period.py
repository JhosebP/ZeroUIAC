"""H-02-R. Synthetic event boundaries with real profile checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest

from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from tests.test_signal_integrity import personal


@pytest.fixture(autouse=True)
def no_timer():
    with patch("application.interaction.multimodal_coordinator.threading.Timer"):
        yield


def commands(r, start, count=5, gap=1):
    for i in range(count):
        r.now = start + i * gap
        r.say()


def begin(root, start=24, direction=None):
    r = personal(root)
    commands(r, start)
    if direction is not None:
        r.now = 29
        r.move(direction)
    r.now = 30
    r.first = r.runtime.step()
    assert r.first.changed
    calc = r.runtime.reward_calculator
    calc.calculate = Mock(wraps=calc.calculate)
    return r


def period(r):
    return r.session.get_adaptive_snapshot()["reward_period"]


def evaluate(r):
    r.now = 60
    a = r.runtime
    result = a.step()
    context = a.reward_calculator.calculate.call_args.args[0]
    saved = a.checkpoint.generation["learning"]
    assert saved["epsilon"] == pytest.approx(.0995)
    row = next(row for row in saved["q_table"] if tuple(row["state"]) == r.first.state_key)
    return context, result.reward, row["values"][r.first.action.value], result.state_key


def test_opposite_predecessors_same_confirmed_value(tmp_path):
    rows = []
    for sign in (1, -1):
        r = begin(tmp_path, direction=sign)
        r.now = 30.5
        r.move(1)
        commands(r, 31)
        rows.append((r.first.state_key, evaluate(r)))
    assert rows[0] == rows[1]
    context, reward, q, _ = rows[0][1]
    assert context.correction_rate == 0
    assert (reward, q) == (1, .2)


def test_different_gaps_only_affect_session_fatigue(tmp_path):
    rows = []
    for start in (1, 25):
        r = begin(tmp_path, start)
        commands(r, 31)
        assert period(r)["interval_samples"] == 4
        rows.append(evaluate(r))
    assert [row[0].latency_seconds for row in rows] == [1, 1]
    assert [row[0].fatigue_level for row in rows] == [.0593, 0]
    assert [row[1] for row in rows] == [.941, 1]
    assert [row[2] for row in rows] == pytest.approx([.1882, .2])


def test_equal_fatigue_and_different_previous_spacing(tmp_path):
    results = []
    for start, gap in ((21, 2), (25, 1)):
        r = personal(tmp_path)
        commands(r, start, gap=gap)
        r.now = 30
        r.first = r.runtime.step()
        calc = r.runtime.reward_calculator
        calc.calculate = Mock(wraps=calc.calculate)
        commands(r, 31)
        results.append((r.first.state_key, evaluate(r)))
    assert results[0] == results[1]


def test_first_observations_and_cumulative_history(tmp_path):
    r = begin(tmp_path, direction=-1)
    r.now = 31
    r.move(1)
    assert period(r)["vectors"] == 1 and period(r)["corrections"] == 0
    assert r.tracker.snapshot()["correction_events"] == 1
    r.now = 32
    r.say()
    assert period(r)["interval_samples"] == 0
    history = r.session.get_snapshot()
    assert history["metrics"]["action_interval_samples"] == 5
    assert history["metrics"]["movement_samples"] == 2
    assert "reward_period" not in history
    assert "reward_period" not in r.session.end_session()


def test_real_reversal_inside_period(tmp_path):
    results = []
    for sign in (1, -1):
        r = begin(tmp_path, direction=-1)
        r.now = 30.5
        r.move(1)
        r.move(sign)
        commands(r, 31)
        results.append(evaluate(r))
    assert [result[0].correction_rate for result in results] == [0, .5]
    assert results[1][1] < results[0][1]
    assert results[1][2] < results[0][2]


def test_true_intervals_inside_period(tmp_path):
    r = begin(tmp_path)
    commands(r, 31, gap=3)
    ctx, reward, _, _ = evaluate(r)
    assert ctx.latency_seconds == 3
    assert reward == round(.5 - ctx.fatigue_level, 3)


def test_switch_only_between_local_sources(tmp_path):
    r = begin(tmp_path, direction=1)
    commands(r, 31)
    assert period(r)["switches"] == 0
    assert r.session.get_snapshot()["metrics"]["user_channel_switches"] == 2
    r.now = 36
    r.move(1)
    assert evaluate(r)[0].switch_rate == 2


def test_absolute_positions_and_variability(tmp_path):
    r = personal(tmp_path)

    r.mouse.move_to.return_value = True

    def move(x):
        r.event(InteractionEvent(EventSource.LIMB, EventType.CURSOR_MOVE,
                                 payload={"mode": "absolute", "x": x, "y": 0}))

    commands(r, 24)
    move(20)
    move(10)
    r.now = 30
    r.runtime.step()
    r.now = 31
    move(50)
    assert period(r)["vectors"] == 0
    move(51)
    assert period(r)["vectors"] == 1 and period(r)["corrections"] == 0
    move(50)
    assert period(r)["corrections"] == 1
    m = r.session.get_snapshot()["metrics"]
    assert m["movement_samples"] == 4 and m["movement_variability"] > 0


def test_successive_periods_are_independent(tmp_path):
    r = begin(tmp_path)
    r.now = 31
    r.move(-1)
    commands(r, 32)
    first = period(r)
    evaluate(r)
    assert period(r)["id"] != first["id"]
    assert period(r)["vectors"] == period(r)["interval_samples"] == 0
    r.now = 61
    r.move(1)
    commands(r, 62)
    assert r.runtime.finalize() is not None
    assert r.runtime.reward_calculator.calculate.call_args.args[0].correction_rate == 0
    assert r.runtime.q_agent.epsilon == pytest.approx(.1 * .995 ** 2)


def test_prepublication_event_waiting_for_admission(tmp_path):
    r = personal(tmp_path)
    commands(r, 24)
    r.now = 30
    entered, release, attempted = Event(), Event(), Event()
    apply = r.runtime.action_applier.apply
    earlier = InteractionEvent(EventSource.VOICE, EventType.ACTION, SystemAction.COPY,
                               timestamp=29.9)

    def delayed(action):
        entered.set()
        assert release.wait(4)
        return apply(action)

    def publish():
        attempted.set()
        r.bus.publish(earlier)
        r.coordinator._flush()

    r.runtime.action_applier.apply = delayed
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(r.runtime.step)
        try:
            assert entered.wait(3)
            late = pool.submit(publish)
            assert attempted.wait(3) and not late.done()
        finally:
            release.set()
        assert first.result().changed
        late.result()
    commands(r, 31)
    assert not r.session.signal_snapshot()["eligible"]
    assert r.runtime.finalize() is None
    assert r.runtime.q_agent.epsilon == .1


@pytest.mark.parametrize("end,start,accepted", [
    (60, 30, False), (60, 30.001, True), (61, 31, False),
    (61, 31.001, True), (61.001, 32, False),
])
def test_limits(tmp_path, end, start, accepted):
    r = begin(tmp_path)
    commands(r, start)
    r.now = end
    assert (r.runtime.step() is not None) == accepted
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995 if accepted else .1)


def test_resume_drops_period_and_references(tmp_path):
    r = begin(tmp_path)
    r.now = 31
    r.move(-1)
    r.mode.suspend()
    r.mode.activate()
    assert "reward_period" not in r.session.get_adaptive_snapshot()
    assert r.parameters.snapshot().head_sensitivity_factor == 1
    assert r.runtime.step() is None
    commands(r, 32)
    r.now = 61
    assert r.runtime.step().reward is None
    r.move(1)
    assert period(r)["corrections"] == 0


def test_finalize_waiting_on_evaluation(tmp_path):
    r = begin(tmp_path)
    commands(r, 31)
    r.now = 60
    entered, release = Event(), Event()
    calc = r.runtime.reward_calculator
    original = calc.calculate

    def wait(ctx):
        entered.set()
        assert release.wait(4)
        return original(ctx)

    calc.calculate = wait
    with ThreadPoolExecutor(2) as pool:
        step = pool.submit(r.runtime.step)
        try:
            assert entered.wait(3)
            final = pool.submit(r.runtime.finalize)
        finally:
            release.set()
        assert step.result().reward == 1
        assert final.result() is None
    assert original.call_count == 1
    assert r.runtime.q_agent.epsilon == pytest.approx(.0995)


def test_isolation_and_insufficient_followup(tmp_path):
    a, b = begin(tmp_path), begin(tmp_path)
    assert a.runtime.checkpoint.profile_id != b.runtime.checkpoint.profile_id
    commands(a, 31)
    assert period(b)["interval_samples"] == 0
    evaluate(a)
    confirmed = a.runtime.checkpoint.generation
    commands(a, 61, count=4)
    assert a.runtime.finalize() is None
    assert a.runtime.checkpoint.generation == confirmed
    assert a.parameters.snapshot().head_sensitivity_factor == 1.05
    assert b.runtime.q_agent.epsilon == .1


def test_open_drag_prevents_publication(tmp_path):
    r = personal(tmp_path)
    commands(r, 24)
    r.now = 29
    r.say("arrastrar")
    r.now = 30
    assert r.runtime.step() is None
    r.runtime.q_agent.choose_action.assert_not_called()
    assert "reward_period" not in r.session.get_adaptive_snapshot()
    assert r.parameters.snapshot().head_sensitivity_factor == 1


def test_changed_cut_during_apply_discards_adjustment(tmp_path):
    r = personal(tmp_path)
    commands(r, 24)
    apply = r.runtime.action_applier.apply

    def interrupted(action):
        changed = apply(action)
        r.session.observe("audio_block")
        return changed

    r.runtime.action_applier.apply = interrupted
    r.now = 30
    assert r.runtime.step() is None
    assert r.runtime._pending_id is None
    assert r.parameters.snapshot().head_sensitivity_factor == 1
    assert r.runtime.q_agent.epsilon == .1
    assert "reward_period" not in r.session.get_adaptive_snapshot()
