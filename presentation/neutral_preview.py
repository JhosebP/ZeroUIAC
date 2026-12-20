"""Local-only camera view. The panel's Tk owner drives every update."""
import math
import sys
import tkinter as tk
from tkinter import ttk

from application.profiles.neutral_capture import PREPARATION_SECONDS


def request_attention(root):
    state = getattr(root, "state", None)
    if state is not None:
        try:
            if state() == "iconic":
                root.state("normal")
        except (tk.TclError, AttributeError):
            pass
    root.deiconify()
    root.lift()
    if sys.platform != "win32" or not hasattr(root, "winfo_id"):
        return
    import ctypes
    from ctypes import wintypes

    class FlashInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND),
                    ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                    ("dwTimeout", wintypes.DWORD)]

    # Tk's child HWND and the taskbar's top-level wrapper may differ.
    root.update_idletasks()
    user = ctypes.WinDLL("user32")
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = user.GetForegroundWindow.restype = wintypes.HWND
    user.FlashWindowEx.argtypes = [ctypes.POINTER(FlashInfo)]
    handle = user.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
    if handle and user.GetForegroundWindow() != handle:
        # FLASHW_TRAY, three notifications. Never seize foreground focus.
        info = FlashInfo(ctypes.sizeof(FlashInfo), handle, 2, 3, 0)
        user.FlashWindowEx(ctypes.byref(info))


class NeutralPreview:
    def __init__(self, root, capture, ticket):
        self.capture = capture
        self.ticket = ticket
        self.photo = None
        self.hidden = False
        window = self.window = tk.Toplevel(root)
        window.title("ZeroUI-AC · Posición neutral")
        window.transient(root)
        window.minsize(480, 510)
        window.protocol("WM_DELETE_WINDOW", self.cancel)
        window.bind("<Escape>", self.cancel)
        ttk.Label(window, text="Mira al frente en una postura cómoda.\n"
                  f"Al detectar tu rostro tendrás {PREPARATION_SECONDS} segundos para prepararte.",
                  padding=10).pack()
        self.image = ttk.Label(window, text="Preparando cámara…", anchor="center")
        self.image.pack(fill="both", expand=True, padx=10)
        self.info = ttk.Label(window, padding=10, anchor="center")
        self.info.pack(fill="x")
        self.toggle = ttk.Button(window, text="Ocultar imagen", command=self.toggle_image)
        cancel = ttk.Button(window, text="Cancelar medición (Esc)", command=self.cancel)
        for button in (self.toggle, cancel):
            button.pack(fill="x", padx=10, pady=4, ipady=12)
            button.bind("<Return>", lambda event: event.widget.invoke())
        cancel.focus_set()

    def clear_image(self, text):
        self.image.configure(image="", text=text)
        self.photo = None

    def toggle_image(self):
        self.hidden = not self.hidden
        self.capture.hide_preview(self.ticket, self.hidden)
        self.clear_image("Imagen oculta · La cámara continúa activa." if self.hidden else "Preparando imagen…")
        self.toggle.configure(text="Mostrar imagen" if self.hidden else "Ocultar imagen")

    def cancel(self, event=None):
        self.capture.cancel_preview(self.ticket)
        self.close()

    def refresh(self):
        if self.window is None:
            return False
        update = self.capture.take_preview(self.ticket)
        if update is None:
            self.close()
            return False
        phase, detected, remaining, frame = update
        if phase == "releasing":
            self.clear_image("Cerrando cámara…")
            self.info.configure(text="Espera la confirmación de cierre.")
            self.toggle.configure(state="disabled")
            return True
        if frame is not None and not self.hidden:
            photo = tk.PhotoImage(master=self.window, data=frame, format="PPM")
            # A grant can be revoked while Tk decodes a frame.
            with self.capture.control.lock, self.capture.control.boundary.lock:
                if self.capture.preview_current(self.ticket) and self.capture.phase != "releasing":
                    self.image.configure(image=photo, text="")
                    self.photo = photo
        if not self.capture.preview_current(self.ticket):
            self.close()
            return False
        if phase == "preparing":
            text = "Preparando cámara…"
        elif not detected:
            text = "Buscando tu rostro. Centra la cara y mira al frente."
        elif phase == "measuring":
            text = "Rostro detectado. Midiendo, mantén la posición."
        else:
            if self.hidden or self.photo is not None:
                self.capture.preview_displayed(self.ticket)
            seconds = PREPARATION_SECONDS if remaining is None else math.ceil(remaining)
            text = f"Rostro detectado. Prepárate · {seconds} s"
        self.info.configure(text=text)
        return True

    def close(self):
        if self.window is not None:
            window, self.window = self.window, None
            try:
                self.clear_image("")
            finally:
                window.destroy()
