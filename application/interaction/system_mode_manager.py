import threading
import time
from application.security.boundary import RunBoundary
from contextlib import contextmanager


class UnsafeSystemStateError(RuntimeError):
    """The transition cannot complete safely."""


class SystemModeManager:
    """Shared admission barrier for input processing and suspend/resume."""

    def __init__(self, clock=None, *, release_held_actions=None, on_transition=None, boundary=None,
                 inputs_pending=None):
        self._inputs_pending = inputs_pending
        self._on_transition = on_transition
        self._before_activation = None
        self._before_input = None
        self._depth = 0
        self._motion_after = float("-inf")
        self._settings_revision = 0
        self._factor_failure = None
        self._lock = threading.RLock()
        self._clock = clock or time.monotonic
        self._suspended = False
        self._generation = 0
        self._accept_after = float('-inf')
        self._release_held_actions = release_held_actions
        self._release_pending = False
        self.boundary = boundary or RunBoundary()

    def _observe(self, paused):
        if self._on_transition is not None:
            try:
                self._on_transition(paused)
            except Exception:
                # Measurement must never prevent physical release or activation.
                pass

    def suspend(self):
        # In-flight admitted work finishes before this transition returns.
        with self._lock:
            if not self._suspended:
                self._suspended = True
                self._settings_revision += 1
                self._generation += 1
                self._accept_after = self._clock()
                self._release_pending = self._release_held_actions is not None
                self._observe(True)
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
        self.boundary.close()

    def shutdown(self):
        self.begin_close()
        self.suspend()

    @property
    def release_pending(self):
        with self._lock:
            return self._release_pending

    def set_before_input(self, callback):
        with self._lock:
            self._before_input = callback

    @property
    def settings_revision(self):
        with self._lock:
            return self._settings_revision

    def set_factor_failure(self, callback):
        with self._lock:
            self._factor_failure = callback

    def factor_failure(self):
        with self._lock:
            if self._factor_failure:
                self._factor_failure()

    def invalidate_motion(self):
        with self._lock:
            self._settings_revision += 1
            self._motion_after = self._clock()

    def set_before_activation(self, callback):
        with self._lock:
            self._before_activation = callback

    def activate(self):
        with self._lock:
            if not self.boundary.permits():
                raise UnsafeSystemStateError("El sistema se está cerrando.")
            if self._release_pending:
                raise UnsafeSystemStateError(
                    "La liberación sigue pendiente. Vuelva a solicitar la suspensión."
                )
            if self._suspended:
                # Keep admission closed if the confirmed generation cannot be restored.
                if self._before_activation is not None:
                    self._before_activation()
                now = self._clock()
                with self.boundary.lock:
                    if not self.boundary.permits():
                        raise UnsafeSystemStateError("El sistema se está cerrando.")
                    self._suspended = False
                    self._generation += 1
                    self._accept_after = now
                self._observe(False)

    def is_suspended(self):
        with self._lock:
            return self._suspended or not self.boundary.permits()

    def is_active(self):
        return not self.is_suspended()

    @property
    def generation(self):
        with self._lock:
            return self._generation

    @contextmanager
    def processing(self, timestamp=None, generation=None, *, finalizing=False, motion=False, revision=None):
        # Callers hold this barrier through execution and metric recording.
        # A timestamp rejects events queued before the latest transition.
        with self._lock:
            if (not self._depth and self.boundary.permits() and not self._suspended
                    and not finalizing and self._before_input is not None):
                try:
                    self._before_input()
                except Exception as error:
                    # Failed restoration must not leave ordinary input admitted.
                    self.suspend()
                    raise UnsafeSystemStateError("Restauración adaptativa sin confirmar") from error
            self._depth += 1
            try:
                compatible = (
                    not self._suspended
                    and (timestamp is None or timestamp >= self._accept_after)
                    and (not motion or revision is None or revision == self._settings_revision)
                    and (not motion or timestamp is None or timestamp >= self._motion_after)
                    and (generation is None or generation == self._generation)
                )
                # Last decision before admitting this operation, after any callbacks.
                yield compatible and self.boundary.permits(terminal=finalizing)
            finally:
                self._depth -= 1
                # A failed UP must block the next event, even if the caller
                # handled the error (e.g. clipboard dispatch). Also drain other
                # owned inputs, such as a drag concurrent with a failed hotkey.
                if (not self._depth and not self._suspended and self._inputs_pending
                        and self._inputs_pending()):
                    try:
                        self.suspend()
                    except UnsafeSystemStateError:
                        # Keep release_pending. Only a subsequent suspension or
                        # shutdown may retry. Activation remains blocked.
                        print("Liberación de entradas sin confirmar. Sistema suspendido.")
