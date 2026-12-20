"""No physical camera, microphone or personal profile is used here."""
import gc
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import weakref

import pytest

from application.profiles import neutral_capture as neutral
from presentation import neutral_preview as native
from tests.test_admin_profiles import admin, create
from tests.test_native_shutdown import ui


@pytest.fixture
def rig(admin, monkeypatch):
    import cv2
    import numpy as np
    from modules.vision import face_tracker, head_pose

    video, face, pose = Mock(), Mock(), Mock()
    video.isOpened.return_value = False
    factory = Mock(return_value=video)
    monkeypatch.setattr(cv2, "VideoCapture", factory)
    monkeypatch.setattr(face_tracker, "FaceTracker", lambda: face)
    monkeypatch.setattr(head_pose, "HeadPoseEstimator", lambda: pose)
    pose.estimate.return_value = dict(yaw=12, pitch=3, roll=1)
    now = [0.0]
    cap = admin.app.state.capture
    cap.clock = lambda: now[0]
    frame = np.zeros((32, 64, 3), dtype="uint8")
    video.read.return_value = True, frame
    yield SimpleNamespace(camera=video, factory=factory, face=face, pose=pose, clock=now,
                          cap=cap, frame=frame)
    cap.cancel()
    if cap.worker:
        cap.worker.join(4)
        assert not cap.worker.is_alive()


def request(admin, assisted=False):
    key = create(admin)
    if assisted:
        assert admin.edit(key + "/assisted/begin").is_success
        assert admin.edit(key + "/assisted/channels", selected=["voice", "head"],
                          available=["voice", "head"]).is_success
    assert admin.edit(key + "/capture", kind="neutral").status_code == 202
    return key


def status(admin, key):
    result = admin.get("/api/profiles"+key+"/capture")
    assert result.is_success
    assert set(result.json()) <= {"phase", "remaining_ms", "release_unknown", "state", "reference"}
    return result.json()


def finished(rig):
    rig.cap.worker.join(4)
    assert not rig.cap.worker.is_alive()
    rig.factory.assert_called_once_with()
    rig.camera.open.assert_called_once()
    rig.camera.release.assert_called_once()
    rig.face.close.assert_called_once()
    assert rig.cap.preview is None


@pytest.mark.parametrize("assisted", [False, True])
def test_one_camera_countdown_and_persistence(admin, rig, assisted):
    key = request(admin, assisted)
    cap = rig.cap
    rig.factory.assert_not_called()
    published, resume = threading.Event(), threading.Event()
    closing, release = threading.Event(), threading.Event()

    def read():
        if rig.camera.read.call_count == 3:
            published.set()
            assert resume.wait(4)
        rig.frame.fill(rig.camera.read.call_count)
        return True, rig.frame

    def pause():
        closing.set()
        assert release.wait(4)

    rig.camera.read.side_effect = read
    rig.camera.release.side_effect = pause
    ticket = cap.prompt(lambda _: True, preview=True)
    try:
        assert published.wait(4)
        assert status(admin, key)["phase"] == "positioning"
        phase, detected, remaining, frame = cap.take_preview(ticket)
        assert phase == "positioning" and detected and remaining is None
        assert frame.startswith(b"P6") and frame.endswith(bytes([2, 2, 2]))
        assert cap.take_preview(ticket)[3] is None
        rig.clock[0] = 2
        cap.preview_displayed(ticket)
        assert cap.take_preview(ticket)[2] == 5
        rig.pose.estimate.assert_not_called()
        rig.clock[0] = 7
        resume.set()
        assert closing.wait(4)
        assert rig.camera.read.call_count == 13  # frame 3 started before the countdown
        assert rig.pose.estimate.call_count == 10
        result = status(admin, key)
        assert result["phase"] == "releasing" and result["reference"] is None
        assert cap.take_preview(ticket)[3] is None
    finally:
        resume.set()
        release.set()
    finished(rig)
    result = status(admin, key)
    assert result["state"] == "ready" and result["remaining_ms"] == 60000
    assert cap.take_preview(ticket) is None
    ref = result["reference"]
    detail = admin.get("/api/profiles"+key).json()
    assert not detail["neutral_recorded"]
    if assisted:
        assert admin.edit(key+"/assisted/pose", reference=ref).is_success
        detail = admin.get("/api/profiles"+key).json()
        assert detail["draft"]["neutral_recorded"] and not detail["neutral_recorded"]
    else:
        assert admin.edit(key+"/manual", channels=["voice","head"], settings={}, neutral_ref=ref).is_success
        assert admin.get("/api/profiles"+key).json()["neutral_recorded"]


