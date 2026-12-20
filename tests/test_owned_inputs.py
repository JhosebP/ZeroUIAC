"""Synthetic Win32 traces. Never inject or inspect real desktop input."""
import json
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import launcher
import main
from domain.commands.system_actions import SystemAction
from application.interaction.action_executor import ActionExecutor
from application.interaction.multimodal_vision_service import MultimodalVisionService
from application.interaction.system_mode_manager import UnsafeSystemStateError
from domain.events.event_types import EventSource, EventType
from domain.events.interaction_event import InteractionEvent
from infrastructure.windows import mouse_controller as mouse
from infrastructure.windows.keyboard_controller import KeyboardController
from modules.vision.gesture_detector import GestureDetector
from tests.test_adaptive_signals import Replay
from tests.test_adaptive_safety import pending, restored
from tests.test_native_shutdown import panel, ui
from tests.test_profile_execution import change, env, select


@pytest.fixture
def native(monkeypatch):
    user = Mock()
    events = []
    held = set()

    def send(count, pointer, size):
        event = pointer._obj
        assert count == 1 and size == mouse.ctypes.sizeof(event)
        if event.type == 0:
            m = event.mouse
            events.append(("mouse", m.dwFlags, m.dx, m.dy))
            if m.dwFlags == 2:
                held.add(1)
            elif m.dwFlags == 4:
                held.discard(1)
        else:
            k = event.keyboard
            events.append(("key", k.wVk, k.dwFlags))
        return 1

    user.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk in held else 0
    user.SendInput.side_effect = send
    monkeypatch.setattr(mouse.ctypes.windll, "user32", user)
    for name in ("moveTo", "click", "doubleClick", "hotkey", "press", "failSafeCheck"):
        monkeypatch.setattr(mouse.pyautogui, name, Mock())
    monkeypatch.setattr(mouse.pyautogui, "position", Mock(return_value=(10, 20)))
    monkeypatch.setattr(mouse.MouseController, "get_virtual_screen_bounds",
                        lambda self: (-1024, 0, 2048, 1024))
    monkeypatch.setattr("application.interaction.multimodal_coordinator.threading.Timer", Mock())
    return SimpleNamespace(events=events, held=held, user=user, send=send,
                           mouse=mouse.MouseController(), keys=KeyboardController())


def test_drag_emits_continuous_motion(native):
    m = native.mouse
    assert m.start_drag() and not m.start_drag()
    assert m.move_to(-512, 300) and m.move_relative(5, -4)
    assert m.stop_drag() and not m.stop_drag()
    assert native.events == [("mouse", 2, 0, 0), ("mouse", 0xE001, 16400, 19232),
                             ("mouse", 0xE001, 33264, 1056), ("mouse", 4, 0, 0)]
    mouse.pyautogui.moveTo.assert_not_called()


def test_drag_failsafe_releases_before_recovery(native):
    m = native.mouse
    m.start_drag()
    mouse.pyautogui.failSafeCheck.side_effect = mouse.pyautogui.FailSafeException()
    mouse.pyautogui.moveTo.side_effect = mouse.pyautogui.FailSafeException()
    assert not m.move_to(80, 90)
    assert not m.is_dragging() and not native.held


def test_conflicting_click_leaves_physical_button_alone(native):
    native.held.add(1)
    with pytest.raises(RuntimeError):
        native.mouse.left_click()
    mouse.pyautogui.click.assert_not_called()
    assert not native.events


def test_ctrl_v_balanced(native):
    native.keys.paste()
    assert native.events == [("key", 0xA2, 0), ("key", 86, 0),
                             ("key", 86, 2), ("key", 0xA2, 2)]

def connect(r, native):
    r.coordinator.mouse = native.mouse
    r.coordinator.action_executor = ActionExecutor(native.mouse, native.keys)
    return r


