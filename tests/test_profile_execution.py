"""ZERO-DEV-004: real composition and persistence, synthetic devices only."""
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

import main
from application.interaction import multimodal_vision_service as vision
from application.interaction import voice_control_service as voice
from application.profiles.profile_service import ProfileService
from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.persistence.json_repository import InvalidDocument, StorageBusy, StorageConflict
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.adaptive_actions import AdaptiveAction as Action
from modules.adaptation.adaptive_channel_weights import AdaptiveChannelWeights
from modules.adaptation.adaptive_parameters import AdaptiveParametersManager
from modules.adaptation.profile_learning import ProfileLearning
from modules.adaptation.q_learning_agent import QLearningAgent


def change(service, method, *args, **kwargs):
    return getattr(service, method)(*args, revision=service.snapshot().revision, **kwargs)


def select(service, channels=("head", "voice")):
    key = change(service, "create", "Synthetic", "manual").profile_id
    change(service, "configure_manual", key, channels, sensitivity_x=3, sensitivity_y=4,
           dead_zone=1.5, microphone_gain=1.75, microphone_sample_rate=22050,
           selected_limb="izquierda", neutral={"yaw": 5, "pitch": 2, "roll": 0})
    change(service, "select", key)
    return key


def documents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def env(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from application.security.consent import Consent

    @contextmanager
    def synthetic(context, visual):
        result.consent = Consent(context, visual)
        result.consent.request(lambda device: True)
        yield result.consent

    monkeypatch.setattr(main, "authorize", synthetic)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(main, "__file__", str(tmp_path / "synthetic.py"))
    paths = StoragePaths()
    service = ProfileService()
    result = SimpleNamespace(paths=paths, service=service, runs=[], interact=lambda v, r: None)
    for name in ("MouseController", "KeyboardController", "TextInputController",
                 "MagnificationController", "AnnotationOverlay", "AudioFeedbackService",
                 "DictationRecognizer", "LocalApiServer", "ZoomService"):
        monkeypatch.setattr(main, name, Mock())
    monkeypatch.setattr(main, "build_local_api", Mock(return_value=(None, None)))
    monkeypatch.setattr(vision, "FaceTracker", Mock())
    monkeypatch.setattr(vision, "HandTracker", Mock())
    monkeypatch.setattr(vision.cv2, "VideoCapture", Mock(side_effect=AssertionError("camera")))
    monkeypatch.setattr(voice, "VoiceRecognizer", Mock())
    microphone = Mock()
    monkeypatch.setattr(voice, "MicrophoneStream", microphone)
    start = voice.VoiceControlService.start

    def start_voice(instance):
        def silence():
            instance.stop_event.wait(0.01)

        microphone.return_value.read.side_effect = silence
        start(instance)

    monkeypatch.setattr(voice.VoiceControlService, "start", start_voice)
    runtime = main.AdaptiveRuntimeController

    def compose(**kwargs):
        # Keep the production policy and availability logic in the engine.
        current = runtime(**kwargs)
        result.runs.append(current)
        return current

    monkeypatch.setattr(main, "AdaptiveRuntimeController", compose)
    monkeypatch.setattr(vision.MultimodalVisionService, "run",
                        lambda self, **kw: result.interact(self, result.runs[-1]))
    yield result
    vision.cv2.VideoCapture.assert_not_called()


def events(runtime, failures=0):
    # The device-free engine fixture supplies technical results, but uses the
    # real scorer and ties each reported use to the selected event.
    from modules.multimodal.priority_resolver import PriorityResolver, observe_weights

    session = runtime.session_manager
    applier = runtime.action_applier
    resolver = PriorityResolver(applier.channel_weights)
    revision = runtime.system_mode_manager.settings_revision
    channels = session.signal_snapshot()["channels"]

    def result(event, stage):
        scores = {}
        with observe_weights(lambda candidate, weight: scores.update({id(candidate): weight})):
            assert resolver.resolve([event])[0] is event
        source = event.source.value
        session.observe(stage, source, event.action.value if event.action else None)
        session.parameter_used(session.evidence_token(), source, scores[id(event)],
                               event=event, stage=stage, revision=revision)
        if event.action:
            session.record_event(event)

    for source in ("head", "limb"):
        if source in channels:
            factor = getattr(applier.parameters_manager.snapshot(), source + "_sensitivity_factor")
            result(InteractionEvent(EventSource(source), EventType.CURSOR_MOVE,
                                    payload={"adaptive_factor": factor, "adaptive_revision": revision}),
                   "cursor_accepted")
    for i in range(6):
        if "limb" in channels:
            result(InteractionEvent(EventSource.GESTURE, EventType.ACTION, SystemAction.DRAW),
                   "overlay_applied")
        ok = i >= failures
        runtime.interaction_outcome_tracker.record_action_result(SystemAction.COPY, ok)
        result(InteractionEvent(EventSource.VOICE, EventType.ACTION, SystemAction.COPY),
               "action_ok" if ok else "action_failed")


def train(runtime, action):
    runtime.q_agent.choose_action = Mock(return_value=action)
    events(runtime)
    assert runtime.step(force=True).action == action
    events(runtime)  # Final reward is calculated by stop().


def test_two_engines_restart_and_history(env):
    s, paths = env.service, env.paths
    for path in (paths.calibration, paths.learning, paths.sessions / "old.json"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"historical sentinel")
    before = documents(paths.unassigned)
    a = select(s)

    def first(v, r):
        assert not r.q_agent.get_q_table_snapshot() and r.q_agent.epsilon == .10
        assert (v.head_mapper.sensitivity_x, v.head_mapper.sensitivity_y, v.head_mapper.dead_zone) == (3, 4, 1.5)
        assert (v.profile.neutral_yaw, v.profile.neutral_pitch) == (5, 2)
        assert v.hand_tracker is None
        voice.MicrophoneStream.assert_called_with(sample_rate=22050, gain=1.75)
        voice.VoiceRecognizer.assert_called_with(sample_rate=22050)
        main.DictationRecognizer.assert_called_with(sample_rate=22050)
        with pytest.raises(StorageBusy):
            change(s, "select", None)
        r.system_mode_manager.suspend()
        with pytest.raises(StorageBusy):
            change(s, "select", None)
        r.system_mode_manager.activate()
        r.step(force=True)
        v.calibration.calibrate_neutral([dict(yaw=7, pitch=1, roll=2)])
        v.calibration.calibrate_cervical_range([dict(yaw=9, pitch=2)])
        env.old = v.calibration
        train(r, Action.INCREASE_HEAD_SENSITIVITY)

    env.interact = first
    assert main.main() == 0
    with pytest.raises(StorageConflict):
        env.old.set_selected_limb("derecha")
    assert s.get(a).calibration.neutral_yaw == 7
    assert s.get(a).calibration.sensitivity_x == 3
    root_a = paths.profile_root(a)
    a_bytes = documents(root_a)
    b = select(s, ("voice", "limb"))

    def second(v, r):
        assert v.face_tracker is None
        v.hand_tracker.get_selected_hand.return_value = None
        v.process_frame(Mock())
        assert v.hand_tracker.get_selected_hand.call_args.args[1] == "izquierda"
        assert r.q_agent.get_persistence_snapshot() == ({}, .10)
        assert r.checkpoint.parameters.snapshot().head_sensitivity_factor == 1
        assert set(r.checkpoint.weights.snapshot().as_dict().values()) == {1}
        train(r, Action.INCREASE_GESTURE_WEIGHT)

    env.interact = second
    assert main.main() == 0
    assert documents(root_a) == a_bytes
    b_bytes = documents(paths.profile_root(b))
    change(s, "select", a)

    def third(v, r):
        assert v.profile.neutral_yaw == 7
        assert r.q_agent is not env.runs[0].q_agent
        assert r.q_agent.get_persistence_snapshot() == env.runs[0].q_agent.get_persistence_snapshot()
        assert r.q_agent.epsilon == pytest.approx(.0995)
        assert r.q_agent.get_q_table_snapshot() != env.runs[1].q_agent.get_q_table_snapshot()
        assert r.checkpoint.parameters.snapshot().head_sensitivity_factor == 1.05
        assert r.checkpoint.weights.snapshot().gesture == 1

    env.interact = third
    assert main.main() == 0
    assert documents(paths.profile_root(b)) == b_bytes
    assert documents(paths.unassigned) == before
    for key, count in ((a, 2), (b, 1)):
        sessions = list((paths.profile_root(key) / "sessions").glob("*.json"))
        assert len(sessions) == count
        for path in sessions:
            data = json.loads(path.read_bytes())
            assert data["profile_id"] == str(key) and data["session_id"] == path.stem
            assert {"correction_events", "drag_attempts", "channel_switches", "error_events",
                    "duration_seconds", "total_events", "action_events"} <= data["metrics"].keys()
            assert "fatigue" in data


def test_assisted_and_disabled_channels(env):
    s = env.service
    key = change(s, "create", "Test", "assisted").profile_id
    for yaw in (11, 22):
        change(s, "begin_assisted", key)
        change(s, "choose_assisted_channels", key, ["voice", "head"], ["voice", "head"])
        change(s, "record_assisted_pose", key, [dict(yaw=yaw, pitch=0, roll=0)])
        change(s, "configure_assisted_voice", key, 2, 16000)
        change(s, "verify_assisted", key)
        if yaw == 11:
            change(s, "confirm_assisted", key)
            change(s, "select", key)

    def inspect(v, r):
        assert v.profile.neutral_yaw == 11
        v._process_limb = Mock(side_effect=AssertionError("disabled limb"))
        v.face_tracker.get_landmarks.return_value = []
        v.head_pose.estimate = Mock(return_value=dict(yaw=11, pitch=0, roll=0))
        v.head_mapper.calculate = Mock(return_value=(0, 0))
        v.process_frame(SimpleNamespace(shape=(480, 640)))
        assert v.head_mapper.calculate.call_args.args == (11, 0, 11, 0)

    env.interact = inspect
    assert main.main() == 0
    assert s.get(key).draft.calibration.neutral_yaw == 22


def test_voice_only_and_explicit_history(env, monkeypatch):
    key = select(env.service, ("voice",))
    with monkeypatch.context() as patch:
        def start(service):
            service.thread = Mock()
            service.thread.is_alive.side_effect = [KeyboardInterrupt, False]
        patch.setattr(voice.VoiceControlService, "start", start)
        assert main.main() == 0
    vision.FaceTracker.assert_not_called()
    vision.HandTracker.assert_not_called()
    old = documents(env.paths.profile_root(key))
    assert main.main(unassigned=True) == 0
    assert documents(env.paths.profile_root(key)) == old
    assert env.paths.learning.exists() and list(env.paths.sessions.glob("*.json"))


def test_incomplete_action_is_not_committed(env):
    key = select(env.service, ("voice", "limb"))

    def pending(v, r):
        r.q_agent.choose_action = Mock(return_value=Action.INCREASE_LIMB_WEIGHT)
        events(r)
        assert r.step(force=True).changed
        assert r.checkpoint.weights.snapshot().limb == 1.05

    env.interact = pending
    assert main.main() == 0
    document = json.loads((env.paths.profile_root(key) / "adaptation/learning.json").read_bytes())
    assert document["weights"]["limb"] == 1
    assert document["learning"]["epsilon"] == .10


def learning(paths, key):
    return ProfileLearning(paths, key, AdaptiveParametersManager(), AdaptiveChannelWeights())


def test_complete_generation_conflict_and_recovery(env):
    key = select(env.service)
    agent = QLearningAgent()
    store, stale = learning(env.paths, key), learning(env.paths, key)
    second = QLearningAgent()
    assert not store.load(agent) and not stale.load(second)
    store.parameters.apply(Action.INCREASE_HEAD_SENSITIVITY)
    store.parameters.apply(Action.DECREASE_LIMB_SENSITIVITY)
    for source in store.weights.SUPPORTED_SOURCES:
        store.weights.increase(source)
    agent.decay_exploration()
    store.confirm(agent)
    store.save(agent)
    with pytest.raises(StorageConflict):
        stale.save(second)
    original = store.store.path.read_bytes()
    agent.decay_exploration()
    store.weights.increase(EventSource.VOICE)
    store.confirm(agent)
    store.save(agent)
    store.store.path.write_bytes(b"broken")
    other = learning(env.paths, key)
    agent = QLearningAgent()
    assert other.load(agent)
    assert store.store.path.read_bytes() == original
    assert agent.epsilon == pytest.approx(.0995)
    assert other.parameters.snapshot().head_sensitivity_factor == 1.05
    assert other.parameters.snapshot().limb_sensitivity_factor == .95
    assert set(other.weights.snapshot().as_dict().values()) == {1.05}


@pytest.mark.parametrize("damage", ["invalid", "wrong_id", "weight", "factor", "epsilon", "missing"])
def test_damaged_individual_learning_blocks_before_actuators(env, damage):
    key = select(env.service)
    store = learning(env.paths, key)
    agent = QLearningAgent()
    store.load(agent)
    store.save(agent)
    path = store.store.path
    data = json.loads(path.read_bytes())
    if damage == "wrong_id":
        data["profile_id"] = str(uuid4())
    elif damage == "weight":
        data["weights"]["head"] = 1.01
    elif damage == "factor":
        data["parameters"]["limb_sensitivity_factor"] = 2
    elif damage == "epsilon":
        data["learning"]["epsilon"] = None
    elif damage == "missing":
        del data["learning"]["q_table"]
    raw = b"broken" if damage == "invalid" else json.dumps(data).encode()
    path.write_bytes(raw)
    agent.decay_exploration()
    with pytest.raises(InvalidDocument):
        store.load(agent)
    assert agent.epsilon == pytest.approx(.0995)
    assert main.main() == 1
    assert path.read_bytes() == raw and not env.paths.unassigned.exists()
    main.MouseController.assert_not_called()
    voice.MicrophoneStream.assert_not_called()


@pytest.mark.parametrize("target", ["learning.json", "sessions"])
def test_write_error_after_release(env, monkeypatch, capsys, target):
    select(env.service)
    original = os.replace
    attempts = []

    def fail(source, path):
        if path.name == target or path.parent.name == target:
            main.MouseController.return_value.stop_drag.assert_called_once()
            attempts.append(path)
            with pytest.raises(StorageBusy):
                change(env.service, "select", None)
            raise PermissionError("injected")
        return original(source, path)

    monkeypatch.setattr(os, "replace", fail)
    assert main.main() == 3 and attempts
    assert not json.loads((env.paths.root / "profiles/motor-state.json").read_bytes())["release_pending"]
    output = capsys.readouterr().out
    if target == "learning.json":
        assert "Q-learning guardado." not in output
    else:
        assert "Advertencia persistencia" in output


def test_calibration_conflict(env):
    key = select(env.service)

    def conflict(v, r):
        registry = env.service.snapshot()
        registry.selected_id = None
        env.service.repository.save(registry)
        with pytest.raises(StorageConflict):
            v.calibration.calibrate_neutral([dict(yaw=99, pitch=1, roll=0)])
        assert v.profile.neutral_yaw == 5

    env.interact = conflict
    assert main.main() == 0
    assert env.service.get(key).calibration.neutral_yaw == 5


def test_nonterminal_checkpoint_survives_suspension(env):
    key = select(env.service, ("voice", "limb"))

    def sequence(v, r):
        r.q_agent.choose_action = Mock(side_effect=[
            Action.INCREASE_VOICE_WEIGHT, Action.INCREASE_LIMB_SENSITIVITY,
        ])
        events(r)
        assert r.step(force=True).changed
        events(r)
        assert r.step(force=True).changed
        assert r.checkpoint.parameters.snapshot().limb_sensitivity_factor == 1.05
        r.system_mode_manager.suspend()
        r.system_mode_manager.activate()
        assert r.step(force=True) is None
        assert r.checkpoint.parameters.snapshot().limb_sensitivity_factor == 1
        assert r.checkpoint.weights.snapshot().voice == 1.05

    env.interact = sequence
    assert main.main() == 0
    store = learning(env.paths, key)
    agent = QLearningAgent()
    assert store.load(agent)
    assert agent.epsilon == pytest.approx(.0995)
    assert store.weights.snapshot().voice == 1.05
    assert store.parameters.snapshot().limb_sensitivity_factor == 1


def test_unavailable_session_directory_prevents_composition(env):
    root = env.paths.profile_root(select(env.service))
    root.mkdir()
    (root / "sessions").write_bytes(b"not a directory")
    assert main.main() == 1
    main.MouseController.assert_not_called()
    assert not env.paths.unassigned.exists()


def test_failed_voice_prevents_visual_actions(env):
    select(env.service)
    voice.MicrophoneStream.return_value.start.side_effect = RuntimeError("synthetic")
    env.interact = Mock()
    assert main.main() == 1
    env.interact.assert_not_called()
    main.MouseController.return_value.stop_drag.assert_called_once()


def test_pending_release_blocks_both_modes(env):
    select(env.service)
    main.MouseController.return_value.stop_drag.side_effect = RuntimeError("synthetic")
    assert main.main() == 4
    assert main.main() == 1
    assert main.main(unassigned=True) == 1
    assert len(env.runs) == 1
    assert not env.paths.unassigned.exists()


def test_catalog_recovery_does_not_open_either_store(env):
    key = select(env.service)
    path = env.paths.root / "profiles/registry.json"
    path.write_bytes(b"broken")
    assert env.service.snapshot().recovery_id
    assert main.main() == main.main() == 1
    assert not env.paths.profile_root(key).exists() and not env.paths.unassigned.exists()
    change(env.service, "select", key)
    assert main.main() == 0
    assert not env.paths.unassigned.exists()


def test_profile_session_rejects_different_owner(env):
    from application.profiles.execution_context import ProfileSessions
    key = select(env.service)
    assert main.main() == 0
    store = ProfileSessions(env.paths, key, None)
    session_id, = store.list_session_ids()
    value = store.load(session_id)
    assert value["profile_id"] == str(key)
    value["profile_id"] = str(uuid4())
    (store.base_directory / f"{session_id}.json").write_text(json.dumps(value), encoding="utf8")
    with pytest.raises(InvalidDocument):
        store.load(session_id)


def test_marker_failure_prevents_start_and_publication(env, monkeypatch):
    key = select(env.service)
    original = os.replace

    def fail(source, path):
        if path.name == "motor-state.json":
            raise PermissionError("injected")
        return original(source, path)

    monkeypatch.setattr(os, "replace", fail)
    assert main.main() == 1
    voice.MicrophoneStream.assert_not_called()
    assert not list(env.paths.profile_root(key).rglob("*.json"))
    assert not env.paths.unassigned.exists()


def test_cross_agent_write_rejected(env):
    key = select(env.service)
    first = learning(env.paths, key)
    first.load(QLearningAgent())
    other = QLearningAgent()
    with pytest.raises(InvalidDocument):
        first.confirm(other)
    with pytest.raises(InvalidDocument):
        first.save(other)
    assert not first.store.path.exists()


@pytest.mark.parametrize("field,value", [("enabled", False), ("status", "pending")])
def test_invalid_selection_without_backup_stops_before_composition(env, field, value):
    key = select(env.service)
    path = env.paths.root / "profiles/registry.json"
    data = json.loads(path.read_bytes())
    data["profiles"][str(key)][field] = value
    path.write_text(json.dumps(data), encoding="utf8")
    path.with_suffix(".json.bak").unlink()
    assert main.main() == 1
    main.MouseController.assert_not_called()
    assert not env.paths.unassigned.exists()
