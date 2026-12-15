import threading
import time
from contextlib import contextmanager


class UnsafeSystemStateError(RuntimeError):
    """The transition cannot complete safely."""


class SystemModeManager:
    """Shared admission barrier for input processing and suspend/resume."""

    def __init__(self, clock=None, *, release_held_actions=None):
        self._lock = threading.RLock()
        self._clock = clock or time.monotonic
        self._suspended = False
        self._generation = 0
        self._accept_after = float('-inf')
        self._release_held_actions = release_held_actions
        self._release_pending = False
        self._closing = False

    def suspend(self):
        # In-flight admitted work finishes before this transition returns.
        with self._lock:
            if not self._suspended:
                self._suspended = True
                self._generation += 1
                self._accept_after = self._clock()
                self._release_pending = self._release_held_actions is not None
            if self._release_pending:
                try:
                    self._release_held_actions()
                except Exception as error:
                    raise UnsafeSystemStateError(
                        "No se pudieron liberar las acciones mantenidas. "
                        "El sistema sigue suspendido. Vuelva a solicitar la suspensión."
                    ) from error
                self._release_pending = False

    def begin_close(self):
        # Close admission before waiting on input threads. The runtime alone
        # may still evaluate a final interval under the processing barrier.
        self._closing = True

    def shutdown(self):
        with self._lock:
            self._closing = True
            self.suspend()

    @property
    def release_pending(self):
        with self._lock:
            return self._release_pending

    def activate(self):
        with self._lock:
            if self._closing:
                raise UnsafeSystemStateError("El sistema se está cerrando.")
            if self._release_pending:
                raise UnsafeSystemStateError(
                    "La liberación sigue pendiente. Vuelva a solicitar la suspensión."
                )
            if self._suspended:
                self._suspended = False
                self._generation += 1
                self._accept_after = self._clock()

    def is_suspended(self):
        with self._lock:
            return self._suspended

    def is_active(self):
        return not self.is_suspended()

    @property
    def generation(self):
        with self._lock:
            return self._generation

    @contextmanager
    def processing(self, timestamp=None, generation=None, *, finalizing=False):
        # Callers hold this barrier through execution and metric recording.
        # A timestamp rejects events queued before the latest transition.
        with self._lock:
            yield (
                not self._suspended and (finalizing or not self._closing)
                and (timestamp is None or timestamp >= self._accept_after)
                and (generation is None or generation == self._generation)
            )
