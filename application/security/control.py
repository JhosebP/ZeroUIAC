"""One engine, one control grant. Only the native owner opens and decides."""
import secrets
import threading
import time
from contextlib import contextmanager
from application.security.boundary import RunBoundary


class Control:
    def __init__(self, context, clock=time.monotonic, *, boundary=None, scope="engine"):
        if scope not in ("engine", "administration"):
            raise ValueError("Invalid authority")
        self.scope = scope
        self.grant_id = 0
        self.on_grant_change = None
        self.context = context
        self.clock = clock
        self.lock = threading.RLock()
        self.boundary = boundary or RunBoundary()
        self._closed = False
        self.session = "unlinked"
        self.phase = "idle"
        self.deadline = 0
        self.code = self._proof = self._bearer = None
        self.attempts = 0

    @property
    def closed(self):
        return self._closed or not self.boundary.permits()

    @contextmanager
    def _grant(self):
        # Clock and HTTP contention stay outside the publication barrier.
        with self.lock:
            self._expire()
            with self.boundary.lock:
                yield not self.closed

    def _expire(self):
        if self.phase in ("open", "pending", "approved") and self.clock() >= self.deadline:
            self.phase = "expired"
            self._proof = None

    def status(self):
        with self.lock:
            self._expire()
            return self.session, self.phase, self.code

    def open_window(self):
        deadline = self.clock() + 60
        with self.lock, self.boundary.lock:
            if self.closed:
                return
            self.phase = "open"
            self.code = self._proof = None
            self.deadline = deadline
            self.attempts = 0

    def request(self):
        with self._grant() as live:
            if not live or self.phase != "open":
                return 403, {}
            self.phase = "pending"
            self.code = secrets.token_hex(5)
            self._proof = secrets.token_urlsafe(32)
            return 200, {"code": self.code, "proof": self._proof}

    def decide(self, code, approve, *, replace=False):
        with self._grant() as live:
            if not live or self.phase != "pending" or code != self.code:
                return False
            if approve and self._bearer and not replace:
                return False
            self.phase = "approved" if approve else "rejected"
            if not approve:
                self._proof = None
            return True

    def exchange(self, code, proof):
        with self._grant() as live:
            if not live:
                return 403, {}
            if self.attempts >= 10:
                return 429, {}
            self.attempts += 1
            if (self.phase not in ("approved", "pending") or self.code != code
                    or not isinstance(proof, str) or not proof.isascii()
                    or not secrets.compare_digest(self._proof, proof)):
                return 403, {}
            if self.phase == "pending":
                return 202, {}
            self.phase, self._proof = "consumed", None
            self.session = "active"
            self.grant_id += 1
            if self.on_grant_change:
                self.on_grant_change()
            self._bearer = secrets.token_urlsafe(32)
            return 200, {"token": self._bearer}

    def valid(self, header):
        with self.lock, self.boundary.lock:
            return bool(not self.closed and self._bearer and header.isascii()
                        and secrets.compare_digest("Bearer " + self._bearer, header))

    def revoke(self, *, close=False):
        with self.lock:
            self.grant_id += 1
            if self.on_grant_change:
                self.on_grant_change()
            self._closed |= close
            self.session, self.phase = "revoked", "idle"
            self._bearer = self._proof = self.code = None
