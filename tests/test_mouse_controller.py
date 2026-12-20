from unittest.mock import Mock

import pytest

from infrastructure.windows import mouse_controller as adapter


@pytest.fixture
def drag_adapter(monkeypatch):
    user32 = Mock()
    user32.GetAsyncKeyState.return_value = 0
    user32.SendInput.return_value = 1
    monkeypatch.setattr(adapter.ctypes.windll, "user32", user32)
    monkeypatch.setattr(adapter.pyautogui, "failSafeCheck", Mock())
    sleep = Mock()
    monkeypatch.setattr(adapter, "time", Mock(sleep=sleep))
    return adapter.MouseController(), user32, sleep


def sent_flags(user32):
    return [call.args[1]._obj.mouse.dwFlags for call in user32.SendInput.call_args_list]


def test_right_click(drag_adapter):
    mouse, user32, _ = drag_adapter
    mouse.right_click()
    assert sent_flags(user32) == [8, 16]


def test_double_click(drag_adapter):
    mouse, user32, sleep = drag_adapter
    mouse.double_click()
    assert sent_flags(user32) == [2, 4, 2, 4]
    sleep.assert_called_once_with(0.15)


def test_start_drag(drag_adapter):
    mouse, user32, *_ = drag_adapter
    assert mouse.start_drag() and mouse.is_dragging()
    assert sent_flags(user32) == [mouse.LEFT_DOWN]


def test_stop_drag(drag_adapter):
    mouse, user32, *_ = drag_adapter
    mouse.start_drag()
    assert mouse.stop_drag() and not mouse.is_dragging()
    assert sent_flags(user32) == [mouse.LEFT_DOWN, mouse.LEFT_UP]


def test_start_drag_only_once(drag_adapter):
    mouse, user32, *_ = drag_adapter
    assert mouse.start_drag()
    assert not mouse.start_drag()
    assert sent_flags(user32) == [mouse.LEFT_DOWN]


def test_stop_drag_without_drag_does_nothing(drag_adapter):
    mouse, user32, *_ = drag_adapter
    assert not mouse.stop_drag()
    user32.SendInput.assert_not_called()


@pytest.mark.parametrize("action,expected", [("left_click", [2, 4]), ("double_click", [2, 4, 2, 4])])
def test_click_releases_active_drag_first(drag_adapter, action, expected):
    mouse, user32, _ = drag_adapter
    events = []

    def send(_, pointer, size):
        assert size == adapter.ctypes.sizeof(adapter._Input)
        events.append(pointer._obj.mouse.dwFlags)
        return 1

    user32.SendInput.side_effect = send
    mouse.start_drag()
    getattr(mouse, action)()
    assert not mouse.is_dragging()
    assert events == [mouse.LEFT_DOWN, mouse.LEFT_UP, *expected]


def test_drag_can_start_again_after_click(drag_adapter):
    mouse, user32, *_ = drag_adapter
    assert mouse.start_drag()
    mouse.left_click()
    assert mouse.start_drag()
    assert sent_flags(user32) == [mouse.LEFT_DOWN, mouse.LEFT_UP, 2, 4, mouse.LEFT_DOWN]


def test_physical_button_already_held_is_not_claimed_or_released(drag_adapter):
    mouse, user32, *_ = drag_adapter
    user32.GetAsyncKeyState.return_value = 0x8000
    assert not mouse.start_drag()
    assert not mouse.stop_drag()
    user32.SendInput.assert_not_called()


def test_os_rejection_of_button_down_does_not_claim_it(drag_adapter):
    mouse, user32, *_ = drag_adapter
    user32.SendInput.return_value = 0
    with pytest.raises(OSError):
        mouse.start_drag()
    assert not mouse.is_dragging()


def test_os_rejection_of_button_up_preserves_state_until_success(drag_adapter):
    mouse, user32, *_ = drag_adapter
    assert mouse.start_drag()
    user32.SendInput.return_value = 0
    with pytest.raises(OSError):
        mouse.stop_drag()
    assert mouse.is_dragging()
    user32.SendInput.return_value = 1
    assert mouse.stop_drag()
    assert not mouse.is_dragging()


def test_release_works_when_pyautogui_failsafe_would_block_input(drag_adapter):
    mouse, _, *_ = drag_adapter
    assert mouse.start_drag()
    adapter.pyautogui.failSafeCheck.side_effect = adapter.pyautogui.FailSafeException()
    assert mouse.stop_drag()
    with pytest.raises(adapter.pyautogui.FailSafeException):
        mouse.start_drag()
