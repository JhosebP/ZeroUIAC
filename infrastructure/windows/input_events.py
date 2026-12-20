"""Native dispatch. One INPUT per call gives an explicit acceptance count."""
import ctypes
from ctypes import wintypes


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _Payload(ctypes.Union):
    _fields_ = [("mouse", _MouseInput), ("keyboard", _KeyboardInput)]


class _Input(ctypes.Structure):
    _anonymous_ = ("payload",)
    _fields_ = [("type", wintypes.DWORD), ("payload", _Payload)]


class InputRejected(OSError):
    """Windows explicitly reported that no event was inserted."""


class InputUnconfirmed(OSError):
    """The call may have taken effect, but no valid count was returned."""


def send(event):
    try:
        sent = ctypes.windll.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event))
    except Exception as error:
        raise InputUnconfirmed("Input dispatch unconfirmed.") from error
    if sent == 0:
        raise InputRejected("Windows rejected the input event.")
    if sent != 1:
        raise InputUnconfirmed("Input dispatch unconfirmed.")


def held(vk):
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
