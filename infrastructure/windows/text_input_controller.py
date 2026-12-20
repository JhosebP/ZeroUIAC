import ctypes
import math


def foreground():
    # Active top-level window and focused control in the foreground input queue.
    from ctypes import wintypes

    class GUIInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("windows", wintypes.HWND * 6), ("caret", wintypes.RECT)]

    info = GUIInfo()
    info.size = ctypes.sizeof(info)
    if ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info)) and all(info.windows[:2]):
        return tuple(info.windows[:2])
    return None


def sequence():
    return ctypes.windll.user32.GetClipboardSequenceNumber()

import threading
import time

from infrastructure.windows.keyboard_controller import KeyboardController
import pyperclip


class TextInputController:
    """
    Permite escribir texto reconocido
    por voz en la aplicación activa
    de Windows.

    Se utiliza el portapapeles para
    conservar correctamente caracteres
    Unicode como:

    á é í ó ú ñ ¿ ¡
    """

    # Serialize clipboard transactions across controller instances.
    _clipboard_lock = threading.Lock()

    def __init__(
        self,
        paste_delay=0.30, *, keyboard=None
    ):

        self.keyboard = keyboard if keyboard is not None else KeyboardController()

        delay = float(paste_delay)
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("paste_delay must be finite and non-negative")
        self.paste_delay = delay
        self.target = None
        self.permitted = lambda: True

    def select_target(self):
        self.target = foreground()
        return bool(self.target)

    def write_text(
        self,
        text,
        add_space=True
    ):
        """
        Inserta texto en la aplicación
        que actualmente tiene el foco.

        Restaura el texto previo del portapapeles si no detecta
        una copia externa posterior. True confirma el envío de Ctrl+V
        sin fallos detectados; no confirma que el destino lo consumió.
        False también puede indicar un fallo de restauración después
        de haber enviado el pegado: no se debe reintentar automáticamente.
        """

        if text is None:
            return False

        text = str(text).strip()

        if not text:
            return False

        if add_space:
            text += " "

        with self._clipboard_lock:
            try:
                target = self.target if self.target is not None else foreground()
                if not target or not self.permitted():
                    return False
                before = sequence()
                previous_clipboard = pyperclip.paste()
                if not before or sequence() != before or foreground() != target or not self.permitted():
                    return False
            except Exception:
                # Do not replace content that we cannot back up.
                return False

            success = False
            paste_attempted = False
            written = None
            try:
                try:
                    pyperclip.copy(text)
                finally:
                    written = sequence()
                if (written and pyperclip.paste() == text and sequence() == written
                        and foreground() == target and self.permitted()):
                    # A failed hotkey may already have sent some keys.
                    paste_attempted = True
                    self.keyboard.paste()
                    success = True
            except Exception:
                success = False
            finally:
                try:
                    # Ctrl+V dispatch does not acknowledge consumption by
                    # Word. Keep the text available for a configurable GUI
                    # grace period (300 ms by default), even if hotkey fails.
                    if paste_attempted and self.paste_delay > 0:
                        time.sleep(self.paste_delay)
                except Exception:
                    success = False
                finally:
                    try:
                        # Preserve a newer clipboard value from another app.
                        if written and pyperclip.paste() == text and sequence() == written:
                            pyperclip.copy(previous_clipboard)
                            if pyperclip.paste() != previous_clipboard:
                                success = False
                    except Exception:
                        success = False

            # True confirms dispatch and no detected transaction failure;
            # the destination application's actual insertion needs validation.
            return success
