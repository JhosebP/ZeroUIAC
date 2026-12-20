"""Fault injection at the publication, input and shutdown boundaries."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from unittest.mock import Mock, patch

import pytest

from tests.test_profile_execution import (
    Action, EventSource, StorageBusy, change, env, events, main, select, train, vision, voice,
)
from application.interaction.engine_resources import EngineResources
from modules.voice.microphone import MicrophoneStream


def snapshot(runtime):
    store = runtime.checkpoint
    return (runtime.q_agent.get_persistence_snapshot(), store.parameters.snapshot(),
            store.weights.snapshot(), store.generation)


def read_learning(env, key):
    path = env.paths.profile_root(key) / "adaptation/learning.json"
    return json.loads(path.read_bytes())


def marker(env):
    path = env.paths.root / "profiles/motor-state.json"
    return json.loads(path.read_bytes())["release_pending"]


@pytest.mark.parametrize("point", [
    "update", "decay_exploration", "confirm", "choose_action", "apply",
])
def test_failure_boundaries(env, point):
    key = select(env.service, ("voice", "head", "limb"))

    def exercise(v, r):
        # First confirm a nonempty generation. Then leave a weight adjustment pending.
        r.q_agent.choose_action = Mock(side_effect=[
            Action.INCREASE_HEAD_SENSITIVITY, Action.INCREASE_VOICE_WEIGHT,
            Action.INCREASE_LIMB_SENSITIVITY,
        ])
        events(r)
        r.step(force=True)
        events(r)
        r.step(force=True)
        assert r.checkpoint.weights.snapshot().voice == 1.05
        origin = r.checkpoint.generation
        assert origin["parameters"]["head_sensitivity_factor"] == 1.05
        assert origin["weights"]["voice"] == 1
        events(r)
        owner = {"confirm": r.checkpoint, "apply": r.action_applier}.get(point, r.q_agent)
        original = getattr(owner, point)
        after_commit = point in ("choose_action", "apply")
        expected = [origin]

        def fail(*args, **kwargs):
            if after_commit:
                expected[0] = r.checkpoint.generation
            original(*args, **kwargs)
            if point == "apply":
                r.checkpoint.weights.increase(EventSource.GESTURE)
            raise RuntimeError("injected " + point)

        with patch.object(owner, point, side_effect=fail):
            with pytest.raises(RuntimeError, match="injected"):
                r.step(force=True)
        before = snapshot(r)
        assert r._pending_id is None
        assert r.finalize() is None
        assert snapshot(r) == before
        assert before[3] == expected[0]
        assert before[0][1] == pytest.approx(.10 * .995 ** (2 if after_commit else 1))
        assert before[1].head_sensitivity_factor == 1.05
        assert before[1].limb_sensitivity_factor == 1
        assert before[2].gesture == 1
        assert before[2].voice == (1.05 if after_commit else 1)
        rows = {tuple(row["state"]): row["values"] for row in expected[0]["learning"]["q_table"]}
        assert {k: {a.value: value for a, value in row.items()}
                for k, row in before[0][0].items()} == rows
        r.system_mode_manager.suspend()
        r.system_mode_manager.activate()
        assert r.step(force=True) is None
        assert snapshot(r) == before
        env.expected = expected[0]

    env.interact = exercise
    assert main.main() == 2
    assert read_learning(env, key) == env.expected
    assert not marker(env)


def test_concurrent_evaluation_and_finalize_once(env):
    key = select(env.service)

    def exercise(v, r):
        train(r, Action.INCREASE_HEAD_WEIGHT)
        entered, proceed = Event(), Event()
        original = r.q_agent.update

        def paused(**kwargs):
            entered.set()
            assert proceed.wait(3)
            return original(**kwargs)

        with patch.object(r.q_agent, "update", side_effect=paused) as update, \
                patch.object(r.q_agent, "decay_exploration", wraps=r.q_agent.decay_exploration) as decay:
            with ThreadPoolExecutor(2) as pool:
                step = pool.submit(r.step, True)
                assert entered.wait(3)
                final = pool.submit(r.finalize)
                try:
                    assert not final.done()
                finally:
                    proceed.set()
                assert step.result(timeout=3).reward is not None
                assert final.result(timeout=3) is None
            update.assert_called_once()
            decay.assert_called_once()
        assert r.checkpoint.generation["weights"]["head"] == 1.05

    env.interact = exercise
    assert main.main() == 0
    data = read_learning(env, key)
    assert data["learning"]["epsilon"] == .0995
    assert data["weights"]["head"] == 1.05


def test_finalize_reward_failure_keeps_previous_generation(env, capsys):
    key = select(env.service)

    def fail(v, r):
        env.expected = r.checkpoint.generation
        train(r, Action.INCREASE_HEAD_SENSITIVITY)
        r.reward_calculator.calculate = Mock(side_effect=RuntimeError("terminal reward"))

    env.interact = fail
    assert main.main() == 2
    assert "Evaluación adaptativa incompleta" in capsys.readouterr().out
    assert read_learning(env, key) == env.expected
    assert not marker(env)
    main.MouseController.return_value.stop_drag.assert_called_once()


def test_background_failure_after_confirm_does_not_repeat(env, monkeypatch):
    key = select(env.service)
    compose = main.AdaptiveRuntimeController
    failed = Event()

    def fast_poll(**kw):
        kw["worker_poll_seconds"] = .02
        return compose(**kw)

    monkeypatch.setattr(main, "AdaptiveRuntimeController", fast_poll)

    def exercise(v, r):
        train(r, Action.INCREASE_HEAD_SENSITIVITY)

        def fail(action):
            failed.set()
            raise RuntimeError("worker apply")

        r.action_applier.apply = fail
        r._last_adaptation_time -= 31
        assert failed.wait(3)

    env.interact = exercise
    assert main.main() == 2
    assert "worker apply" in env.runs[0].get_last_error()
    data = read_learning(env, key)
    assert data["learning"]["epsilon"] == .0995
    assert data["parameters"]["head_sensitivity_factor"] == 1.05
    assert not marker(env)


def test_generation_has_no_mutable_alias(env):
    key = select(env.service)

    def exercise(v, r):
        train(r, Action.INCREASE_HEAD_WEIGHT)
        assert r.finalize() is not None
        env.expected = r.checkpoint.generation
        r.checkpoint.generation["learning"]["q_table"].clear()
        r.q_agent.decay_exploration()
        r.checkpoint.weights.increase(EventSource.HEAD)
        r.checkpoint.parameters.apply(Action.INCREASE_HEAD_SENSITIVITY)

    env.interact = exercise
    assert main.main() == 0
    assert read_learning(env, key) == env.expected


def test_mic_stop_failure_is_not_success(env, capsys):
    select(env.service)
    voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("mic release")
    assert main.main() == 4
    assert marker(env)
    assert "liberación de micrófono sin confirmar" in capsys.readouterr().out
    main.MouseController.return_value.stop_drag.assert_called_once()
    main.AnnotationOverlay.return_value.stop.assert_called_once()
    main.ZoomService.return_value.close.assert_called_once()
    assert main.main(unassigned=True) == 1


def test_native_mic_attempts_close_after_stop_error():
    mic = MicrophoneStream()
    stream = mic.stream = Mock()
    stream.stop.side_effect = RuntimeError("native stop")
    with pytest.raises(RuntimeError, match="native stop"):
        mic.stop()
    mic.stop()
    stream.close.assert_called_once()


@pytest.mark.parametrize("component", ["face", "hand", "keyboard", "overlay", "dictation", "zoom"])
def test_partial_composition(env, component):
    key = select(env.service, ("voice", "limb", "head"))
    calls = {
        "face": vision.FaceTracker, "hand": vision.HandTracker,
        "keyboard": main.KeyboardController, "overlay": main.AnnotationOverlay.return_value.start,
        "dictation": main.DictationRecognizer, "zoom": main.ZoomService,
    }

    def fail(*args, **kwargs):
        assert marker(env)
        with pytest.raises(StorageBusy):
            change(env.service, "select", None)
        raise RuntimeError("compose " + component)

    calls[component].side_effect = fail
    assert main.main() == 1
    assert not marker(env)
    assert not list(env.paths.profile_root(key).rglob("*.json"))
    main.MouseController.return_value.stop_drag.assert_called_once()
    if component == "zoom":
        main.MagnificationController.return_value.close.assert_called_once()
    else:
        main.ZoomService.return_value.close.assert_called_once()
    if component not in ("keyboard", "zoom"):
        main.AnnotationOverlay.return_value.stop.assert_called_once()
    if component == "hand":
        vision.FaceTracker.return_value.close.assert_called_once()
    voice.MicrophoneStream.assert_not_called()


def test_multiple_errors_do_not_skip_drag_or_hide_original(env, capsys):
    select(env.service)
    mouse = main.MouseController.return_value
    mouse.held = True

    def release():
        mouse.held = False

    mouse.stop_drag.side_effect = release
    env.interact = Mock(side_effect=RuntimeError("interaction fault"))
    voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("mic fault")
    main.AnnotationOverlay.return_value.stop.side_effect = RuntimeError("overlay fault")
    main.ZoomService.return_value.close.side_effect = RuntimeError("zoom fault")
    assert main.main() == 4
    assert not mouse.held and marker(env)
    output = capsys.readouterr().out
    for name in ("Error de ejecución", "liberación de micrófono", "superposición", "zoom"):
        assert name in output
    assert " fault" not in output
    assert "ZeroUI-AC finalizado." not in output


def test_slow_worker_keeps_real_lease_until_exit(env):
    other = select(env.service)
    select(env.service)
    waiting, finish, released = Event(), Event(), Event()

    def delay():
        waiting.set()
        finish.wait(8)

    voice.MicrophoneStream.return_value.stop.side_effect = delay
    main.MouseController.return_value.stop_drag.side_effect = released.set
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(main.main)
        try:
            assert waiting.wait(3) and released.wait(4)
            assert not task.done() and marker(env)
            with pytest.raises(StorageBusy):
                with env.service.lifecycle._lease.exclusive(wait=False):
                    pytest.fail("premature lease release")
            with pytest.raises(StorageBusy):
                change(env.service, "select", other)
            assert main.main() == main.main(unassigned=True) == 1
        finally:
            finish.set()
        assert task.result(timeout=3) == 4
    with env.service.lifecycle._lease.exclusive(wait=False):
        assert marker(env)


def test_repeated_cleanup_does_not_repeat_calls():
    scope = EngineResources()
    scope.mouse, scope.overlay = Mock(), Mock()
    scope.close()
    scope.close()
    scope.mouse.stop_drag.assert_called_once()
    scope.overlay.stop.assert_called_once()


def test_worker_and_release_errors_reported_together(env, capsys):
    select(env.service)
    mic = voice.MicrophoneStream.return_value
    mic.start.side_effect = RuntimeError("worker startup")
    mic.stop.side_effect = RuntimeError("worker release")
    assert main.main() == 4
    output = capsys.readouterr().out
    assert "Error del trabajador de voz" in output and "liberación de micrófono" in output
    assert "worker startup" not in output and "worker release" not in output
    assert marker(env)
    main.MouseController.return_value.stop_drag.assert_called_once()
    vision.FaceTracker.return_value.close.assert_called_once()


def test_release_failure_does_not_hide_persistence_failure(env, capsys):
    select(env.service)
    voice.MicrophoneStream.return_value.stop.side_effect = RuntimeError("release lost")

    def fail(v, r):
        r.checkpoint.save = Mock(side_effect=RuntimeError("save lost"))

    env.interact = fail
    assert main.main() == 4
    output = capsys.readouterr().out
    assert "liberación de micrófono" in output and "ADVERTENCIA AL GUARDAR" in output
    assert "release lost" not in output and "save lost" not in output
    assert "Q-learning guardado." not in output
    assert marker(env)


def test_independent_cleanup_for_partial_camera_setup(monkeypatch):
    from contextlib import ExitStack
    service = object.__new__(vision.MultimodalVisionService)
    service._resources = ExitStack()
    service.consent = Mock()
    camera = Mock()
    camera.isOpened.return_value = False
    camera.set.side_effect = RuntimeError("camera configuration")
    monkeypatch.setattr(vision.cv2, "VideoCapture", Mock(return_value=camera))
    destroy = Mock()
    monkeypatch.setattr(vision.cv2, "destroyAllWindows", destroy)
    with pytest.raises(RuntimeError, match="camera configuration"):
        service.run()
    service.close()
    service.close()
    camera.release.assert_called_once()
    destroy.assert_called_once()


def test_magnifier_release_failure_keeps_marker(env):
    select(env.service)
    main.MagnificationController.return_value.release_errors = [RuntimeError("native release")]
    assert main.main() == 4
    assert marker(env)
    main.MouseController.return_value.stop_drag.assert_called_once()


def test_native_mic_double_failure_preserves_both_causes():
    mic = MicrophoneStream()
    stream = mic.stream = Mock()
    stream.stop.side_effect = RuntimeError("stop failed")
    stream.close.side_effect = RuntimeError("close failed")
    with pytest.raises(RuntimeError, match="stop failed.*close failed"):
        mic.stop()


def test_closing_bars_processing_but_preserves_final_reward(env):
    select(env.service)

    def exercise(v, r):
        train(r, Action.INCREASE_VOICE_WEIGHT)
        r.system_mode_manager.begin_close()
        with r.system_mode_manager.processing() as active:
            assert not active
        assert r.step(force=True) is None

    env.interact = exercise
    assert main.main() == 0
    assert env.runs[0].q_agent.epsilon == .0995
    assert env.runs[0].checkpoint.weights.snapshot().voice == 1.05
