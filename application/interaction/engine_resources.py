"""One owner per engine run, always closed inside ProfileLifecycle.motor()."""
from threading import Event, Thread, current_thread

from application.interaction.system_mode_manager import UnsafeSystemStateError


def _report(message, **options):
    try:
        print(message, **options)
    except (OSError, ValueError):
        # A closed console must not interrupt the remaining shutdown callbacks.
        pass


class EngineResources:
    def __init__(self):
        self.mode = self.mouse = self.magnifier = self.zoom = None
        self.overlay = self.vision = self.voice = self.api = None
        self.coordinator = self.runtime = None
        self.errors = []
        self.closed = False
        self.sessions = None
        self.started = False

    def _error(self, name, error):
        self.errors.append(error)
        _report(f"ERROR DE CIERRE ({name}): {type(error).__name__}")

    def _attempt(self, name, callback):
        try:
            callback()
        except (Exception, KeyboardInterrupt) as error:
            self._error(name, error)

    def _watch(self, done):
        # Also report waits inside native cleanup, admission barriers and joins.
        interval = 5
        while not done.wait(interval):
            _report("Cierre pendiente. El motor mantiene la exclusión. "
                  "Si el proceso no responde, se requiere inspección.", flush=True)
            if interval == 5 and self.overlay is not None:
                try:
                    detail = self.overlay.shutdown_diagnostic()
                    if isinstance(detail, str) and detail:
                        _report(detail, flush=True)
                except Exception:
                    pass
            interval = 60

    def close(self):
        if self.closed:
            return
        self.closed = True
        done = Event()
        monitor = Thread(target=self._watch, args=(done,), daemon=True)
        self._attempt("monitor", monitor.start)
        try:
            self._close()
        finally:
            done.set()

    def _close(self):
        if self.mode is not None:
            self._attempt("admisión", self.mode.begin_close)
        # Retain handles even when a component clears its own reference.
        overlay_worker = getattr(self.overlay, "_thread", None)
        workers = [
            getattr(self.voice, "thread", None),
            getattr(self.runtime, "_thread", None),
            overlay_worker,
            getattr(self.magnifier, "_worker_thread", None),
            getattr(self.api, "_thread", None),
        ]
        if self.voice is not None:
            self._attempt("voz", self.voice.stop)
        if self.coordinator is not None:
            self._attempt("coordinador", self.coordinator.stop)
        consent = getattr(self, "consent", None)
        if consent and consent.withdrawn.is_set() and self.runtime:
            self._attempt("cancelación", lambda: self.runtime.set_adaptation_enabled(False))
        if self.runtime is not None:
            self._attempt("adaptación", self.runtime.stop)
        if self.mode is not None:
            self._attempt("acciones", self.mode.shutdown)
        elif self.mouse is not None:
            self._attempt("ratón", self.mouse.stop_drag)

        if self.vision is not None:
            self._attempt("visión", self.vision.close)
        if self.overlay is not None:
            self._attempt("superposición", self.overlay.stop)
        if self.zoom is not None:
            before = len(self.errors)
            self._attempt("zoom", self.zoom.close)
            if len(self.errors) != before and self.magnifier is not None:
                self._attempt("ampliación", self.magnifier.close)
        elif self.magnifier is not None:
            self._attempt("ampliación", self.magnifier.close)

        if self.api is not None:
            self._attempt("API", self.api.stop)

        pause = Event()
        interrupt_reported = False
        for worker in workers:
            if not isinstance(worker, Thread) or worker is current_thread():
                continue
            if worker.is_alive():
                _report(f"Esperando al trabajador {worker.name}. Exclusión retenida.", flush=True)
            while worker.is_alive():
                try:
                    # Do not let an interrupted join report a false exit on Windows.
                    pause.wait(0.1)
                except KeyboardInterrupt:
                    if not interrupt_reported:
                        _report("Cierre en curso. Se mantiene el bloqueo.", flush=True)
                        interrupt_reported = True

            if worker is overlay_worker and self.overlay is not None:
                try:
                    self.overlay.observe_termination(worker)
                except Exception:
                    pass

        native_errors = getattr(self.magnifier, "release_errors", ())
        if isinstance(native_errors, (tuple, list)):
            for error in native_errors:
                self._error("ampliación", error)
        if self.voice is not None and isinstance(self.voice.release_error, BaseException):
            self._error("liberación de micrófono sin confirmar", self.voice.release_error)


def stop_interaction(system_mode_manager, api_server, voice_service, coordinator, adaptive_runtime):
    """Compatibility entry point for callers that own only the interaction services."""
    resources = EngineResources()
    resources.mode, resources.api = system_mode_manager, api_server
    resources.voice, resources.coordinator = voice_service, coordinator
    resources.runtime = adaptive_runtime
    resources.close()
    for error in resources.errors:
        if not isinstance(error, UnsafeSystemStateError):
            raise error
    return not resources.errors