def limb(r, native, side):
    v = MultimodalVisionService.__new__(MultimodalVisionService)
    v.event_bus, v.mouse, v.system_mode_manager = r.bus, native.mouse, r.mode
    v.profile = SimpleNamespace(selected_limb=side)
    v.hand_tracker = Mock()
    v.hand_tracker.get_selected_hand.return_value = {"landmarks": object(), "score": 1.0}
    v.hand_tracker.get_palm_center_position.return_value = {"x": .2, "y": .3}
    v.gesture_detector = Mock()
    v.gesture_detector.detect.return_value = None
    v.hand_stable_frames, v.required_hand_frames = 0, 1
    v.hand_smoothing, v.limb_min_step = 1., 1
    v.smoothed_hand_x = v.smoothed_hand_y = v.last_limb_position = None
    v.adaptive_parameters_manager = None
    v.limb_mapper = Mock()
    v.limb_mapper.calculate.side_effect = [(512, 300), (640, 320)]
    for _ in range(2):
        v._process_limb(object())
        r.coordinator._flush()
        assert v.hand_tracker.get_selected_hand.call_args.args[1] == side


@pytest.mark.parametrize("side", ["izquierda", "derecha"])
def test_voice_limb_drag_and_gesture(native, side):
    r = connect(Replay(("voice", "limb")), native)
    r.say("arrastrar")
    assert native.mouse.is_dragging()
    overlay = r.coordinator.overlay_service = Mock(is_active=False, MODE_DRAW="draw", mode="draw")
    overlay.toggle_draw.side_effect = lambda: setattr(overlay, "is_active", not overlay.is_active)
    v = MultimodalVisionService.__new__(MultimodalVisionService)
    v.event_bus = r.bus
    for _ in range(2):
        v._publish_gesture(GestureDetector.GESTURE_DRAW, 1.)
        r.coordinator._flush()
    assert overlay.toggle_draw.call_count == 2 and native.mouse.is_dragging()
    r.move(10)  # Disabled head must not move.
    limb(r, native, side)
    v._publish_gesture(GestureDetector.GESTURE_DRAW, 1.)
    r.say("soltar")  # Same conflict group, default priority favours voice.
    assert overlay.toggle_draw.call_count == 2
    assert native.events == [("mouse", 2, 0, 0), ("mouse", 0xE001, 16400, 19232),
                             ("mouse", 0xE001, 20496, 20512), ("mouse", 4, 0, 0)]
    result = r.tracker.snapshot()
    assert (result["drag_attempts"], result["drag_successes"], result["drag_failures"]) == (1, 1, 0)


def test_voice_head_repeat_and_disabled_limb(native):
    r = connect(Replay(("voice", "head")), native)
    r.say("arrastrar")
    r.say("arrastrar")
    limb(r, native, "derecha")
    r.move(5)
    r.say("soltar")
    r.say("soltar")
    assert native.events == [("mouse", 2, 0, 0), ("mouse", 0xE001, 33264, 1312),
                             ("mouse", 4, 0, 0)]
    result = r.tracker.snapshot()
    assert result["drag_successes"] == 1 and result["action_failures"] == 2


def test_failed_move_cancels_drag_and_provisional(native, tmp_path):
    r = connect(pending(tmp_path), native)
    before = r.runtime.q_agent.get_persistence_snapshot()
    r.now = 31
    r.say("arrastrar")
    r.move(4)

    def reject_move(*args):
        return 0 if args[1]._obj.mouse.dwFlags == 0xE001 else native.send(*args)

    native.user.SendInput.side_effect = reject_move
    r.move(5)
    assert not native.held and not native.mouse.is_dragging()
    r.say("soltar")
    result = r.tracker.snapshot()
    assert result["drag_failures"] == 1 and result["drag_successes"] == 0
    assert r.session.signal_snapshot()["technical_gap"]
    r.now = 60
    assert r.runtime.step() is None
    restored(r)
    assert r.runtime.q_agent.get_persistence_snapshot() == before


@pytest.mark.parametrize("key", [0xA2, 0xA3, 86])
def test_foreign_key_never_released(native, key):
    native.held.add(key)
    with pytest.raises(RuntimeError):
        native.keys.paste()
    native.keys.release_owned()
    assert not native.events
    assert not native.keys.release_pending


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError, mouse.pyautogui.FailSafeException])
def test_interrupted_hotkey(native, error):
    mouse.pyautogui.failSafeCheck.side_effect = [None, error()]
    with pytest.raises(error):
        native.keys.switch_app()
    native.keys.release_owned()
    assert native.events == [("key", 91, 1), ("key", 91, 3)]