@pytest.mark.parametrize("action", ["cancel", "revoke", "close", "timeout", "withdraw"])
def test_late_frame_never_publishes(admin, rig, action):
    key = request(admin)
    entered, resume = threading.Event(), threading.Event()

    def read():
        if rig.camera.read.call_count == 2:
            entered.set()
            assert resume.wait(4)
        return True, rig.frame

    rig.camera.read.side_effect = read
    ticket = rig.cap.prompt(lambda _: True, preview=True)
    try:
        assert entered.wait(4)
        assert rig.cap.preview.frame
        if action == "cancel":
            rig.cap.cancel_preview(ticket)
            rig.cap.cancel_preview(ticket)
            assert status(admin, key)["phase"] == "releasing"
        elif action == "timeout":
            rig.clock[0] = 30
        elif action == "withdraw":
            admin.control.boundary.close(withdraw=True)
        else:
            admin.control.revoke(close=action == "close")
        assert rig.cap.take_preview(ticket) is None
    finally:
        resume.set()
    finished(rig)
    rig.pose.estimate.assert_not_called()
    assert rig.cap.samples is rig.cap.reference is None
    if action in ("cancel", "timeout"):
        assert status(admin, key)["state"] == ("cancelled" if action == "cancel" else "expired")


def test_no_face_and_deadline(admin, rig):
    key = request(admin)
    rig.face.get_landmarks.return_value = None

    def read():
        rig.clock[0] += 1
        return True, rig.frame

    rig.camera.read.side_effect = read
    rig.cap.prompt(lambda _: True, preview=True)
    finished(rig)
    assert rig.clock == [15]
    rig.pose.estimate.assert_not_called()
    assert status(admin, key)["state"] == "expired"


@pytest.mark.parametrize("fail", [False, True])
def test_cancel_after_ten_samples_during_release(admin, rig, fail):
    key = request(admin)
    second, start = threading.Event(), threading.Event()
    def read():
        if rig.camera.read.call_count == 2:
            second.set()
            assert start.wait(4)
        return True, rig.frame

    def release():
        rig.cap.cancel_preview(ticket)
        if fail:
            raise OSError("synthetic")

    rig.camera.read.side_effect = read
    rig.camera.release.side_effect = release
    ticket = rig.cap.prompt(lambda _: True, preview=True)
    try:
        assert second.wait(4)
        rig.cap.preview_displayed(ticket)
        rig.clock[0] = 5
    finally:
        start.set()
    finished(rig)
    result = status(admin, key)
    assert rig.pose.estimate.call_count == 10
    assert not result["reference"] and rig.cap.samples is None
    assert result["release_unknown"] is fail
    assert result["state"] == ("failed" if fail else "cancelled")
    if fail:
        assert admin.edit(key+"/capture", kind="neutral").status_code == 503
        with pytest.raises(RuntimeError):
            rig.cap.close()


def test_attention_only_if_background(monkeypatch):
    import ctypes
    root, user = Mock(), Mock()
    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda _: user, raising=False)
    user.GetAncestor.return_value = 42
    user.GetForegroundWindow.return_value = 42
    native.request_attention(root)
    root.deiconify.assert_called_once()
    root.lift.assert_called_once()
    user.FlashWindowEx.assert_not_called()
    user.GetForegroundWindow.return_value = 90
    native.request_attention(root)
    notice = user.FlashWindowEx.call_args.args[0]._obj
    assert (notice.hwnd, notice.dwFlags, notice.uCount) == (42, 2, 3)
    root.focus_force.assert_not_called()
    root.attributes.assert_not_called()


def test_attention_restores_minimized_before_show(monkeypatch):
    calls = []

    class Root:
        def state(self, *args):
            calls.append(("state", args))
            return "iconic" if not args else None

        def deiconify(self):
            calls.append(("deiconify",))

        def lift(self):
            calls.append(("lift",))

    monkeypatch.setattr(native.sys, "platform", "linux")
    root = Root()
    native.request_attention(root)
    assert calls == [("state", ()), ("state", ("normal",)), ("deiconify",), ("lift",)]
    assert not hasattr(root, "focus_force") and not hasattr(root, "attributes")


