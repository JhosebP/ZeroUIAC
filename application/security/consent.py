"""Transient device permissions and emergency stop independent of HTTP."""
from threading import Lock
from application.security.boundary import RunBoundary
from application.security.control import Control


class Consent:
    def __init__(self, context, visual):
        self.boundary = RunBoundary()
        self.control = Control((context.session_id, context.profile_id), boundary=self.boundary)
        self.required = ("microphone", "camera") if visual else ("microphone",)
        self.grants = set()
        self.withdrawn = self.boundary.withdrawn
        self.lock = Lock()
        self.resources = None
        self.suspended = False
        self.available = dict.fromkeys(self.required)
        self.devices = {d: "sin comprobar" for d in self.required}

    def request(self, ask):
        for device in self.required:
            if self.withdrawn.is_set() or not ask(device):
                self.withdraw()
                return False
            self.grants.add(device)
        return not self.withdrawn.is_set()

    def allowed(self, device):
        return device in self.grants and self.boundary.permits()

    def check(self, device):
        if not self.allowed(device):
            raise PermissionError("Dispositivo no autorizado")

    def report(self, device, state):
        with self.lock:
            self.devices[device] = state
            if state in ("abierto", "abierta", "captura observada"):
                self.available[device] = True
            elif state == "apertura fallida":
                self.available[device] = False

    def snapshot(self):
        with self.lock:
            return {d: {"required": True, "authorized": self.allowed(d), "state": state,
                        "withdrawn": self.withdrawn.is_set(), "available": self.available[d],
                        "interaction_suspended": self.suspended,
                        "capture_observed": state == "captura observada",
                        "release_unknown": state == "liberación sin confirmar"} for d, state in self.devices.items()}

    def withdraw(self):
        resources = self.resources
        mode = resources.mode if resources else None
        # Production shares the same boundary. Also close a preassembled mode
        # supplied by an embedding application before publishing withdrawal.
        with self.boundary.lock:
            if self.withdrawn.is_set():
                return
            if mode is not None and mode.boundary is not self.boundary:
                mode.boundary.close(withdraw=True)
            self.boundary.close(withdraw=True)

        # Neither the credential lock nor long-running evaluation can delay
        # publication. The boundary already rejects grants and token use.
        try:
            if resources:
                if mode:
                    mode.begin_close()
                if resources.voice:
                    resources.voice.stop_event.set()
                if mode:
                    resources._attempt("liberación", mode.shutdown)
                if resources.runtime:
                    resources._attempt("cancelación", lambda: resources.runtime.set_adaptation_enabled(False))
        finally:
            self.control.revoke(close=True)
