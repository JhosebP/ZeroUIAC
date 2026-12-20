import math
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.adaptive_safety import (
    SafetyJournal, SessionVetoes, Verdict, automatic_review, valid_reference,
    comparable, target, configuration, expected_change, mask, observation,
)
import threading
import time

from dataclasses import dataclass

from modules.adaptation.adaptive_state import (
    AdaptiveStateBuilder
)

from modules.adaptation.q_learning_agent import (
    QLearningAgent
)

from modules.adaptation.reward_function import (
    RewardCalculator,
    RewardContext
)

from modules.adaptation.fatigue_estimator import (
    FatigueEstimator
)


@dataclass(frozen=True)
class AdaptationStepResult:

    action: object
    changed: bool

    reward: object

    fatigue_score: float

    state_key: tuple

    epsilon: object = None
    parameters_before: object = None
    parameters_after: object = None
    weights_before: object = None
    weights_after: object = None
    action_failure_rate: object = None
    drag_failure_rate: object = None
    correction_rate: object = None
    # Presentation metadata. Defaults preserve older callers/tests.
    evaluated_action: object = None
    evaluation_status: str = "not_evaluated"
    action_failure_evaluable: object = None
    drag_failure_evaluable: object = None
    correction_evaluable: object = None
    last_discarded_action: object = None
    last_discard_status: object = None
    last_discard_diagnostic: object = None
    last_restored: object = None