def test_camera_permission_requests_attention_once_before_dialog(admin, rig, ui, monkeypatch):
    import tkinter as tk
    from tkinter import messagebox
    from presentation.native_privacy import _panel

    key = request(admin)
    events = []
    owner = []

    def attention(root):
        events.append(("attention", threading.get_ident()))
        assert root is ui.windows[0]

    def topmost(root, option, *value):
        assert root is ui.windows[0] and option == "-topmost"
        if value:
            events.append(("raise" if value[0] else "restore", threading.get_ident()))
        return 0

    def ask(*args, **kwargs):
        events.append(("ask", threading.get_ident()))
        assert kwargs["parent"] is ui.windows[0] and kwargs["default"] == "no"
        rig.factory.assert_not_called()
        return False

    monkeypatch.setattr(tk.Tk, "attributes", topmost)
    monkeypatch.setattr(native, "request_attention", attention)
    monkeypatch.setattr(messagebox, "askyesno", ask)
    ui.actions.put("tick")
    ui.actions.put("X")
    thread = threading.Thread(target=_panel, args=(admin.control, threading.Event(), threading.Event()),
                              kwargs={"capture": rig.cap})
    thread.start()
    owner.append(threading.get_ident())
    thread.join(4)
    assert not thread.is_alive()
    assert [name for name, _ in events] == ["attention", "raise", "ask", "restore"]
    assert {ident for _, ident in events} == {thread.ident} and thread.ident not in owner
    assert ui.calls[0][1] == thread.ident
    rig.factory.assert_not_called()
    assert rig.cap.asked and rig.cap.worker is None


def test_native_consent_default_no(ui, admin, rig, monkeypatch):
    import tkinter as tk
    from tkinter import messagebox
    from presentation.native_privacy import _panel
    request(admin)
    monkeypatch.setattr(tk.Tk, "lift", lambda self: self.record("lift"), raising=False)
    prompt = Mock(return_value=False)
    monkeypatch.setattr(messagebox, "askyesno", prompt)
    ui.actions.put("X")
    thread = threading.Thread(target=_panel, args=(admin.control, threading.Event(), threading.Event()),
                              kwargs={"capture": rig.cap})
    thread.start()
    thread.join(4)
    assert not thread.is_alive()
    assert prompt.call_args.kwargs["default"] == "no" and "imagen local" in prompt.call_args.args[1]
    rig.factory.assert_not_called()


def test_real_tk_hidden_window_image_lifetime(admin, rig, monkeypatch):
    # No visible windows or physical inputs. A real Tk interpreter and PPM decoder.
    import tkinter as tk
    key = request(admin)
    entered, resume = threading.Event(), threading.Event()

    def read():
        if rig.camera.read.call_count == 2:
            entered.set()
            assert resume.wait(5)
        return True, rig.frame

    rig.camera.read.side_effect = read
    ticket = rig.cap.prompt(lambda _: True, preview=True)
    root = tk.Tk()
    root.withdraw()
    try:
        assert entered.wait(4)
        window = native.NeutralPreview(root, rig.cap, ticket)
        window.window.withdraw()
        assert window.refresh()
        image = weakref.ref(window.photo)
        assert image().width() == 64 and image().height() == 32
        window.toggle_image()
        assert image() is None and rig.cap.preview.hidden
        permit = neutral._CapturePermit(rig.cap, ticket)
        permit.preview_frame(rig.frame, True, False)
        assert rig.cap.preview.frame is None
        window.toggle_image()
        permit.preview_frame(rig.frame, True, False)
        assert window.refresh() and window.photo
        window.cancel()
        assert window.window is None and window.photo is None
        assert not window.refresh()
        assert not root.tk.call("after", "info")
        ref = weakref.ref(window)
        del window
        assert ref() is None
    finally:
        root.destroy()
        resume.set()
    finished(rig)
    assert status(admin, key)["state"] == "cancelled"


def test_revoked_during_decode_never_displays(admin, rig, monkeypatch):
    request(admin)
    block, resume = threading.Event(), threading.Event()

    def read():
        if rig.camera.read.call_count == 2:
            block.set()
            assert resume.wait(4)
        return True, rig.frame

    rig.camera.read.side_effect = read
    ticket = rig.cap.prompt(lambda _: True, preview=True)
    root = native.tk.Tk()
    root.withdraw()
    try:
        assert block.wait(4)
        view = native.NeutralPreview(root, rig.cap, ticket)
        view.window.withdraw()
        real = native.tk.PhotoImage

        def decode(**kwargs):
            image = real(**kwargs)
            admin.control.revoke()
            return image

        monkeypatch.setattr(native.tk, "PhotoImage", decode)
        configure = Mock(wraps=view.image.configure)
        monkeypatch.setattr(view.image, "configure", configure)
        assert not view.refresh()
        assert not any(c.kwargs.get("image") for c in configure.call_args_list)
        assert view.window is view.photo is None
    finally:
        root.destroy()
        resume.set()
    finished(rig)


