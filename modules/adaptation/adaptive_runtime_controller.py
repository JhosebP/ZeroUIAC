import math
from contextlib import contextmanager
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
    ):
        self.checkpoint = checkpoint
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

        self._last_reward = None
        self._last_error = None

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

    def _before_activation(self):
        with self._lock:
            self._discard()

    def _eligible(self, snapshot, outcomes):
        baseline = self._baseline_snapshot
        evidence = snapshot.get("evidence")
        enough = self._user_event_delta(baseline, snapshot) >= self.min_user_events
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
            self._discard()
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
        self._pending_id = None
        self._previous_state = self._previous_action = self._origin = None

    def _discard(self):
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
            self._consume()

    @contextmanager
    def _transaction(self):
        with self._lock:
            try:
                yield
            except BaseException as error:
                self._last_error = f"{type(error).__name__}: {error}"
                self._discard()
                self._baseline_snapshot = None
                raise

    def _evaluate(self, snapshot, outcomes, current_state, *, terminal):
        # Both paths own the same lock. Consume before any subsequent choice.
        if self._pending_id is None:
            return None, None
        context = self._build_reward_context(
            self._baseline_snapshot, snapshot, self._baseline_outcome_snapshot, outcomes
        )
        if context.fatigue_level is None:
            return None, context
        reward = self.reward_calculator.calculate(context)
        self.q_agent.update(
            state=self._previous_state, action=self._previous_action,
            reward=reward, next_state=current_state, terminal=terminal,
        )
        self.q_agent.decay_exploration()
        if self.checkpoint is not None:
            self.checkpoint.confirm(self.q_agent)
        self._consume()
        self._last_reward = reward
        return reward, context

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
            self._discard()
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
            if self._stop_event.is_set():
                return None
            snapshot = (
                self._session_snapshot()
            )

            outcome_snapshot = (
                self._get_outcome_snapshot(snapshot)
            )

            if snapshot is None:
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
                self._discard()
                return None
            reward, context = self._evaluate(
                snapshot, outcome_snapshot, current_state, terminal=False
            )
            self._begin_action()
            action = (
                self.q_agent
                .choose_action(
                    current_state
                )
            )

            parameters_before = self._observation_snapshot("parameters_manager")
            weights_before = self._observation_snapshot("channel_weights")
            changed = (
                self.action_applier
                .apply(
                    action
                )
            )
            if "evidence" in snapshot:
                boundary = self.session_manager.begin_reward_period(self._pending_id, snapshot)
                if boundary is None:
                    self._discard()
                    self._baseline_snapshot = None
                    return None
                snapshot["applied_at"], snapshot["active_seconds"] = boundary
                now = self._clock()
            parameters_after = self._observation_snapshot("parameters_manager")
            weights_after = self._observation_snapshot("channel_weights")

            # Reuse the reward context; the first step has no reward yet.
            try:
                rates = (
                    {
                        "action_failure_rate": context.action_failure_rate,
                        "drag_failure_rate": context.drag_failure_rate,
                        "correction_rate": context.correction_rate,
                    }
                    if context is not None
                    else self._window_outcome_rates(
                        self._baseline_outcome_snapshot or {},
                        outcome_snapshot,
                    )
                )
            except Exception:
                rates = {}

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
                    self._discard()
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
            snapshot = (
                self._session_snapshot()
            )

            outcome_snapshot = (
                self._get_outcome_snapshot(snapshot)
            )

            if snapshot is None:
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
                self._discard()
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

                    self._last_error = (
                        f"{type(error).__name__}: "
                        f"{error}"
                    )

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

                self._last_error = (
                    f"{type(error).__name__}: "
                    f"{error}"
                )

        with self._lock:
            if self.checkpoint is not None:
                self._discard()
            self._running = False
            self._thread = None

        return True

    def get_last_error(self):

        with self._lock:

            return self._last_error

    def get_last_reward(self):

        with self._lock:

            return self._last_reward
