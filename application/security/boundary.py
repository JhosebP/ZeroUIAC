"""Short publication barrier for one engine run. Never join workers or do I/O here."""
from threading import Event, RLock


class RunBoundary:
    def __init__(self):
        self.lock = RLock()
        self.closing = False
        self.withdrawn = Event()

    def close(self, *, withdraw=False):
        with self.lock:
            self.closing = True
            if withdraw:
                self.withdrawn.set()

    def permits(self, *, terminal=False):
        # Normal shutdown retains the final interval. Withdrawal never does.
        with self.lock:
            return not self.withdrawn.is_set() and (terminal or not self.closing)