class AdaptiveRuntimeController:
    """
    Coordina el aprendizaje adaptativo
    durante una sesión.

    Nunca ejecuta acciones sobre Windows.

    La adaptación se realiza por ventanas
    temporales y no por frame de cámara.
    """

    USER_SOURCE_KEYS = (
        "voice",
        "head",
        "limb",
        "gesture",
    )

    def __init__(
        self,
        session_manager,
        action_applier,
        state_builder=None,
        q_agent=None,
        reward_calculator=None,
        fatigue_estimator=None,
        interaction_outcome_tracker=None,
        adaptation_interval_seconds=30.0,
        worker_poll_seconds=1.0,
        min_user_events=1,
        clock=None,
        on_adaptation=None,
        system_mode_manager=None,
        checkpoint=None,
        review=None,
        available=None,
    ):
        self.checkpoint = checkpoint
        self._vetoes = SessionVetoes()
        self._safety = SafetyJournal(getattr(checkpoint, "profile_id", None))
        self._review = review
        self._available = available
        self._sequence = 0
        self._pending_id = None
        self._origin = None

        if adaptation_interval_seconds < 0:

            raise ValueError(
                "El intervalo adaptativo "
                "no puede ser negativo."
            )

        if worker_poll_seconds <= 0:

            raise ValueError(
                "El intervalo de consulta "
                "debe ser mayor que cero."
            )

        if min_user_events < 1:

            raise ValueError(
                "min_user_events debe ser "
                "al menos 1."
            )

        self.session_manager = (
            session_manager
        )

        self.action_applier = (
            action_applier
        )
        self.on_adaptation = on_adaptation
        self.system_mode_manager = system_mode_manager
        self._system_generation = (
            system_mode_manager.generation if system_mode_manager is not None else None
        )

        self.state_builder = (
            state_builder
            or AdaptiveStateBuilder()
        )

        self.q_agent = (
            q_agent
            or QLearningAgent()
        )

        self.reward_calculator = (
            reward_calculator
            or RewardCalculator()
        )

        self.fatigue_estimator = (
            fatigue_estimator
            or FatigueEstimator()
        )

        self.interaction_outcome_tracker = (
            interaction_outcome_tracker
        )

        self.adaptation_interval_seconds = (
            float(
                adaptation_interval_seconds
            )
        )

        self.worker_poll_seconds = (
            float(
                worker_poll_seconds
            )
        )

        self.min_user_events = int(
            min_user_events
        )

        self._clock = (
            clock
            or time.monotonic
        )

        self._lock = (
            threading.RLock()
        )

        self._stop_event = (
            threading.Event()
        )

        self._thread = None

        self._running = False

        self._baseline_snapshot = None

        self._baseline_outcome_snapshot = (
            None
        )

        self._previous_state = None
        self._previous_action = None

        self._last_adaptation_time = None
        if hasattr(type(system_mode_manager), "set_before_activation"):
            system_mode_manager.set_before_activation(self._before_activation)
            system_mode_manager.set_before_input(self._before_input)
            if hasattr(type(session_manager), "fail_evidence"):
                system_mode_manager.set_factor_failure(
                    lambda: session_manager.fail_evidence(
                        session_manager.evidence_token(), "factor_fallback"))

        self._last_reward = None
        self._last_error = None
        self._last_discard = None

    @property
    def is_running(self):

        with self._lock:

            return self._running

    def _metrics(
        self,
        snapshot
    ):

        if not snapshot:
            return {}

        return (
            snapshot.get(
                "metrics",
                snapshot
            )
            or {}
        )

    def _user_event_count(
        self,
        snapshot
    ):

        metrics = self._metrics(
            snapshot
        )

        source_counts = (
            metrics.get(
                "source_counts",
                {}
            )
            or {}
        )

        return sum(
            max(
                0,
                int(
                    source_counts.get(
                        source,
                        0
                    )
                    or 0
                )
            )
            for source
            in self.USER_SOURCE_KEYS
        )

    def _user_event_delta(
        self,
        previous_snapshot,
        current_snapshot
    ):

        return max(
            0,
            self._user_event_count(
                current_snapshot
            )
            - self._user_event_count(
                previous_snapshot
            )
        )

    @staticmethod
    def _safe_number(
        value,
        default=0.0
    ):

        try:
            value = float(value)
            return value if math.isfinite(value) else default
        except (TypeError, ValueError, OverflowError):
            return default

    def _session_snapshot(self):
        if hasattr(type(self.session_manager), "get_adaptive_snapshot"):
            baseline = self._baseline_snapshot or {}
            since = baseline.get("evidence", {}).get("sequence")
            return self.session_manager.get_adaptive_snapshot(since)
        return self.session_manager.get_snapshot()

    def safety_status(self):
        with self._lock:
            result = self._safety.snapshot()
            result["vetoes"] = deepcopy(list(self._vetoes.entries.values()))
            result["policy_configured"] = self._review is not None
            result["effective"] = (self._safety.enabled and not self._safety.blocked
                                   and self._review is not None)
            result["state"] = ("restore_error" if self._safety.blocked else
                               "disabled" if not self._safety.enabled else
                               "policy_pending" if self._review is None else
                               "provisional" if self._safety.current else "waiting")
            return result

    def set_adaptation_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Se requiere una decisión booleana.")
        mode = self.system_mode_manager
        with (mode.processing(finalizing=True) if mode else nullcontext()):
            with self._lock:
                if self._safety.enabled != enabled or self._safety.blocked:
                    self._discard("disabled" if not enabled else "restart",
                                  diagnostic="disabled" if not enabled else "restart")
                    self._baseline_snapshot = None
                    self._safety.enabled = enabled
                    self._safety.record("waiting" if enabled else "disabled", "application")
                return self.safety_status()

    def _reject_drift(self):
        pending = self._safety.current
        if pending and configuration(self.action_applier) != pending["provisional"]:
            self._safety.enabled = False
            self._last_error = "Configuración adaptativa no verificable"
            self._discard("critical", diagnostic="configuration_drift")
            self._baseline_snapshot = None
            return True
        return False

    def _before_input(self):
        with self._lock:
            if self._safety.blocked:
                raise RuntimeError("Restauración adaptativa pendiente")
            if self._reject_drift():
                return
            if self._safety.current and self._clock() > self._safety.current["expires"]:
                self._discard("expired", diagnostic="expired_evidence")
                self._baseline_snapshot = None

    def _allowed(self, snapshot):
        allowed, rejected = mask(snapshot, self.action_applier, self._available)
        allowed = self._vetoes.restrict(
            snapshot.get("session_id"), allowed, configuration(self.action_applier), rejected)
        if rejected:
            self._safety.record("mask", "constraints", rejected=rejected)
        return allowed

    def _assess(self, snapshot):
        pending = self._safety.current
        after = observation(snapshot, self._safety.profile)
        pending["after"] = after
        if configuration(self.action_applier) != pending["provisional"]:
            return Verdict.CRITICAL
        if not pending["changed"]:
            return Verdict(self._review(deepcopy(pending["before"]), deepcopy(after)))
        source = self._previous_action.value.split("_")[1]
        try:
            available = self._available() if self._available else after["observed"]
        except Exception:
            return Verdict.DISCARD
        if source not in (available or ()):
            return Verdict.DISCARD
        before = pending["before"]
        if "evidence" in snapshot and not comparable(before, after):
            return Verdict.DISCARD
        return Verdict(self._review(deepcopy(before), deepcopy(after)))

    def _before_activation(self):
        with self._lock:
            self._discard("reactivation", diagnostic="suspension_reactivation")

    def _evidence_diagnostic(self, snapshot, baseline, delta):
        evidence = snapshot.get("evidence")
        if evidence is None:
            return "insufficient_evidence"
        gap = evidence.get("gap_reason")
        if gap == "consumption_unverified":
            return "unverified_consumption"
        if evidence.get("expired"):
            return "expired_evidence"
        if evidence.get("pending_operations"):
            return "pending_operations"
        if evidence.get("technical_gap") or evidence.get("truncated"):
            return "technically_invalid_evidence"
        if evidence.get("suspended"):
            return "suspension_reactivation"
        if snapshot.get("session_id") != baseline.get("session_id"):
            return "incompatible_windows"
        previous = baseline.get("evidence", {})
        if evidence.get("generation") != previous.get("generation"):
            return "incompatible_windows"
        try:
            elapsed = evidence["window_end"] - baseline.get("applied_at", previous["window_end"])
        except (KeyError, TypeError):
            return "incompatible_windows"
        if elapsed < 0:
            return "incompatible_windows"
        if elapsed > self.adaptation_interval_seconds + self.worker_poll_seconds:
            return "expired_evidence"
        if (self._pending_id is not None
                and snapshot.get("reward_period", {}).get("id") != self._pending_id):
            return "incompatible_windows"
        if not evidence.get("eligible"):
            if evidence.get("opportunities", 0) < self.min_user_events:
                return "insufficient_evidence"
            return "invalid_reference"
        if delta < self.min_user_events:
            return "insufficient_evidence"
        return "invalid_reference"

    def _eligible(self, snapshot, outcomes):
        baseline = self._baseline_snapshot
        if self._reject_drift():
            return False
        evidence = snapshot.get("evidence")
        delta = self._user_event_delta(baseline, snapshot)
        enough = delta >= self.min_user_events
        if evidence is not None:
            # A delayed worker cannot validate an old adjustment with fresh,
            # unrelated observations. Allow one polling period of scheduling lag.
            previous = baseline.get("evidence", {})
            elapsed = evidence["window_end"] - baseline.get("applied_at", previous["window_end"])
            if self._pending_id is not None:
                enough = enough and snapshot.get("reward_period", {}).get("id") == self._pending_id
            timely = (self._pending_id is None or
                      0 <= elapsed <= self.adaptation_interval_seconds + self.worker_poll_seconds)
            enough = (enough and timely and evidence["eligible"]
                      and snapshot["session_id"] == baseline["session_id"]
                      and evidence["generation"] == previous.get("generation"))
        if enough:
            return True
        # Expired evidence cannot be reused for a later provisional action.
        if evidence is not None:
            diagnostic = self._evidence_diagnostic(snapshot, baseline, delta)
            if self._safety.current:
                self._safety.current["after"] = observation(snapshot, self._safety.profile)
            gap = evidence.get("gap_reason")
            details = {"gap_reason": gap} if gap else {}
            self._discard("insufficient_or_invalid", diagnostic=diagnostic, **details)
            self._baseline_snapshot = snapshot
            self._baseline_outcome_snapshot = outcomes
            self._last_adaptation_time = self._clock()
        return False

    def _window_action_interval(
        self,
        previous_metrics,
        current_metrics
    ):

        previous_samples = max(
            0,
            int(
                self._safe_number(
                    previous_metrics.get(
                        "action_interval_samples",
                        0
                    )
                )
            )
        )

        current_samples = max(
            0,
            int(
                self._safe_number(
                    current_metrics.get(
                        "action_interval_samples",
                        0
                    )
                )
            )
        )

        sample_delta = max(
            0,
            current_samples
            - previous_samples
        )

        if sample_delta == 0:
            return 0.0

        previous_average = max(
            0.0,
            self._safe_number(
                previous_metrics.get(
                    "average_action_interval_seconds",
                    0.0
                )
            )
        )

        current_average = max(
            0.0,
            self._safe_number(
                current_metrics.get(
                    "average_action_interval_seconds",
                    0.0
                )
            )
        )

        previous_total = (
            previous_average
            * previous_samples
        )

        current_total = (
            current_average
            * current_samples
        )

        interval_total = max(
            0.0,
            current_total
            - previous_total
        )

        return (
            interval_total
            / sample_delta
        )

    def _get_outcome_snapshot(self, snapshot=None):
        if snapshot and "evidence" in snapshot:
            return snapshot["evidence"].get("outcomes", {})

        if (
            self.interaction_outcome_tracker
            is None
        ):
            return {}

        try:

            return (
                self.interaction_outcome_tracker
                .snapshot()
                or {}
            )

        except Exception:

            return {}


    def _counter_delta(
        self,
        previous,
        current,
        key
    ):

        previous_value = max(
            0,
            int(
                self._safe_number(
                    previous.get(
                        key,
                        0
                    )
                )
            )
        )

        current_value = max(
            0,
            int(
                self._safe_number(
                    current.get(
                        key,
                        0
                    )
                )
            )
        )

        return max(
            0,
            current_value
            - previous_value
        )


    def _window_outcome_rates(
        self,
        previous,
        current
    ):

        action_attempts = (
            self._counter_delta(
                previous,
                current,
                "action_attempts"
            )
        )

        action_failures = (
            self._counter_delta(
                previous,
                current,
                "action_failures"
            )
        )

        if action_attempts > 0:

            action_failure_rate = min(1.0, action_failures / action_attempts)

        else:

            action_failure_rate = 0.0


        drag_successes = (
            self._counter_delta(
                previous,
                current,
                "drag_successes"
            )
        )

        drag_failures = (
            self._counter_delta(
                previous,
                current,
                "drag_failures"
            )
        )

        completed_drags = (
            drag_successes
            + drag_failures
        )

        if completed_drags > 0:

            drag_failure_rate = (
                drag_failures
                / completed_drags
            )

        else:

            drag_failure_rate = 0.0


        cursor_samples = (
            self._counter_delta(
                previous,
                current,
                "cursor_samples"
            )
        )

        corrections = (
            self._counter_delta(
                previous,
                current,
                "correction_events"
            )
        )

        if cursor_samples > 0:

            correction_rate = min(1.0, corrections / cursor_samples)

        else:

            correction_rate = 0.0


        return {
            "action_failure_rate":
                action_failure_rate,

            "drag_failure_rate":
                drag_failure_rate,

            "correction_rate":
                correction_rate,

            "technical_failures": (
                action_failures
                + drag_failures
            ),
        }

    def _build_reward_context(
        self,
        previous_snapshot,
        current_snapshot,
        previous_outcome=None,
        current_outcome=None
    ):

        previous_metrics = (
            self._metrics(
                previous_snapshot
            )
        )

        current_metrics = (
            self._metrics(
                current_snapshot
            )
        )

        previous_errors = max(
            0,
            int(
                self._safe_number(
                    previous_metrics.get(
                        "voice_error_events",
                        0
                    )
                )
            )
        )

        current_errors = max(
            0,
            int(
                self._safe_number(
                    current_metrics.get(
                        "voice_error_events",
                        0
                    )
                )
            )
        )

        error_delta = max(
            0,
            current_errors
            - previous_errors
        )

        # Session state and fatigue remain cumulative. Only the sequential
        # terms use local references. Legacy snapshot providers have no period.
        period = current_snapshot.get("reward_period")
        if period is not None:
            switch_delta = period["switches"]
        else:
            switch_delta = self._counter_delta(
                previous_metrics, current_metrics, "user_channel_switches")

        previous_duration = self._safe_number(previous_snapshot.get(
            "active_seconds", previous_metrics.get("duration_seconds", 0.0)))
        current_duration = self._safe_number(current_snapshot.get(
            "active_seconds", current_metrics.get("duration_seconds", 0.0)))

        duration_delta = max(
            0.0,
            current_duration
            - previous_duration
        )

        if duration_delta > 0.0:

            switch_rate = (
                switch_delta
                * 60.0
                / duration_delta
            )

        else:

            switch_rate = 0.0

        latency = (period["interval"] if period is not None else
                   self._window_action_interval(previous_metrics, current_metrics))

        fatigue = (
            self.fatigue_estimator
            .estimate(
                current_snapshot
            )
        )

        has_activity = (
            self._user_event_delta(
                previous_snapshot,
                current_snapshot
            )
            > 0
        )

        previous_outcome = (
            previous_outcome
            or {}
        )

        current_outcome = (
            current_outcome
            or {}
        )

        outcome_rates = (
            self._window_outcome_rates(
                previous_outcome,
                current_outcome
            )
        )

        if period is not None:
            outcome_rates["correction_rate"] = period["correction_rate"]

        return RewardContext(
            success=(
                has_activity
                and error_delta == 0
                and outcome_rates[
                    "technical_failures"
                ] == 0
            ),

            error=(
                error_delta > 0
            ),

            latency_seconds=(
                latency
            ),

            switch_rate=(
                switch_rate
            ),

            fatigue_level=(
                fatigue.score
            ),

            action_failure_rate=(
                outcome_rates[
                    "action_failure_rate"
                ]
            ),

            drag_failure_rate=(
                outcome_rates[
                    "drag_failure_rate"
                ]
            ),

            correction_rate=(
                outcome_rates[
                    "correction_rate"
                ]
            ),
        )

    def _observation_snapshot(self, attribute):
        """A missing or failing diagnostic source must not block adaptation."""
        try:
            manager = getattr(self.action_applier, attribute, None)
            return manager.snapshot() if manager is not None else None
        except Exception:
            return None

    def _begin_action(self):
        # Capture before choose_action, which can also create a new Q row.
        self._sequence += 1
        self._origin = (
            self.q_agent.get_persistence_snapshot(),
            self.checkpoint.generation if self.checkpoint is not None else None,
            self._observation_snapshot("parameters_manager"),
            self._observation_snapshot("channel_weights"),
        )
        self._pending_id = self._sequence

    def _consume(self):
        if hasattr(type(self.session_manager), "end_reward_period"):
            self.session_manager.end_reward_period()
        self._safety.current = None
        self._pending_id = None
        self._previous_state = self._previous_action = self._origin = None

    def _discard(self, reason="cancelled", status="discarded", *, diagnostic=None, **details):
        if self._origin is None:
            return
        pending = self._safety.current
        discarded_action = pending.get("action") if isinstance(pending, dict) else None
        try:
            self._restore()
        except Exception as error:
            self._safety.blocked = True
            self._safety.enabled = False
            self._safety.record("restore_error", type(error).__name__,
                                diagnostic="restore_failure", restored=False)
            if not self._last_error:
                self._last_error = f"Restauración adaptativa fallida: {type(error).__name__}"
            raise
        self._safety.blocked = False
        record = dict(details)
        if diagnostic is not None:
            record["diagnostic"] = diagnostic
        record["restored"] = True
        self._safety.record(status, reason, **record)
        self._last_discard = {
            "action": discarded_action,
            "status": status,
            "reason": reason,
            "diagnostic": diagnostic,
            "restored": True,
        }
        if self.system_mode_manager is not None and (
                self._safety.current is None or self._safety.current["changed"] or reason == "critical"):
            self.system_mode_manager.invalidate_motion()
        self._consume()

    def _restore(self):
        if self._origin is not None:
            (table, epsilon), generation, parameters, weights = self._origin
            self.q_agent.restore_persistence_snapshot(table, epsilon, replace=True)
            if self.checkpoint is not None:
                self.checkpoint.restore_generation(generation)
            else:
                if parameters is not None:
                    self.action_applier.parameters_manager.restore(parameters)
                if weights is not None:
                    self.action_applier.channel_weights.restore(weights)
            if (self.q_agent.get_persistence_snapshot() != (table, epsilon)
                    or (parameters is not None and self.action_applier.parameters_manager.snapshot() != parameters)
                    or (weights is not None and self.action_applier.channel_weights.snapshot() != weights)
                    or (self.checkpoint is not None and self.checkpoint.generation != generation)):
                raise RuntimeError("No se confirmó la generación restaurada")

    @contextmanager
    def _transaction(self):
        with self._lock:
            try:
                yield
            except BaseException as error:
                self._last_error = f"{type(error).__name__}: {error}"
                self._baseline_snapshot = None
                if not self._safety.blocked:
                    try:
                        self._discard("transaction_error", diagnostic="transaction_error")
                    except Exception as restore:
                        error.add_note(f"Restauración fallida: {type(restore).__name__}")
                raise

    @contextmanager
    def _publication(self, terminal):
        # Caller owns mode and runtime. Evidence sealing, scoring, restoration,
        # persistence and subscriber callbacks must not hold this short lock.
        mode = self.system_mode_manager
        if mode is None:
            yield True
            return
        with mode.boundary.lock:
            yield mode.boundary.permits(terminal=terminal)

    def _cancel_closing(self):
        self._discard("closing", diagnostic="closing_cancellation")
        self._baseline_snapshot = None

    def _record_diagnostic(self, status, reason, **details):
        history = self._safety.history
        if history:
            last = history[-1]
            if (last.get("status") == status and last.get("reason") == reason
                    and all(last.get(key) == value for key, value in details.items())):
                return
        self._safety.record(status, reason, **details)

    @staticmethod
    def _source_for_action(action):
        if isinstance(action, str):
            parts = action.split("_")
            if len(parts) == 3 and parts[2] == "sensitivity":
                return parts[1]
            if len(parts) == 3 and parts[2] == "weight":
                return parts[1]
        return None

    def _reference_diagnostic(self, snapshot, before, after):
        evidence = snapshot.get("evidence") or {}
        gap = evidence.get("gap_reason")
        if gap == "consumption_unverified":
            return "unverified_consumption"
        if evidence.get("pending_operations"):
            return "pending_operations"
        if evidence.get("expired"):
            return "expired_evidence"
        if evidence.get("technical_gap") or evidence.get("truncated"):
            return "technically_invalid_evidence"
        if evidence.get("suspended"):
            return "suspension_reactivation"
        before = before or {}
        after = after or {}
        if (before.get("session") != after.get("session")
                or before.get("generation") != after.get("generation")
                or before.get("signal_version") != after.get("signal_version")
                or before.get("channels") != after.get("channels")
                or before.get("profile") != after.get("profile")
                or before.get("observed") != after.get("observed")):
            return "incompatible_windows"
        if self._review is automatic_review:
            if not valid_reference(before) or not valid_reference(after):
                return "invalid_reference"
            if not comparable(before, after) or after.get("since") != before.get("sequence"):
                return "incompatible_windows"
        elif not comparable(before, after):
            if not before.get("eligible") or not after.get("eligible"):
                return "invalid_reference"
            return "incompatible_windows"
        return "review_discard"

    def _verdict_diagnostic(self, snapshot, verdict):
        pending = self._safety.current
        if verdict == Verdict.DETERIORATION:
            return "deterioration"
        if verdict == Verdict.CRITICAL:
            if (pending is not None
                    and configuration(self.action_applier) != pending.get("provisional")):
                return "configuration_drift"
            return "critical_evidence"
        if pending is None:
            return "invalid_reference"
        after = pending.get("after") or observation(snapshot, self._safety.profile)
        if not pending.get("changed"):
            return self._reference_diagnostic(snapshot, pending.get("before"), after)
        source = self._source_for_action(pending.get("action"))
        try:
            available = self._available() if self._available else after.get("observed")
        except Exception:
            available = ()
        if source is None or source not in (available or ()):
            return "invalid_reference"
        before = pending.get("before")
        if "evidence" in snapshot and not comparable(before, after):
            return self._reference_diagnostic(snapshot, before, after)
        return self._reference_diagnostic(snapshot, before, after)

    def _seal_diagnostic(self, snapshot, pending):
        if pending is None:
            return "invalid_reference"
        if self._pending_id != pending.get("transition"):
            return "incompatible_windows"
        if pending.get("owner") != str(getattr(self.checkpoint, "profile_id", None)):
            return "incompatible_windows"
        if configuration(self.action_applier) != pending.get("provisional"):
            return "configuration_drift"
        if "evidence" in snapshot:
            try:
                if self._clock() > pending["expires"]:
                    return "expired_evidence"
            except (KeyError, TypeError):
                return "incompatible_windows"
            evidence = snapshot.get("evidence") or {}
            gap = evidence.get("gap_reason")
            if gap == "consumption_unverified":
                return "unverified_consumption"
            if evidence.get("expired"):
                return "expired_evidence"
            if evidence.get("pending_operations"):
                return "pending_operations"
            if evidence.get("technical_gap") or evidence.get("truncated"):
                return "technically_invalid_evidence"
            if evidence.get("suspended"):
                return "suspension_reactivation"
            if not evidence.get("eligible"):
                return "invalid_reference"
            return "incompatible_windows"
        return "incompatible_windows"

    def _seal(self, snapshot):
        # The mode barrier serializes suspension and configuration publication.
        # The controller lock serializes cancellation, step and finalize.
        pending = self._safety.current
        revision = self.system_mode_manager.settings_revision if self.system_mode_manager else None
        valid = (pending is not None and self._safety.enabled and not self._safety.blocked
                 and self._pending_id == pending["transition"]
                 and pending["owner"] == str(getattr(self.checkpoint, "profile_id", None))
                 and configuration(self.action_applier) == pending["provisional"])
        if valid and "evidence" in snapshot:
            valid = self.session_manager.seal_reward_period(
                snapshot, self._pending_id, revision, pending["expires"])
        if not valid:
            self._discard("stale_evidence", diagnostic=self._seal_diagnostic(snapshot, pending))
            self._baseline_snapshot = None
        return valid

    def _evaluate(self, snapshot, outcomes, current_state, *, terminal):
        # Both paths own the same lock. Consume before any subsequent choice.
        if self._pending_id is None:
            return None, None
        verdict = self._assess(snapshot)
        if verdict != Verdict.ACCEPT:
            if verdict == Verdict.DETERIORATION:
                pending = self._safety.current
                try:
                    context = self._build_reward_context(
                        self._baseline_snapshot, snapshot, self._baseline_outcome_snapshot, outcomes)
                    if context.fatigue_level is not None:
                        pending["diagnostic_reward"] = self.reward_calculator.calculate(context)
                except Exception as error:
                    # Diagnostics must never prevent restoration.
                    pending["reward_error"] = type(error).__name__
                if not self._seal(snapshot):
                    return None, None
                with self._publication(terminal) as live:
                    if live:
                        self._vetoes.reject(pending)
                if not live:
                    self._cancel_closing()
                    return None, None
            if verdict == Verdict.CRITICAL:
                self._safety.enabled = False
                self._last_error = "Configuración adaptativa no verificable"
            self._discard(verdict.value,
                          "rollback" if verdict == Verdict.DETERIORATION else "discarded",
                          diagnostic=self._verdict_diagnostic(snapshot, verdict))
            self._baseline_snapshot = None
            return None, None
        context = self._build_reward_context(
            self._baseline_snapshot, snapshot, self._baseline_outcome_snapshot, outcomes
        )
        if context.fatigue_level is None:
            return None, context
        reward = self.reward_calculator.calculate(context)
        allowed = self._allowed(snapshot) if not terminal else None
        if not self._seal(snapshot):
            return None, None
        # The session cut has been retired. Withdrawal can still win until
        # this commit, including while the cut was being checked.
        with self._publication(terminal) as live:
            if live:
                self.q_agent.update(
                    state=self._previous_state, action=self._previous_action,
                    reward=reward, next_state=current_state, terminal=terminal,
                    next_allowed=allowed,
                )
                self.q_agent.decay_exploration()
                if self.checkpoint is not None:
                    self.checkpoint.confirm(self.q_agent)
        if not live:
            self._cancel_closing()
            return None, None
        self._safety.record("confirmed", "evaluated", reward=reward, terminal=terminal)
        self._consume()
        self._last_reward = reward
        return reward, context

    def _rate_availability(self, snapshot, previous_outcome, current_outcome, *, period_used):
        action_attempts = self._counter_delta(previous_outcome, current_outcome, "action_attempts")
        completed_drags = (
            self._counter_delta(previous_outcome, current_outcome, "drag_successes")
            + self._counter_delta(previous_outcome, current_outcome, "drag_failures")
        )
        period = snapshot.get("reward_period")
        if period_used and period is not None:
            correction_samples = period.get("vectors", 0)
        else:
            correction_samples = self._counter_delta(
                previous_outcome, current_outcome, "cursor_samples")
        return {
            "action_failure_evaluable": action_attempts > 0,
            "drag_failure_evaluable": completed_drags > 0,
            "correction_evaluable": correction_samples > 0,
        }

    def step(
        self,
        force=False
    ):
        if self.system_mode_manager is None:
            return self._step_active(force)

        # The shared barrier makes learning and its notification atomic
        # with respect to suspension, without stopping the worker thread.
        with self.system_mode_manager.processing() as active:
            if not active or self._rebaseline_after_system_transition():
                return None
            return self._step_active(force)

    def _rebaseline_after_system_transition(self):
        """Called inside the shared barrier, only while the system is active."""
        generation = self.system_mode_manager.generation
        with self._lock:
            if generation == self._system_generation:
                return False

            self._baseline_snapshot = self._session_snapshot()
            self._baseline_outcome_snapshot = self._get_outcome_snapshot(self._baseline_snapshot)
            self._last_adaptation_time = self._clock()
            self._discard(diagnostic="suspension_reactivation")
            # Do not credit a pre-suspension action with a post-resume reward.
            self._previous_state = None
            self._previous_action = None
            self._system_generation = generation
            return True

    def _step_active(self, force=False):
        """
        Ejecuta como máximo un ciclo
        de adaptación.
        """

        with self._transaction():
            if (self._stop_event.is_set() or not self._safety.enabled
                    or self._safety.blocked or self._review is None):
                return None
            snapshot = (
                self._session_snapshot()
            )

            outcome_snapshot = (
                self._get_outcome_snapshot(snapshot)
            )

            if snapshot is None:
                self._discard("session_ended", diagnostic="session_ended")
                self._baseline_snapshot = None
                return None

            now = self._clock()

            if (
                self._baseline_snapshot
                is None
            ):

                self._baseline_snapshot = (
                    snapshot
                )

                self._baseline_outcome_snapshot = (
                    outcome_snapshot
                )

                self._last_adaptation_time = (
                    now
                )

                return None

            if (
                not force
                and self._last_adaptation_time
                is not None
                and now
                - self._last_adaptation_time
                < self.adaptation_interval_seconds
            ):

                return None

            if not self._eligible(snapshot, outcome_snapshot):
                return None

            current_state = (
                self.state_builder
                .build(
                    snapshot
                )
            )

            fatigue = (
                self.fatigue_estimator
                .estimate(
                    snapshot
                )
            )

            if fatigue.score is None:
                self._discard(diagnostic="insufficient_evidence")
                return None
            pending_before = self._safety.current
            reward, context = self._evaluate(
                snapshot, outcome_snapshot, current_state, terminal=False
            )
            if self._baseline_snapshot is None or self._pending_id is not None:
                return None
            evaluated_action = None
            evaluation_status = "not_evaluated"
            if reward is not None:
                evaluation_status = "confirmed"
                if isinstance(pending_before, dict) and pending_before.get("action"):
                    try:
                        evaluated_action = AdaptiveAction(pending_before["action"])
                    except ValueError:
                        evaluated_action = pending_before["action"]
            if self._review is automatic_review and not valid_reference(
                    observation(snapshot, self._safety.profile)):
                self._record_diagnostic("waiting", "invalid_reference",
                                        diagnostic="invalid_reference")
                return None
            mode = self.system_mode_manager
            if mode is not None and not mode.boundary.permits():
                self._cancel_closing()
                return None
            self._begin_action()
            allowed = self._allowed(snapshot)
            action = self.q_agent.choose_action(current_state, allowed=allowed)
            self._safety.record("proposed", "agent", transition=self._sequence,
                                action=action.value if isinstance(action, AdaptiveAction) else None)
            if not isinstance(action, AdaptiveAction) or action not in allowed:
                self._discard("not_permitted", "rejected", diagnostic="action_not_permitted")
                self._baseline_snapshot = None
                return None
            before = configuration(self.action_applier)
            parameters_before = self._observation_snapshot("parameters_manager")
            weights_before = self._observation_snapshot("channel_weights")
            with self._publication(False) as live:
                if live:
                    changed = self.action_applier.apply(action)
            if not live:
                self._cancel_closing()
                return None
            after = configuration(self.action_applier)
            if (bool(changed) != (action != AdaptiveAction.NO_CHANGE)
                    or after != expected_change(before, action, self.action_applier)):
                self._discard("unexpected_effect", "rejected", diagnostic="unexpected_effect")
                self._baseline_snapshot = None
                return None
            if changed and self.system_mode_manager is not None:
                self.system_mode_manager.invalidate_motion()
            if "evidence" in snapshot:
                required = None
                if changed and self._review is automatic_review:
                    group, key, _, _ = target(action)
                    required = (key, after[group][key])
                boundary = self.session_manager.begin_reward_period(
                    self._pending_id, snapshot, required=required,
                    revision=self.system_mode_manager.settings_revision if self.system_mode_manager else None)
                if boundary is None:
                    self._discard(diagnostic="incompatible_windows")
                    self._baseline_snapshot = None
                    return None
                snapshot["applied_at"], snapshot["active_seconds"] = boundary
                now = self._clock()
            applied = snapshot.get("applied_at", now)
            self._safety.current = {
                "owner": str(getattr(self.checkpoint, "profile_id", None)),
                "minimum_events": self.min_user_events, "interval": self.adaptation_interval_seconds,
                "tolerance": self.worker_poll_seconds,
                "transition": self._sequence, "action": action.value, "changed": bool(changed),
                "initial_state": current_state.as_key(), "previous": before, "provisional": after,
                "applied": applied, "expires": applied + self.adaptation_interval_seconds + self.worker_poll_seconds,
                "before": observation(snapshot, self._safety.profile),
            }
            self._safety.record("admitted", "permitted")
            parameters_after = self._observation_snapshot("parameters_manager")
            weights_after = self._observation_snapshot("channel_weights")

            # Reuse the reward context; the first step has no reward yet.
            base_outcomes = self._baseline_outcome_snapshot or {}
            try:
                rates = (
                    {
                        "action_failure_rate": context.action_failure_rate,
                        "drag_failure_rate": context.drag_failure_rate,
                        "correction_rate": context.correction_rate,
                    }
                    if context is not None
                    else self._window_outcome_rates(
                        base_outcomes,
                        outcome_snapshot,
                    )
                )
            except Exception:
                rates = {}
            try:
                availability = self._rate_availability(
                    snapshot, base_outcomes, outcome_snapshot,
                    period_used=context is not None,
                )
            except Exception:
                availability = {}
            discard = self._last_discard
            self._last_discard = None
            last_discarded_action = None
            if discard and discard.get("action"):
                try:
                    last_discarded_action = AdaptiveAction(discard["action"])
                except (TypeError, ValueError):
                    last_discarded_action = discard.get("action")

            self._previous_state = (
                current_state
            )

            self._previous_action = (
                action
            )

            self._baseline_snapshot = (
                snapshot
            )

            self._baseline_outcome_snapshot = (
                outcome_snapshot
            )

            self._last_adaptation_time = (
                now
            )

            self._last_reward = (
                reward
            )

            result = AdaptationStepResult(
                action=action,
                changed=changed,
                reward=reward,
                fatigue_score=(
                    fatigue.score
                ),
                state_key=(
                    current_state.as_key()
                ),
                epsilon=self.q_agent.epsilon,
                parameters_before=parameters_before,
                parameters_after=parameters_after,
                weights_before=weights_before,
                weights_after=weights_after,
                action_failure_rate=rates.get("action_failure_rate"),
                drag_failure_rate=rates.get("drag_failure_rate"),
                correction_rate=rates.get("correction_rate"),
                evaluated_action=evaluated_action,
                evaluation_status=evaluation_status,
                action_failure_evaluable=availability.get("action_failure_evaluable"),
                drag_failure_evaluable=availability.get("drag_failure_evaluable"),
                correction_evaluable=availability.get("correction_evaluable"),
                last_discarded_action=last_discarded_action,
                last_discard_status=discard.get("status") if discard else None,
                last_discard_diagnostic=discard.get("diagnostic") if discard else None,
                last_restored=discard.get("restored") if discard else None,
            )

        # External observation runs after committing the step and outside
        # the runtime lock. It cannot roll back or interrupt learning.
        if self.on_adaptation is not None:
            try:
                self.on_adaptation(result)
            except Exception:
                pass
        return result

    def finalize(self):
        if self.system_mode_manager is None:
            return self._finalize_active()

        with self.system_mode_manager.processing(finalizing=True) as active:
            if not active:
                with self._lock:
                    self._discard(diagnostic="closing_cancellation")
                return None
            if self._rebaseline_after_system_transition():
                return None
            return self._finalize_active()

    def _finalize_active(self):
        """
        Aprende del último intervalo sin
        aplicar una nueva modificación.
        """

        with self._transaction():
            if not self._safety.enabled or self._safety.blocked:
                self._discard("disabled", diagnostic="disabled")
                return None
            snapshot = (
                self._session_snapshot()
            )

            outcome_snapshot = (
                self._get_outcome_snapshot(snapshot)
            )

            if snapshot is None:
                self._discard("session_ended", diagnostic="session_ended")
                self._baseline_snapshot = None
                return None

            if (
                self._baseline_snapshot
                is None
                or self._previous_state
                is None
                or self._previous_action
                is None
            ):

                return None

            if not self._eligible(snapshot, outcome_snapshot):
                return None

            current_state = (
                self.state_builder
                .build(
                    snapshot
                )
            )

            reward, _ = self._evaluate(
                snapshot, outcome_snapshot, current_state, terminal=True
            )
            if reward is None:
                self._discard(diagnostic="insufficient_evidence")
                return None

            self._baseline_snapshot = (
                snapshot
            )

            self._baseline_outcome_snapshot = (
                outcome_snapshot
            )

            self._previous_state = None
            self._previous_action = None

            self._last_reward = reward

            return reward

    def _run(self):

        while not self._stop_event.wait(
            self.worker_poll_seconds
        ):

            try:

                self.step()

            except Exception as error:

                with self._lock:

                    if not self._last_error:
                        self._last_error = f"{type(error).__name__}: {error}"

    def start(self):

        snapshot = (
            self._session_snapshot()
        )

        if snapshot is None:
            return False

        with self._lock:

            if self._running:
                return False

            self._baseline_snapshot = (
                snapshot
            )

            self._baseline_outcome_snapshot = (
                self._get_outcome_snapshot(snapshot)
            )

            self._previous_state = None
            self._previous_action = None

            self._last_adaptation_time = (
                self._clock()
            )

            self._last_reward = None
            self._last_error = None
            self._last_discard = None

            self._stop_event.clear()

            self._thread = (
                threading.Thread(
                    target=self._run,
                    daemon=True,
                    name=(
                        "ZeroUIAdaptiveRuntime"
                    ),
                )
            )

            self._running = True

            self._thread.start()

            return True

    def stop(self):

        with self._lock:

            if not self._running:
                return False

            thread = self._thread

            self._stop_event.set()

        if thread is not None and thread.ident is not None:
            thread.join(timeout=self.worker_poll_seconds + 1.0)
            if thread.is_alive():
                raise RuntimeError("No se confirmó el cierre adaptativo dentro del plazo.")

        try:

            self.finalize()

        except Exception as error:

            with self._lock:

                if not self._last_error:
                    self._last_error = f"{type(error).__name__}: {error}"

        mode = self.system_mode_manager
        with (mode.processing(finalizing=True) if mode else nullcontext()), self._lock:
            self._discard("stop", diagnostic="closing_cancellation")
            self._running = False
            self._thread = None

        return True

    def get_last_error(self):

        with self._lock:

            return self._last_error

    def get_last_reward(self):

        with self._lock:

            return self._last_reward