def test_uncertain_down_reverse_release_and_retry(native):
    def partial(*args):
        result = native.send(*args)
        if len(native.events) == 2:
            raise OSError("partial")
        if len(native.events) == 3:
            return 0
        return result

    native.user.SendInput.side_effect = partial
    with pytest.raises(OSError):
        native.keys.copy()
    assert native.keys.release_pending
    assert native.events == [("key", 162, 0), ("key", 67, 0), ("key", 67, 2), ("key", 162, 2)]
    native.keys.release_owned()
    native.keys.release_owned()
    assert not native.keys.release_pending and native.events[4:] == [("key", 67, 2)]


def test_button_down_interrupted(native):
    def partial(*args):
        result = native.send(*args)
        if len(native.events) == 1:
            raise KeyboardInterrupt
        return result

    native.user.SendInput.side_effect = partial
    with pytest.raises(KeyboardInterrupt):
        native.mouse.start_drag()
    assert not native.mouse.stop_drag()
    assert [e[1] for e in native.events] == [2, 4] and not native.held

@pytest.mark.parametrize("voice,gesture", [(1., 1.), (1., 1.2), (.6, 1.4), (1.4, .6)])
def test_release_precedes_weighted_gesture(native, voice, gesture):
    r = connect(Replay(), native)
    before = (r.runtime.q_agent.get_persistence_snapshot(),
              r.runtime.action_applier.parameters_manager.snapshot(),
              r.runtime.action_applier.channel_weights.snapshot())
    r.say("arrastrar")
    overlay = r.coordinator.overlay_service = Mock(is_active=False, MODE_DRAW="draw", mode="draw")
    overlay.toggle_draw.side_effect = lambda: setattr(overlay, "is_active", True)
    resolver = r.coordinator.fusion_engine.priority_resolver
    resolver.channel_weights = Mock()
    resolver.channel_weights.get_weight.side_effect = lambda src: gesture if src == EventSource.GESTURE else voice
    v = MultimodalVisionService.__new__(MultimodalVisionService)
    v.event_bus = r.bus
    v._publish_gesture(GestureDetector.GESTURE_DRAW, 1.)
    r.say("soltar")
    assert not overlay.is_active and not native.mouse.is_dragging()
    assert before == (r.runtime.q_agent.get_persistence_snapshot(),
                      r.runtime.action_applier.parameters_manager.snapshot(),
                      r.runtime.action_applier.channel_weights.snapshot())
    assert [e[1] for e in native.events] == [2, 4]


def install(env, native, monkeypatch):
    select(env.service)
    monkeypatch.setattr(main, "MouseController", lambda: native.mouse)
    monkeypatch.setattr(main, "KeyboardController", lambda: native.keys)


@pytest.mark.parametrize("exit_kind", ["q", "withdraw", "interrupt", "error"])
def test_drag_cleanup_on_engine_exit(env, native, monkeypatch, exit_kind):
    install(env, native, monkeypatch)

    def interact(v, runtime):
        assert native.mouse.start_drag()
        if exit_kind == "withdraw":
            v.consent.withdraw()
        elif exit_kind == "interrupt":
            raise KeyboardInterrupt
        elif exit_kind == "error":
            raise RuntimeError("synthetic")
        v.exit_requested = True

    env.interact = interact
    choices = Mock(side_effect=["engine", None])
    monkeypatch.setattr(launcher, "choose", choices)
    assert launcher.launch() == (1 if exit_kind == "error" else 0)
    assert choices.call_count == (2 if exit_kind == "q" else 1)
    assert [e[1] for e in native.events] == [2, 4]
    assert not native.held and launcher._context_is_released()