@pytest.mark.parametrize("operation", ["escape", "revoke", "panel_close"])
def test_panel_owner_lifetime_with_preview(admin, rig, monkeypatch, operation):
    # Exercise _panel's real Tcl timer, Toplevel, images and destruction
    # without mapping any window on the desktop.
    from presentation.native_privacy import _panel
    from tkinter import messagebox
    request(admin)
    owner = threading.get_ident()
    seen, refs, timers = [], [], []
    resume, entered = threading.Event(), threading.Event()
    stop = threading.Event()

    class Root(native.tk.Tk):
        def __init__(self):
            super().__init__()
            self.withdraw()
            refs.append(weakref.ref(self))

        def deiconify(self):
            pass

        def destroy(self):
            timers.append(self.tk.call("after", "info"))
            super().destroy()

    class View(native.NeutralPreview):
        def __init__(self, *args):
            super().__init__(*args)
            self.window.withdraw()
            refs.append(weakref.ref(self))

        def refresh(self):
            if seen:
                stop.set()
                return super().refresh()
            assert entered.wait(3)
            assert super().refresh() and self.photo
            seen.append(threading.get_ident())
            refs.append(weakref.ref(self.photo))
            if operation == "escape":
                self.cancel()
            elif operation == "revoke":
                admin.control.revoke()
            else:
                self.window.master.tk.call(self.window.master.protocol("WM_DELETE_WINDOW"))
            return True

        def close(self):
            assert threading.get_ident() == owner
            super().close()

    def read():
        if rig.camera.read.call_count == 2:
            entered.set()
            assert resume.wait(5)
        return True, rig.frame

    rig.camera.read.side_effect = read
    monkeypatch.setattr(native.tk, "Tk", Root)
    monkeypatch.setattr(native, "NeutralPreview", View)
    monkeypatch.setattr(native, "request_attention", lambda root: None)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    enabled = gc.isenabled()
    gc.disable()
    guard = threading.Timer(4, stop.set)
    guard.start()
    try:
        _panel(admin.control, stop, threading.Event(), capture=rig.cap)
        assert seen == [owner]
        assert len(refs) == 3 and all(ref() is None for ref in refs)
        assert len(timers) == 1 and not timers[0]
    finally:
        guard.cancel()
        resume.set()
        if enabled:
            gc.enable()
    finished(rig)
    assert rig.cap.samples is rig.cap.reference is None


def test_driver_reports_still_open_after_release(admin, rig):
    key = request(admin)
    rig.camera.isOpened.return_value = True
    rig.camera.read.return_value = False, None
    rig.cap.prompt(lambda _: True, preview=True)
    finished(rig)
    result = status(admin, key)
    assert result["state"] == "failed" and result["release_unknown"]
    assert not result["reference"]
    assert admin.edit(key+"/capture", kind="neutral").status_code == 503


def test_closed_panel_ignores_late_yes(ui, admin, rig, monkeypatch):
    import tkinter as tk
    from tkinter import messagebox
    from presentation.native_privacy import _panel
    request(admin)
    stop = threading.Event()

    def ask(*args, **kwargs):
        stop.set()
        return True

    monkeypatch.setattr(tk.Tk, "lift", lambda self: self.record("lift"), raising=False)
    monkeypatch.setattr(messagebox, "askyesno", ask)
    thread = threading.Thread(target=_panel, args=(admin.control, stop, threading.Event()),
                              kwargs={"capture":rig.cap})
    thread.start()
    thread.join(4)
    assert not thread.is_alive()
    rig.factory.assert_not_called()
    assert rig.cap.worker is None


def test_old_window_cannot_cancel_new_ticket(admin, rig):
    key = request(admin)
    first = threading.Event()
    resumed = threading.Event()

    def read():
        first.set()
        assert resumed.wait(4)
        return False, None

    rig.camera.read.side_effect = read
    old = rig.cap.prompt(lambda _: True, preview=True)
    try:
        assert first.wait(4)
        rig.cap.cancel_preview(old)
    finally:
        resumed.set()
    finished(rig)
    assert status(admin, key)["state"] == "cancelled"
    first.clear()
    resumed.clear()
    assert admin.edit(key+"/capture", kind="neutral").status_code == 202
    current = rig.cap.prompt(lambda _: True, preview=True)
    try:
        assert first.wait(4)
        rig.cap.cancel_preview(old)
        rig.cap.hide_preview(old, True)
        rig.cap.preview_displayed(old)
        assert rig.cap.take_preview(old) is None
        assert rig.cap.preview_current(current)
        assert not rig.cap.preview.hidden and rig.cap.preview.start_at is None
    finally:
        resumed.set()
    rig.cap.worker.join(4)
    assert not rig.cap.worker.is_alive()
    assert status(admin, key)["state"] == "failed"
