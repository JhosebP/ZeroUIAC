import math
import threading
import time

from modules.adaptation.signal_window import SignalWindow
from modules.adaptation.interaction_outcome_tracker import InteractionOutcomeTracker

from datetime import (
    datetime,
    timezone
)

from uuid import uuid4

from modules.adaptation.session_metrics import (
    SessionMetrics
)

from modules.adaptation.fatigue_estimator import (
    FatigueEstimator
)


class _RewardPeriod:
    """Sequential observations local to one provisional adjustment."""

    def __init__(self, transition_id, clock, required, revision):
        self.identity = uuid4().hex
        self.revision = revision
        self.integrity = 0
        self.required = required
        self.transition_id = transition_id
        self.metrics = SessionMetrics(clock)
        self.cursor = InteractionOutcomeTracker()
        self.valid = True
        self.used = {}

    def record(self, event):
        # A producer can have captured its event before waiting for admission.
        try:
            timestamp = float(event.timestamp)
        except (TypeError, ValueError, OverflowError, AttributeError):
            self.valid = False
            return
        if not math.isfinite(timestamp) or timestamp < self.metrics.started_at:
            self.valid = False
            return
        self.metrics.record_event(event)
        self.cursor.record_cursor_event(event)

    def snapshot(self):
        metrics = self.metrics.snapshot()
        return {
            "id": self.transition_id, "used": dict(self.used),
            "identity": self.identity, "integrity": self.integrity,
            "revision": self.revision,
            "interval_samples": metrics["action_interval_samples"],
            "interval": metrics["average_action_interval_seconds"],
            "switches": metrics["user_channel_switches"],
            "vectors": self.cursor.cursor_samples,
            "corrections": self.cursor.correction_events,
            "correction_rate": self.cursor.get_correction_rate(),
        }