@pytest.mark.parametrize("device", ["keyboard", "mouse"])
def test_unconfirmed_release_blocks_reuse(env, native, monkeypatch, device):
    install(env, native, monkeypatch)

    def deny_up(*args):
        e = args[1]._obj
        if (device == "keyboard" and e.type and e.keyboard.dwFlags & 2
                or device == "mouse" and not e.type and e.mouse.dwFlags == 4):
            return 0
        return native.send(*args)

    def interact(v, runtime):
        mode = v.consent.resources.mode
        native.user.SendInput.side_effect = deny_up
        with mode.processing() as active:
            assert active and native.mouse.start_drag()
            with pytest.raises(OSError):
                if device == "keyboard":
                    native.keys.copy()
                else:
                    native.mouse.stop_drag()
        assert mode.is_suspended() and mode.release_pending
        if device == "keyboard":
            assert not native.held  # Failure on the keyboard also cancels the drag.
        with pytest.raises(UnsafeSystemStateError):
            mode.activate()
        v.exit_requested = True

    env.interact = interact
    choices = Mock(side_effect=["engine", None])
    monkeypatch.setattr(launcher, "choose", choices)
    assert launcher.launch() == 4 and choices.call_count == 1
    marker = env.paths.root / "profiles" / "motor-state.json"
    assert json.loads(marker.read_bytes())["release_pending"]
    assert not launcher._context_is_released()
    assert main.main() == 1
    if device == "keyboard":
        assert native.keys.release_pending and not native.held
    else:
        assert native.mouse.is_dragging() and native.mouse.release_pending


def test_queued_drag_and_motion_expire_across_suspend(env, native, monkeypatch):
    install(env, native, monkeypatch)

    def interact(v, runtime):
        res = v.consent.resources
        assert native.mouse.start_drag()
        recognizer = Mock()
        recognizer.process_audio.return_value = "arrastrar"
        res.voice.process_audio(b"synthetic", recognizer)
        res.coordinator._receive_event(InteractionEvent(
            EventSource.HEAD, EventType.CURSOR_MOVE, payload={"mode": "relative", "dx": 5, "dy": 5}))
        assert len(res.coordinator._pending_events) == 2
        res.mode.suspend()
        res.mode.activate()
        res.coordinator._flush()
        assert not native.mouse.is_dragging()
        mouse.pyautogui.moveTo.assert_not_called()
        v.exit_requested = True

    env.interact = interact
    assert main.main().return_to_menu
    assert [e[1] for e in native.events] == [2, 4]


def test_close_during_modifier_prevents_second_down(env, native, monkeypatch):
    install(env, native, monkeypatch)
    down, proceed = Event(), Event()
    errors = []

    def wait_down(*args):
        result = native.send(*args)
        if len(native.events) == 1:
            down.set()
            assert proceed.wait(3)
        return result

    def interact(v, runtime):
        mode = v.consent.resources.mode
        native.user.SendInput.side_effect = wait_down

        def command():
            try:
                with mode.processing() as active:
                    assert active
                    native.keys.save()
            except RuntimeError as exc:
                errors.append(str(exc))

        worker = Thread(target=command)
        worker.start()
        try:
            assert down.wait(3)
            mode.begin_close()
        finally:
            proceed.set()
            worker.join(3)
        assert not worker.is_alive()
        assert errors == ["Keyboard input no longer admitted."]

    env.interact = interact
    assert main.main() == 0
    assert native.events == [("key", 162, 0), ("key", 162, 2)]


def test_independent_owners_a_b_a(env, native, monkeypatch):
    a = select(env.service)
    b = select(env.service, ("voice", "limb"))
    mice, keyboards, profiles = [], [], []

    def factory(cls, instances):
        def create():
            instances.append(cls())
            return instances[-1]
        return create

    monkeypatch.setattr(main, "MouseController", factory(mouse.MouseController, mice))
    monkeypatch.setattr(main, "KeyboardController", factory(KeyboardController, keyboards))

    def interact(v, runtime):
        profiles.append(v.consent.control.context[1])
        assert not native.held and not keyboards[-1].release_pending
        keyboards[-1].enter()
        assert mice[-1].start_drag()
        v.exit_requested = True

    env.interact = interact
    for key in (a, b, a):
        change(env.service, "select", key)
        assert main.main().return_to_menu
        assert not mice[-1].is_dragging() and not keyboards[-1].release_pending
    assert profiles == [a, b, a] and len(set(mice)) == len(set(keyboards)) == 3
    assert native.events == [("key", 13, 0), ("key", 13, 2),
                             ("mouse", 2, 0, 0), ("mouse", 4, 0, 0)] * 3

