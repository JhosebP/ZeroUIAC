import pyautogui

from infrastructure.windows.input_events import InputRejected, _Input, _KeyboardInput, held, send


class KeyboardController:
    """Session-owned keys. The mode barrier serializes commands and cleanup."""

    _VK = {"ctrl": 0xA2, "win": 0x5B, "tab": 9, "enter": 13, "delete": 46,
           "left": 37, "up": 38, "right": 39, "down": 40,
           **{key: ord(key.upper()) for key in "cvxzsa"}}
    _EXTENDED = {"win", "delete", "left", "up", "right", "down"}

    def __init__(self):
        pyautogui.PAUSE = 0
        pyautogui.FAILSAFE = True
        self._owned = []
        self.permitted = lambda: True

    @property
    def release_pending(self):
        return bool(self._owned)

    def _emit(self, key, *, up):
        flags = (1 if key in self._EXTENDED else 0) | (2 if up else 0)
        send(_Input(type=1, keyboard=_KeyboardInput(wVk=self._VK[key], dwFlags=flags)))

    def release_owned(self):
        failure = None
        for key in reversed(self._owned.copy()):
            try:
                self._emit(key, up=True)
                self._owned.remove(key)
            except (Exception, KeyboardInterrupt) as error:
                failure = error
        if failure is not None:
            raise failure

    def _already_held(self, key):
        return (held(self._VK[key]) or (key == "ctrl" and held(0xA3))
                or (key == "win" and held(0x5C)))

    def _sequence(self, *keys):
        if self._owned:
            raise RuntimeError("Pending keyboard release.")
        # Avoid pressing a modifier when the target key is already in use.
        if any(self._already_held(key) for key in keys[1:]):
            raise RuntimeError("Key already held.")
        try:
            for key in keys:
                pyautogui.failSafeCheck()
                if not self.permitted():
                    raise RuntimeError("Keyboard input no longer admitted.")
                if self._already_held(key):
                    raise RuntimeError("Key already held.")
                self._owned.append(key)
                try:
                    self._emit(key, up=False)
                except InputRejected:
                    self._owned.pop()
                    raise
        finally:
            self.release_owned()

    def hotkey(self, modifier, key):
        self._sequence(modifier, key)

    def press(self, key):
        self._sequence(key)

    def copy(self):
        self.hotkey(
            "ctrl",
            "c"
        )

    def paste(self):
        self.hotkey(
            "ctrl",
            "v"
        )

    def cut(self):
        self.hotkey(
            "ctrl",
            "x"
        )

    def undo(self):
        self.hotkey(
            "ctrl",
            "z"
        )

    def save(self):
        self.hotkey(
            "ctrl",
            "s"
        )

    def select_all(self):
        self.hotkey(
            "ctrl",
            "a"
        )

    def delete_selected(self):
        """
        Elimina el elemento, texto o contenido
        seleccionado mediante la tecla Delete.
        """
    
        self.press(
            "delete"
        )

    def enter(self):
        self.press("enter")

    def switch_app(self):
        """
        Abre la Vista de tareas de Windows.
        """

        self.hotkey(
            "win",
            "tab"
        )

    def navigate_up(self):
        self.press(
            "up"
        )

    def navigate_down(self):
        self.press(
            "down"
        )

    def navigate_left(self):
        self.press(
            "left"
        )

    def navigate_right(self):
        self.press(
            "right"
        )
