import ctypes
from ctypes import wintypes

import pyautogui


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _Input(ctypes.Structure):
    # MOUSEINPUT is the largest member of the Windows INPUT union.
    _fields_ = [("type", wintypes.DWORD), ("mouse", _MouseInput)]


class MouseController:

    SAFE_MARGIN = 8
    LEFT_DOWN = 0x0002
    LEFT_UP = 0x0004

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

    """
    Controla las acciones del mouse de Windows
    mediante PyAutoGUI.
    """

    def __init__(self):
        pyautogui.PAUSE = 0
        pyautogui.FAILSAFE = True

        self.dragging = False

    def move_relative(
        self,
        dx,
        dy
    ):
        """
        Movimiento relativo protegido
        contra las esquinas de pantalla.
        """

        current_x, current_y = (
            pyautogui.position()
        )

        target_x = (
            current_x + dx
        )

        target_y = (
            current_y + dy
        )

        target_x, target_y = (
            self._clamp_point(
                target_x,
                target_y
            )
        )

        try:

            pyautogui.moveTo(
                target_x,
                target_y,
                duration=0
            )

            return True

        except pyautogui.FailSafeException:

            self._recover_cursor_from_corner()

            return False

    def move_to(
        self,
        x,
        y
    ):
        """
        Movimiento absoluto protegido
        contra las esquinas de pantalla.
        """

        target_x, target_y = (
            self._clamp_point(
                x,
                y
            )
        )

        try:

            pyautogui.moveTo(
                target_x,
                target_y,
                duration=0
            )

            return True

        except pyautogui.FailSafeException:

            self._recover_cursor_from_corner()

            return False

    def _release_drag_if_needed(self):
        """
        Libera un arrastre activo antes de
        ejecutar otra acción de botón.
    
        Evita que el estado interno quede
        diferente al estado físico de Windows.
        """
    
        return self.stop_drag()
    
    
    def left_click(self):
        """
        Ejecuta clic izquierdo.
    
        Si existía un arrastre activo,
        primero lo finaliza.
        """
    
        self._release_drag_if_needed()
    
        pyautogui.click(
            button="left"
        )
    
        return True
    
    
    def right_click(self):
        """
        Ejecuta clic derecho.
    
        Si existía un arrastre activo,
        primero lo finaliza.
        """
    
        self._release_drag_if_needed()
    
        pyautogui.click(
            button="right"
        )
    
        return True
    
    
    def double_click(self):
        """
        Ejecuta doble clic izquierdo.
    
        Si existía un arrastre activo,
        primero lo finaliza.
        """
    
        self._release_drag_if_needed()
    
        pyautogui.doubleClick(
            button="left",
            interval=0.15
        )
    
        return True
    
    
    def start_drag(self):
        """
        Mantiene presionado el botón izquierdo
        para comenzar una operación de arrastre.
        """
    
        if self.dragging:
            return False
    
        pyautogui.failSafeCheck()
        if ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000:
            return False
        self._send_drag_input(self.LEFT_DOWN)
    
        self.dragging = True
    
        return True
    
    
    def stop_drag(self):
        """
        Libera el botón izquierdo y finaliza
        la operación de arrastre.
        """
    
        if not self.dragging:
            return False
    
        self._send_drag_input(self.LEFT_UP)
    
        self.dragging = False
    
        return True 

    @staticmethod
    def _send_drag_input(flags):
        # PyAutoGUI's Windows mouseUp can swallow OS errors. SendInput tells
        # us whether Windows accepted the event, without moving the cursor.
        event = _Input(mouse=_MouseInput(dwFlags=flags))
        sent = ctypes.windll.user32.SendInput(
            1, ctypes.byref(event), ctypes.sizeof(event)
        )
        if sent != 1:
            raise OSError("Windows did not accept the drag input event.")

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