def test_panel_x_with_drag(env, panel, native, monkeypatch):
    monkeypatch.setattr(main, "MouseController", lambda: native.mouse)
    monkeypatch.setattr(main, "KeyboardController", lambda: native.keys)

    def interact(v, runtime):
        assert native.mouse.start_drag()
        panel.actions.put("X")
        assert panel.destroyed.wait(3)
        assert v.consent.withdrawn.is_set() and not native.held
        v.exit_requested = True

    env.interact = interact
    result = main.main()
    assert result.reason == main.EXIT_WITHDRAW and not result.return_to_menu
    assert [e[1] for e in native.events] == [2, 4]


def test_unconfirmed_button_state_does_not_clear_ownership(native):
    assert native.mouse.start_drag()
    native.user.GetAsyncKeyState.side_effect = lambda vk: 0
    native.user.SendInput.side_effect = lambda *args: 0
    with pytest.raises(OSError):
        native.mouse.move_to(100, 120)
    assert native.mouse.release_pending and native.mouse.is_dragging()
    native.user.SendInput.side_effect = native.send
    assert native.mouse.stop_drag() and not native.held


@pytest.mark.parametrize("uncertain", [False, True])
def test_failed_key_dispatch_is_never_counted_as_success(native, uncertain):
    r = connect(Replay(), native)

    def reject(*args):
        event = args[1]._obj
        if event.type and event.keyboard.wVk == 67 and not event.keyboard.dwFlags:
            if uncertain:
                raise OSError("dispatch interrupted")
            return 0
        return native.send(*args)

    native.user.SendInput.side_effect = reject
    r.say("copiar")
    cleanup = [("key", 67, 2)] if uncertain else []
    assert native.events == [("key", 162, 0), *cleanup, ("key", 162, 2)]
    result = r.tracker.snapshot()
    assert result["action_failures"] == 1 and result["action_successes"] == 0
    assert r.session.signal_snapshot()["technical_gap"] is uncertain


def test_partial_click_retries_only_own_button(native):
    native.user.SendInput.side_effect = [1, 0, 1]
    with pytest.raises(OSError):
        native.mouse.right_click()
    assert native.mouse.release_pending
    assert native.mouse.stop_drag()
    assert not native.mouse.stop_drag()
    assert [c.args[1]._obj.mouse.dwFlags for c in native.user.SendInput.call_args_list] == [8, 16, 16]


def test_dictation_uses_shared_keyboard(env, native, monkeypatch):
    install(env, native, monkeypatch)

    def interact(v, runtime):
        main.TextInputController.assert_called_once_with(keyboard=native.keys)
        v.exit_requested = True

    env.interact = interact
    assert main.main().return_to_menu

def test_no_shift_or_alt_cleanup_and_right_windows_conflict(native):
    native.held.update((0x10, 0x12, 0x5C))
    with pytest.raises(RuntimeError):
        native.keys.switch_app()
    native.keys.release_owned()
    assert not native.events and native.held == {0x10, 0x12, 0x5C}


def test_modifier_release_survives_failed_second_press_and_recovery(native):
    native.user.SendInput.side_effect = [1, 0, 0, 1]
    with pytest.raises(OSError):
        native.keys.paste()
    assert native.keys.release_pending
    with pytest.raises(RuntimeError):
        native.keys.enter()
    native.keys.release_owned()
    native.keys.release_owned()
    calls = [c.args[1]._obj.keyboard for c in native.user.SendInput.call_args_list]
    assert [(k.wVk, k.dwFlags) for k in calls] == [(162, 0), (86, 0), (162, 2), (162, 2)]
    assert not native.keys.release_pending

def queue_action(r, action, source=EventSource.VOICE, **kwargs):
    r.bus.publish(InteractionEvent(source, EventType.ACTION, action, **kwargs))


