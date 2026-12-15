"""In-memory observations. No audio, text, coordinates or identifiers in the ring."""
from collections import Counter, deque


class SignalWindow:
    """Owned by SessionManager under its lock. One nominal adaptation interval."""
    VERSION = "008.3"
    # Eligibility only. The reward denominators remain those of the tracker.
    RESULTS = {"action_ok", "action_failed", "voice_error", "overlay_applied", "zoom_applied"}
    UNSAFE = {"cursor_failed", "cursor_unconfirmed", "zoom_unconfirmed",
              "overlay_failed", "not_executed", "result_unconfirmed", "measurement_failed",
              "feedback_failed"}
    SECONDS = 30.0
    LIMIT = 4096

    def __init__(self, now):
        self.generation = self.sequence = self.capture = 0
        self.pending = 0
        self.quarantined = False
        self.gap_reason = None
        self.last_invalid = self.lost_evidence = 0
        self.last_motion = {}
        self.start = self.segment = now
        self.paused_at = self.last_activity = self.dropped = None
        self.paused = 0.0
        self.ignored_commands = 0
        self.entries = deque(maxlen=self.LIMIT)
        self.totals = Counter()

    def transition(self, now, paused):
        if paused == (self.paused_at is not None):
            return
        if paused:
            self.paused_at = now
        else:
            self.paused += now - self.paused_at
            self.paused_at = None
        self.generation += 1
        self.pending = 0
        self.quarantined = False
        self.gap_reason = None
        self.last_motion.clear()
        self.entries.clear()
        self.segment = now
        self.last_activity = self.dropped = None

    def _evict(self):
        _, stage, seq, _, _, _ = self.entries.popleft()
        if stage in self.RESULTS or stage == "activity":
            self.lost_evidence = seq

    def record(self, now, stage, source=None, operation=None):
        if self.paused_at is not None:
            if stage == "ignored_command":
                self.ignored_commands += 1
            return
        if stage == "activity":
            self.last_activity = now
        if len(self.entries) == self.LIMIT:
            self.dropped = self.entries[0][0]
            self._evict()
        self.sequence += 1
        if stage in self.UNSAFE:
            self.last_invalid = self.sequence
        episode = False
        if stage == "cursor_accepted":
            episode = now - self.last_motion.get(source, float("-inf")) >= 1.0
            self.last_motion[source] = now
        self.entries.append((now, stage, self.sequence, source, episode, operation))
        self.totals[stage] += 1

    def timing(self, now):
        end = now if self.paused_at is None else self.paused_at
        total = max(0.0, now - self.start)
        active = max(0.0, end - self.start - self.paused)
        return {"total_seconds": total, "active_seconds": active,
                "suspended_seconds": max(0.0, total - active),
                "idle_seconds": max(0.0, end - (self.last_activity if self.last_activity is not None
                                                 else self.segment))}

    def snapshot(self, now, since=None):
        cutoff = now - self.SECONDS
        while self.entries and self.entries[0][0] <= cutoff:
            self._evict()
        self.capture += 1
        counts = Counter()
        by_source = {}
        period = Counter()
        episodes = 0
        groups = {}
        observed = set()
        for _, stage, seq, source, episode, operation in self.entries:
            counts[stage] += 1
            if source is not None:
                by_source.setdefault(source, Counter())[stage] += 1
            if since is None or seq > since:
                period[stage] += 1
                if source and stage in self.RESULTS | {"cursor_accepted"}:
                    observed.add(source)
                if source and stage in self.RESULTS:
                    key = source + "/" + (operation or "command")
                    group = groups.setdefault(key, {"attempts": 0, "failures": 0})
                    group["attempts"] += 1
                    group["failures"] += int(stage in ("voice_error", "action_failed"))
                episodes += episode
        truncated = self.dropped is not None and self.dropped > cutoff
        opportunities = sum(period[k] for k in self.RESULTS)
        expired = since is not None and self.lost_evidence > since
        unsafe = (self.last_invalid > since if since is not None
                  else any(counts[k] for k in self.UNSAFE))
        unsafe = unsafe or self.quarantined
        eligible = (self.paused_at is None and not truncated and not expired
                    and not self.pending and not unsafe and opportunities >= 5)
        attempts = counts["action_ok"] + counts["action_failed"]
        return {
            **self.timing(now),
            "signal_version": self.VERSION, "generation": self.generation,
            "capture_id": self.capture, "since": since, "sequence": self.sequence,
            "window_start": max(self.segment, cutoff), "window_end": now,
            "groups": groups, "observed": tuple(sorted(observed)),
            "pending_operations": self.pending, "expired": expired,
            "gap_reason": self.gap_reason if unsafe else None,
            "technical_gap": unsafe, "eligible": eligible,
            "opportunities": opportunities, "motor_episodes": episodes,
            "by_source": {k: dict(v) for k, v in by_source.items()},
            "suspended": self.paused_at is not None,
            "ignored_commands": self.ignored_commands,
            "window_seconds": 0.0 if self.paused_at is not None else min(self.SECONDS, now - self.segment),
            "truncated": truncated,
            "recent": dict(counts), "totals": dict(self.totals),
            "action_failure_rate": counts["action_failed"] / attempts if attempts and not truncated else None,
            "has_minimum_activity": opportunities >= 5 and not truncated,
            "has_activity": counts["activity"] > 0,
        }