class SessionManager:
    """
    Gestiona el ciclo de vida de una
    sesión de uso de ZeroUI-AC.

    Puede persistir el resumen final
    mediante un componente inyectado.
    """

    def __init__(
        self,
        persistence=None,
        fatigue_estimator=None, *, clock=None, outcome_tracker=None, channels=None
    ):

        self._lock = (
            threading.RLock()
        )

        self._clock = clock or time.monotonic
        self._tracker = outcome_tracker
        self._channels = channels
        self._signals = None
        self._period = None
        self._active = False

        self._session_id = None
        self._started_at = None

        self._metrics = None

        self._last_summary = None

        self._persistence = (
            persistence
        )

        self._fatigue_estimator = (
            fatigue_estimator
            or FatigueEstimator()
        )

        self._last_persistence_error = (
            None
        )

    @property
    def is_active(self):

        with self._lock:

            return self._active

    @property
    def session_id(self):

        with self._lock:

            return self._session_id

    def start_session(self, session_id=None):
        """
        Inicia una nueva sesión.

        Si ya existe una sesión activa,
        devuelve su identificador actual.
        """

        with self._lock:

            if self._active:

                return (
                    self._session_id
                )

            self._session_id = (
                session_id or str(uuid4())
            )

            self._started_at = (
                datetime.now(
                    timezone.utc
                )
            )

            self._metrics = (
                SessionMetrics(self._clock)
            )

            if self._tracker is not None:
                self._tracker.reset()
            self._signals = SignalWindow(self._metrics.started_at)
            self._result_offset = (0, 0)
            self._active = True

            self._last_persistence_error = (
                None
            )

            return (
                self._session_id
            )

    def begin_reward_period(self, transition_id, baseline, *, required=None, revision=None):
        # Called after apply, under the same admission barrier as the coordinator.
        with self._lock:
            evidence = baseline["evidence"]
            if (not self._active or self._session_id != baseline["session_id"]
                    or self._signals.generation != evidence["generation"]
                    or self._signals.sequence != evidence["sequence"]
                    or self._signals.pending):
                return None
            self._period = _RewardPeriod(transition_id, self._clock, required, revision)
            start = self._period.metrics.started_at
            return start, self._signals.timing(start)["active_seconds"]

    def seal_reward_period(self, snapshot, transition_id, revision, expires):
        """Atomically retire the exact cut that was evaluated, or reject it.

        Admission and controller locks remain held by the caller. Only the clock
        and local fields are read here. Reward and Q-table work stay outside.
        """
        with self._lock:
            now = self._clock()
            period = self._period
            cut = snapshot["reward_period"]
            view = snapshot["evidence"]
            signals = self._signals
            if (now > expires or not self._active or self._session_id != snapshot["session_id"]
                    or period is None or not period.valid
                    or period.identity != cut["identity"]
                    or period.transition_id != transition_id or cut["id"] != transition_id
                    or period.integrity != cut["integrity"]
                    or period.revision != revision or cut["revision"] != revision
                    or signals.generation != view["generation"]
                    or signals.sequence != view["sequence"]
                    or signals.pending or signals.quarantined or signals.paused_at is not None
                    or not view["eligible"] or view["technical_gap"]):
                return False
            # Linearization point. Old tickets cannot address a later period.
            self._period = None
            return True

    def end_reward_period(self):
        with self._lock:
            self._period = None

    def observe(self, stage, source=None, operation=None):
        with self._lock:
            if self._active:
                self._signals.record(self._clock(), stage, source, operation)

    def evidence_token(self):
        with self._lock:
            if self._active:
                return self._signals, self._signals.generation, self._period

    def invalidate_evidence(self, token, reason):
        with self._lock:
            if token is not None and token == self.evidence_token():
                self._signals.record(self._clock(), "measurement_failed")
                self._signals.gap_reason = reason

    def fail_evidence(self, token, reason):
        # Independent of observe(). Even a broken clock/recorder cannot
        # turn a missing result into usable evidence in this segment.
        with self._lock:
            if token is None or token != self.evidence_token():
                return
            try:
                if self._period is not None:
                    self._period.integrity += 1
                sequence = self._signals.sequence
                self.invalidate_evidence(token, reason)
                if (token == self.evidence_token()
                        and self._signals.last_invalid <= sequence):
                    self._signals.quarantined = True
                    self._signals.gap_reason = "invalidation_unconfirmed"
            except Exception:
                self._signals.quarantined = True
                self._signals.gap_reason = "invalidation_failed"

    def parameter_used(self, token, key, value, *, event=None, stage=None, revision=None):
        """Credit only the admitted event at its technical outcome, including failure."""
        with self._lock:
            if token is None or token != self.evidence_token():
                return
            period = self._period
            if period is None or period.required is None:
                return
            required, expected = period.required
            if event is None or event.source.value != key:
                return
            if required == key + "_sensitivity_factor" and stage == "cursor_accepted":
                value = event.payload.get("adaptive_factor")
                revision = event.payload.get("adaptive_revision")
            elif required != key or stage not in (
                    "action_ok", "action_failed", "overlay_applied", "zoom_applied", "cursor_accepted"):
                return
            period.integrity += 1
            if revision != period.revision or value != expected:
                self.fail_evidence(token, "consumption_unverified")
                return
            period.used[required] = value

    def failed_actions(self):
        with self._lock:
            return self._signals.totals["action_failed"]

    def begin_batch_event(self):
        with self._lock:
            if self._active:
                if self._period is not None:
                    self._period.integrity += 1
                self._signals.pending += 1
                return self.evidence_token()

    def finish_batch_event(self, token):
        with self._lock:
            if token[:2] == (self._signals, self._signals.generation):
                self._signals.pending -= 1

    def observe_mode(self, paused):
        with self._lock:
            if self._active:
                self._period = None
                previous = self._signals.generation
                self._signals.transition(self._clock(), paused)
                if not paused and previous != self._signals.generation and self._tracker is not None:
                    # An old missing measurement remains missing in the historical
                    # totals. Compare only changes since admission reopened.
                    self._signals.quarantined = True
                    self._result_offset = self._result_difference(
                        self._tracker.snapshot(), self._signals.totals)
                    self._signals.quarantined = False
                self._metrics.break_sequence()
                if paused and self._tracker is not None:
                    self._tracker.break_sequence()

    @staticmethod
    def _result_difference(outcomes, totals):
        return (outcomes["action_successes"] - totals.get("action_ok", 0),
                outcomes["action_failures"] - totals.get("action_failed", 0))

    def signal_snapshot(self):
        with self._lock:
            if not self._active:
                return None
            snapshot = self.get_adaptive_snapshot()
            view = snapshot["evidence"]
            estimate = self._fatigue_estimator.estimate(snapshot)
            if "outcomes" in view:
                outcomes = view["outcomes"]
                view["outcome_samples"] = {
                    "actions": outcomes["action_attempts"],
                    "drags": outcomes["drag_successes"] + outcomes["drag_failures"],
                    "cursor": outcomes["cursor_samples"],
                }
            return dict(view, session_id=self._session_id, fatigue=estimate,
                        segment_id=(self._session_id, view["generation"]),
                        channels=tuple(self._channels or ()))

    def get_adaptive_snapshot(self, since=None):
        with self._lock:
            snapshot = self.get_snapshot()
            if snapshot is not None:
                view = self._signals.snapshot(self._clock(), since)
                snapshot["evidence"] = view
                if self._period is not None:
                    snapshot["reward_period"] = self._period.snapshot()
                    required = self._period.required
                    if required and self._period.used.get(required[0]) != required[1]:
                        view.update(eligible=False, technical_gap=True,
                                    gap_reason=view["gap_reason"] or "consumption_unverified")
                    if not self._period.valid:
                        view["eligible"] = False
                        view["technical_gap"] = True
                if self._tracker is not None:
                    try:
                        outcomes = self._tracker.snapshot()
                    except Exception:
                        view["eligible"] = False
                        view["technical_gap"] = True
                    else:
                        view["outcomes"] = outcomes
                        if outcomes["drag_active"]:
                            view["pending_operations"] += 1
                            view["eligible"] = False
                        totals = view["totals"]
                        if self._result_difference(outcomes, totals) != self._result_offset:
                            view["technical_gap"] = True
                            view["eligible"] = False
                else:
                    view["eligible"] = False
                snapshot["channels"] = self._channels
                snapshot["active_seconds"] = view["active_seconds"]
            return snapshot

    def record_event(
        self,
        event
    ):
        """
        Registra un evento únicamente
        cuando existe una sesión activa.
        """

        with self._lock:

            if (
                not self._active
                or self._metrics
                is None
            ):

                return False

            if event is None or self._signals.paused_at is not None:
                return False
            self._signals.record(self._clock(), "activity")
            self._metrics.record_event(event)
            if self._period is not None:
                self._period.record(event)

            return True

    def _timed_metrics(self):
        # One monotonic instant for the entire public or persisted summary.
        now = self._clock()
        metrics = self._metrics.snapshot(now=now)
        timing = self._signals.timing(now)
        metrics["active_seconds"] = timing["active_seconds"]
        metrics["suspended_seconds"] = timing["suspended_seconds"]
        if self._signals.paused_at is None:
            metrics["idle_seconds"] = timing["idle_seconds"]
        return metrics

    def get_snapshot(self):
        """
        Devuelve el estado actual
        de la sesión activa.
        """

        with self._lock:

            if (
                not self._active
                or self._metrics
                is None
            ):

                return None

            return {
                "session_id":
                    self._session_id,

                "started_at":
                    self._started_at
                    .isoformat(),

                "metrics":
                    self._timed_metrics()
            }

    def _estimate_fatigue(
        self,
        metrics_snapshot
    ):
        """
        Obtiene el estado operativo
        de fatiga de forma segura.

        Una falla del estimador no debe
        impedir cerrar la sesión.
        """

        try:

            estimate = (
                self._fatigue_estimator
                .estimate(
                    metrics_snapshot
                )
            )

            if not estimate.available:
                return {"level": "unavailable", "score": None, "components": {},
                        "coverage": "unavailable"}
            return {
                "coverage": "full" if len(estimate.available_components) == 5 else "partial",
                "score":
                    estimate.score,

                "level":
                    estimate.level,

                "components": {
                    name: getattr(estimate, name + "_component")
                    for name in estimate.available_components
                }
            }

        except Exception:

            return {
                "coverage": "unknown",
                "score": None,

                "level":
                    "unavailable",

                "components": {}
            }

    def end_session(self):
        """
        Finaliza la sesión activa,
        calcula el índice operativo
        de fatiga y persiste el resumen
        cuando existe almacenamiento
        configurado.
        """

        with self._lock:

            if (
                not self._active
                or self._metrics
                is None
            ):

                return None

            ended_at = (
                datetime.now(
                    timezone.utc
                )
            )

            metrics_snapshot = self._timed_metrics()

            fatigue = (
                self._estimate_fatigue({
                    "metrics": metrics_snapshot,
                    "channels": self._channels,
                    "active_seconds": metrics_snapshot["active_seconds"],
                })
            )

            summary = {
                "session_id":
                    self._session_id,

                "started_at":
                    self._started_at
                    .isoformat(),

                "ended_at":
                    ended_at
                    .isoformat(),

                "metrics":
                    metrics_snapshot,

                "fatigue":
                    fatigue,
            }

            self._last_summary = (
                summary
            )

            self._active = False
            self._period = None

            self._session_id = None
            self._started_at = None
            self._metrics = None

            persistence = (
                self._persistence
            )

        # La escritura a disco se realiza
        # después de liberar el lock de sesión.
        if persistence is not None:

            try:

                persistence.save(
                    summary
                )

                with self._lock:

                    self._last_persistence_error = (
                        None
                    )

            except Exception as error:

                # Un problema de disco nunca
                # debe impedir finalizar
                # correctamente la sesión.
                with self._lock:

                    self._last_persistence_error = (
                        f"{type(error).__name__}: "
                        f"{error}"
                    )

        return summary

    def get_last_summary(self):

        with self._lock:

            return (
                self._last_summary
            )

    def get_last_persistence_error(
        self
    ):

        with self._lock:

            return (
                self._last_persistence_error
            )