@pytest.mark.parametrize("action", [SystemAction.START_DRAG, SystemAction.LEFT_CLICK,
                                    SystemAction.COPY, SystemAction.STOP_DRAG])
def test_release_excludes_all_other_batch_actions(native, action):
    r = connect(Replay(), native)
    r.say("arrastrar")
    r.move(3)
    queue_action(r, action, priority=100, conflict_key="other")
    queue_action(r, SystemAction.STOP_DRAG)
    r.coordinator._flush()
    assert [e[1] for e in native.events] == [2, 0xE001, 4]
    outcome = r.tracker.snapshot()
    assert outcome["action_attempts"] == 2 and outcome["drag_successes"] == 1


@pytest.mark.parametrize("blocked", ["idle", "disabled", "confidence", "stale", "channel"])
def test_no_priority_without_owned_admitted_release(native, blocked):
    r = connect(Replay(), native)
    if blocked != "idle":
        r.say("arrastrar")
    if blocked == "disabled":
        r.coordinator.channels = ("limb",)
    if blocked == "channel":
        r.coordinator.fusion_engine.channel_manager.set_enabled(EventSource.VOICE, False)
    if blocked == "stale":
        r.mode.suspend()
        r.mode.activate()
        # Replay has no release callback. Model a fresh drag in the new generation.
        native.mouse.stop_drag()
        native.mouse.start_drag()
    queue_action(r, SystemAction.STOP_DRAG, confidence=.1 if blocked == "confidence" else 1.,
                 timestamp=-1 if blocked == "stale" else 1)
    queue_action(r, SystemAction.DRAW, EventSource.GESTURE, priority=1)
    r.coordinator.overlay_service = overlay = Mock(is_active=False)
    r.coordinator._flush()
    overlay.toggle_draw.assert_called_once()
    assert native.mouse.is_dragging() == (blocked != "idle")
    native.mouse.stop_drag()


@pytest.mark.parametrize("withdraw", [True, False])
def test_transition_while_resolving_release(native, withdraw):
    r = connect(Replay(), native)
    r.mode._release_held_actions = native.mouse.stop_drag
    r.say("arrastrar")
    resolver = r.coordinator.fusion_engine.priority_resolver
    original = resolver.resolve

    def transition(events):
        if withdraw:
            r.mode.boundary.close(withdraw=True)
            r.mode.shutdown()
        else:
            r.mode.suspend()
            r.mode.activate()
        return original(events)

    resolver.resolve = transition
    queue_action(r, SystemAction.START_DRAG)
    queue_action(r, SystemAction.STOP_DRAG)
    r.coordinator._flush()
    assert not native.mouse.is_dragging() and [e[1] for e in native.events] == [2, 4]
    assert r.tracker.snapshot()["action_attempts"] == 1


@pytest.mark.parametrize("response", [0, 2, OSError("uncertain")])
def test_protected_release_requires_native_confirmation(native, response):
    r = connect(Replay(), native)
    r.say("arrastrar")
    r.move(3)
    native.user.SendInput.side_effect = [response]
    queue_action(r, SystemAction.LEFT_CLICK, priority=5)
    r.say("soltar")
    assert native.mouse.release_pending and native.mouse.is_dragging()
    result = r.tracker.snapshot()
    assert result["action_failures"] == 1 and result["drag_successes"] == 0
    assert result["drag_failures"] == 1
    native.user.SendInput.side_effect = native.send
    r.say("soltar")
    assert not native.mouse.is_dragging() and not native.mouse.stop_drag()


def test_windows_input_layout():
    from infrastructure.windows.input_events import _Input, _MouseInput, _KeyboardInput
    size = mouse.ctypes.sizeof
    pointer = size(mouse.ctypes.c_void_p)
    assert size(_Input) == (40 if pointer == 8 else 28)
    assert size(_MouseInput) == (32 if pointer == 8 else 24)
    assert size(_KeyboardInput) == (24 if pointer == 8 else 16)
    assert _Input.mouse.offset == _Input.keyboard.offset == pointer
