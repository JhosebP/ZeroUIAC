import ctypes
import time

import pyautogui

from infrastructure.windows.input_events import InputRejected, _Input, _MouseInput, held, send


class MouseController:
    """Ordinary PyAutoGUI motion and checked Win32 button and drag events."""

    SAFE_MARGIN = 8
    LEFT_DOWN = 0x0002
    LEFT_UP = 0x0004
    RIGHT_DOWN = 0x0008
    RIGHT_UP = 0x0010
    # MOVE | MOVE_NOCOALESCE | VIRTUALDESK | ABSOLUTE
    DRAG_MOVE = 0x0001 | 0x2000 | 0x4000 | 0x8000

    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79

    def get_virtual_screen_bounds(
        self
    ):
        """
        Devuelve el rectángulo completo
        del escritorio virtual de Windows.
    
        Puede incluir coordenadas negativas
        cuando existe un monitor a la izquierda
        o encima de la pantalla principal.
        """
    
        user32 = (
            ctypes.windll.user32
        )
    
        left = (
            user32.GetSystemMetrics(
                self.SM_XVIRTUALSCREEN
            )
        )
    
        top = (
            user32.GetSystemMetrics(
                self.SM_YVIRTUALSCREEN
            )
        )
    
        width = (
            user32.GetSystemMetrics(
                self.SM_CXVIRTUALSCREEN
            )
        )
    
        height = (
            user32.GetSystemMetrics(
                self.SM_CYVIRTUALSCREEN
            )
        )
    
        return (
            left,
            top,
            width,
            height
        )

    def _clamp_point(
        self,
        x,
        y
    ):
        """
        Mantiene el cursor dentro del
        escritorio virtual completo y evita
        sus esquinas extremas.
        """

        (
            left,
            top,
            width,
            height
        ) = (
            self.get_virtual_screen_bounds()
        )

        margin = (
            self.SAFE_MARGIN
        )

        min_x = (
            left + margin
        )

        min_y = (
            top + margin
        )

        max_x = max(
            min_x,
            left
            + width
            - 1
            - margin
        )

        max_y = max(
            min_y,
            top
            + height
            - 1
            - margin
        )

        safe_x = max(
            min_x,
            min(
                max_x,
                int(x)
            )
        )

        safe_y = max(
            min_y,
            min(
                max_y,
                int(y)
            )
        )

        return (
            safe_x,
            safe_y
        )

    def _recover_cursor_from_corner(
        self
    ):
        """
        Recupera el cursor cuando el
        FailSafe de PyAutoGUI detecta
        una esquina.

        Se mantiene FAILSAFE activado.
        """

        try:

            x, y = (
                pyautogui.position()
            )

            safe_x, safe_y = (
                self._clamp_point(
                    x,
                    y
                )
            )

            ctypes.windll \
                .user32 \
                .SetCursorPos(
                    safe_x,
                    safe_y
                )

        except Exception:
            pass

    def __init__(self):
        pyautogui.PAUSE = 0
        pyautogui.FAILSAFE = True

        self.dragging = False
        self._pending_up = None
        self.release_pending = False
        self.permitted = lambda: True

    def move_relative(self, dx, dy):
        return self._move(dx, dy, relative=True)

    def move_to(self, x, y):
        return self._move(x, y, relative=False)

    def _move(self, x, y, *, relative):
        try:
            if self.release_pending:
                raise RuntimeError("Pending button release.")
            if relative:
                current_x, current_y = pyautogui.position()
                x += current_x
                y += current_y
            x, y = self._clamp_point(x, y)
            if not self.dragging:
                pyautogui.moveTo(x, y, duration=0)
            else:
                pyautogui.failSafeCheck()
                if not self.permitted():
                    raise RuntimeError("Motion no longer admitted.")
                if not held(1):
                    # A missing state can also mean an inaccessible desktop.
                    # Only a checked UP can retire our previous DOWN.
                    self.stop_drag()
                    return False
                left, top, width, height = self.get_virtual_screen_bounds()
                if width <= 0 or height <= 0:
                    raise OSError("Invalid desktop geometry.")
                # Aim at the centre of the pixel in virtual desktop coordinates.
                dx = ((x - left) * 65536 + 32768) // width
                dy = ((y - top) * 65536 + 32768) // height
                if not (0 <= dx <= 65535 and 0 <= dy <= 65535):
                    raise OSError("Desktop geometry changed.")
                send(_Input(mouse=_MouseInput(dx=dx, dy=dy, dwFlags=self.DRAG_MOVE)))
            return True
        except pyautogui.FailSafeException:
            self.stop_drag()
            self._recover_cursor_from_corner()
            return False
        except BaseException:
            if not self.release_pending:
                self.stop_drag()
            raise

    def _down(self, vk, down, up):
        pyautogui.failSafeCheck()
        if not self.permitted():
            raise RuntimeError("Button input no longer admitted.")
        if held(vk):
            return False
        # Register before dispatch so interruption cannot orphan a button.
        self._pending_up = up
        self.release_pending = True
        try:
            send(_Input(mouse=_MouseInput(dwFlags=down)))
        except InputRejected:
            self._pending_up = None
            self.release_pending = False
            raise
        return True

    def _click(self, vk, down, up):
        self.stop_drag()
        try:
            if not self._down(vk, down, up):
                raise RuntimeError("Button already held.")
        finally:
            self.stop_drag()
        return True

    def left_click(self):
        return self._click(1, self.LEFT_DOWN, self.LEFT_UP)

    def right_click(self):
        return self._click(2, self.RIGHT_DOWN, self.RIGHT_UP)

    def double_click(self):
        self.left_click()
        time.sleep(0.15)
        return self.left_click()

    def start_drag(self):
        if self.dragging or self._pending_up is not None:
            return False
        try:
            if not self._down(1, self.LEFT_DOWN, self.LEFT_UP):
                return False
            self.dragging = True
            self.release_pending = False
            return True
        except BaseException:
            self.stop_drag()
            raise

    def stop_drag(self):
        if self._pending_up is None:
            return False
        self.release_pending = True
        send(_Input(mouse=_MouseInput(dwFlags=self._pending_up)))
        self._pending_up = None
        self.dragging = False
        self.release_pending = False
        return True

    def is_dragging(self):
        """
        Indica si actualmente existe
        una operación de arrastre.
        """

        return self.dragging

    def get_position(self):
        """
        Devuelve la posición actual
        del cursor en pantalla.
        """

        position = (
            pyautogui.position()
        )

        return (
            position.x,
            position.y
        )

    def get_screen_size(self):
        """
        Obtiene las dimensiones totales
        del escritorio virtual.
        """
    
        (
            _,
            _,
            width,
            height
        ) = (
            self.get_virtual_screen_bounds()
        )
    
        return (
            width,
            height
        )
