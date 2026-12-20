from application.interaction.engine_resources import EngineResources, stop_interaction
import argparse
import math
from pathlib import Path

from application.profiles.execution_context import execution_context
from domain.models.individual_profile import Channel
from modules.adaptation.profile_learning import ProfileLearning

from application.interaction.voice_control_service import (
    VoiceControlService
)

from application.interaction.action_executor import (
    ActionExecutor
)

from application.interaction.dictation_service import (
    DictationService
)

from application.interaction.multimodal_coordinator import (
    MultimodalCoordinator
)

from application.interaction.multimodal_vision_service import (
    MultimodalVisionService
)

from application.interaction.zoom_service import (
    ZoomService
)

from infrastructure.windows.mouse_controller import (
    MouseController
)

from infrastructure.windows.keyboard_controller import (
    KeyboardController
)

from infrastructure.windows.text_input_controller import (
    TextInputController
)

from infrastructure.windows.magnification_controller import (
    MagnificationController
)

from infrastructure.windows.audio_feedback_service import (
    AudioFeedbackService
)

from infrastructure.event_bus.event_bus import (
    EventBus
)
from infrastructure.persistence.storage_paths import StoragePaths
from infrastructure.persistence.json_repository import StorageError
from application.profiles.profile_lifecycle import ProfileLifecycle

from modules.multimodal.fusion_engine import (
    FusionEngine
)

from modules.adaptation.session_manager import (
    SessionManager
)

from modules.adaptation.adaptive_parameters import (
    AdaptiveParametersManager
)

from modules.adaptation.adaptive_channel_weights import (
    AdaptiveChannelWeights
)

from modules.adaptation.adaptive_action_applier import (
    AdaptiveActionApplier
)

from modules.adaptation.adaptive_safety import automatic_review
from modules.adaptation.adaptive_runtime_controller import (
    AdaptiveRuntimeController
)

from modules.adaptation.q_learning_agent import (
    QLearningAgent
)

from modules.adaptation.q_learning_persistence import (
    QLearningPersistence
)

from modules.voice.voice_mode import (
    VoiceModeManager
)

from modules.voice.dictation_recognizer import (
    DictationRecognizer
)

from presentation.overlay.annotation_overlay import (
    AnnotationOverlay
)

from application.interaction.zoom_mode_manager import (
    ZoomModeManager
)
from application.interaction.system_mode_manager import (
    SystemModeManager,
)

from modules.adaptation.interaction_outcome_tracker import (
    InteractionOutcomeTracker
)

from application.facade import ZeroUIApplicationFacade
from presentation.api import create_app
from presentation.api.server import LocalApiServer
from presentation.overlay.command_help import get_command_catalog

def _valid_metric_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def format_metric_rate(numerator, denominator, rate=None):
    """Present a rate only when its real denominator is positive."""
    if not _valid_metric_number(denominator) or denominator <= 0:
        return "No evaluable"
    if _valid_metric_number(numerator) and numerator >= 0:
        value = numerator / denominator
    elif _valid_metric_number(rate) and rate >= 0:
        value = rate
    else:
        return "No evaluable"
    return f"{value * 100:.2f}%"


def _sum_metric_counts(*values):
    if all(_valid_metric_number(value) for value in values):
        return sum(values)
    return None


def print_outcome_summary(outcome_summary):
    action_attempts = outcome_summary.get("action_attempts")
    action_successes = outcome_summary.get("action_successes")
    drag_successes = outcome_summary.get("drag_successes")
    drag_failures = outcome_summary.get("drag_failures")
    drag_completed = _sum_metric_counts(drag_successes, drag_failures)
    cursor_samples = outcome_summary.get("cursor_samples")
    correction_events = outcome_summary.get("correction_events")

    print("")
    print("==============================")
    print("   RESULTADOS INTERACCION")
    print("==============================")

    print(
        "Acciones intentadas: "
        f"{action_attempts}"
    )

    print(
        "Acciones correctas: "
        f"{action_successes}"
    )

    print(
        "Acciones fallidas: "
        f"{outcome_summary.get('action_failures')}"
    )

    print(
        "Tasa exito acciones: "
        f"{format_metric_rate(action_successes, action_attempts, outcome_summary.get('action_success_rate'))}"
    )

    print(
        "Arrastres intentados: "
        f"{outcome_summary.get('drag_attempts')}"
    )

    print(
        "Arrastres correctos: "
        f"{drag_successes}"
    )

    print(
        "Arrastres fallidos: "
        f"{drag_failures}"
    )

    print(
        "Tasa exito arrastre: "
        f"{format_metric_rate(drag_successes, drag_completed, outcome_summary.get('drag_success_rate'))}"
    )

    print(
        "Muestras cursor: "
        f"{cursor_samples}"
    )

    print(
        "Correcciones detectadas: "
        f"{correction_events}"
    )

    print(
        "Tasa correcciones: "
        f"{format_metric_rate(correction_events, cursor_samples, outcome_summary.get('correction_rate'))}"
    )

    print("==============================")
    print("")


def print_session_summary(
    summary
):
    """
    Muestra un resumen final
    de una sesión de ZeroUI-AC.
    """

    if summary is None:
        return

    metrics = (
        summary.get(
            "metrics",
            {}
        )
    )

    fatigue = (
        summary.get(
            "fatigue",
            {}
        )
        or {}
    )

    source_counts = (
        metrics.get(
            "source_counts",
            {}
        )
    )

    duration = (
        metrics.get(
            "duration_seconds",
            0.0
        )
    )

    error_rate = format_metric_rate(
        metrics.get(
            "error_events"
        ),
        metrics.get(
            "total_events"
        ),
        metrics.get(
            "error_rate"
        ),
    )

    print("")
    print("==============================")
    print("       RESUMEN DE SESION")
    print("==============================")

    print(
        "Duracion: "
        f"{duration:.1f} segundos"
    )
    if "active_seconds" in metrics:
        print(f"Tiempo no suspendido: {metrics['active_seconds']:.1f} s · "
              f"Suspendido: {metrics['suspended_seconds']:.1f} s")
        if "idle_seconds" in metrics:
            print(f"Inactividad del segmento al cierre: {metrics['idle_seconds']:.1f} s")

    print(
        "Eventos: "
        f"{metrics.get('total_events', 0)}"
    )

    print(
        "Acciones: "
        f"{metrics.get('action_events', 0)}"
    )

    print(
        "Movimientos de cursor: "
        f"{metrics.get('cursor_events', 0)}"
    )

    print(
        "Errores: "
        f"{metrics.get('error_events', 0)}"
    )

    print(
        "Tasa de error: "
        f"{error_rate}"
    )

    print(
        "Cambios de canal: "
        f"{metrics.get('channel_switches', 0)}"
    )

    fatigue_score = (
        fatigue.get(
            "score"
        )
    )

    fatigue_level = (
        fatigue.get(
            "level",
            "unavailable"
        )
    )

    if fatigue_score is None:

        print(
            "Fatiga operativa: "
            "no disponible"
        )

    else:

        print(
            "Fatiga operativa: "
            f"{fatigue_level} "
            f"{'(índice parcial) ' if len(fatigue.get('components', {})) < 5 else ''}"
            f"({fatigue_score:.2f})"
        )

    print("")
    print("EVENTOS POR CANAL")

    print(
        "Voz: "
        f"{source_counts.get('voice', 0)}"
    )

    print(
        "Cabeza: "
        f"{source_counts.get('head', 0)}"
    )

    print(
        "Extremidad: "
        f"{source_counts.get('limb', 0)}"
    )

    print(
        "Gestos: "
        f"{source_counts.get('gesture', 0)}"
    )

    print(
        "Sistema: "
        f"{source_counts.get('system', 0)}"
    )

    print("==============================")
    print("")

def print_adaptation_summary(result):
    """Console observer; all values come from the completed runtime step."""
    def number(value, digits=2):
        return "no disponible" if value is None else f"{value:.{digits}f}"

    def rate(value, evaluable=None, digits=2):
        if evaluable is False or value is None:
            return "No evaluable"
        return f"{value:.{digits}f}"

    def action_label(value):
        if value is None:
            return "ninguna"
        return getattr(value, "name", str(value))

    def transition(before, after, attribute):
        return (
            f"{number(getattr(before, attribute, None))} -> "
            f"{number(getattr(after, attribute, None))}"
        )

    state_labels = (
        "Error voz", "Actividad", "Cambios de canal",
        "Canal dominante", "Etapa sesión",
    )
    is_no_change = action_label(result.action) == "NO_CHANGE"
    evaluation_status = getattr(result, "evaluation_status", "not_evaluated")
    evaluation_labels = {
        "confirmed": "confirmada",
        "discarded": "descartada",
        "rollback": "revertida",
        "rejected": "rechazada",
        "not_evaluated": "sin evaluación",
    }
    evaluated_action = getattr(result, "evaluated_action", None)
    if evaluated_action is not None:
        evaluated_text = (
            f"{action_label(evaluated_action)} "
            f"({evaluation_labels.get(evaluation_status, evaluation_status)})"
        )
    elif evaluation_status != "not_evaluated":
        evaluated_text = evaluation_labels.get(evaluation_status, evaluation_status)
    else:
        evaluated_text = "ninguna"
    if result.reward is None:
        if evaluation_status in ("discarded", "rollback", "rejected"):
            reward = (
                f"no disponible (transición evaluada "
                f"{evaluation_labels.get(evaluation_status, evaluation_status)})"
            )
        elif is_no_change:
            reward = "pendiente de confirmar (transición NO_CHANGE recién propuesta)"
        else:
            reward = "pendiente de confirmar (acción recién propuesta)"
    else:
        reward = f"{number(result.reward, 3)} (transición evaluada confirmada"
        if evaluated_action is not None:
            reward += f": {action_label(evaluated_action)}"
        reward += ")"
    if result.changed:
        provisional_text = "aplicado"
    elif is_no_change:
        provisional_text = "no aplicado (NO_CHANGE)"
    else:
        provisional_text = "no aplicado"
    lines = ["", "[ADAPTACIÓN]", f"state_key: {result.state_key}", "Estado:"]
    lines.extend(
        f"  {label}: {value}"
        for label, value in zip(state_labels, result.state_key)
    )
    lines.extend([
        f"Transición evaluada: {evaluated_text}",
        f"Acción propuesta: {action_label(result.action)}",
        f"Cambio provisional: {provisional_text}",
    ])
    if getattr(result, "last_discarded_action", None) is not None or getattr(
            result, "last_discard_status", None) is not None:
        restored = ("confirmada" if getattr(result, "last_restored", None)
                    else "no confirmada")
        lines.append(
            f"Último descarte: {action_label(getattr(result, 'last_discarded_action', None))} "
            f"(estado: {getattr(result, 'last_discard_status', None) or 'desconocido'}; "
            f"diagnóstico: {getattr(result, 'last_discard_diagnostic', None) or 'no disponible'}; "
            f"restauración: {restored})"
        )
    lines.extend([
        "Resultados ventana:",
        f"  Fallos acciones: {rate(result.action_failure_rate, result.action_failure_evaluable)}",
        f"  Fallos arrastre: {rate(result.drag_failure_rate, result.drag_failure_evaluable)}",
        f"  Correcciones cursor: {rate(result.correction_rate, result.correction_evaluable)}",
        f"  Fatiga: {number(result.fatigue_score)}",
        "Q-learning:",
        f"  Recompensa: {reward}",
        f"  Acción elegida: {action_label(result.action)}",
        f"  Cambio aplicado: {'Sí' if result.changed else 'No'}",
        "Parámetros:",
    ])
    for label, attribute in (
        ("Cabeza", "head_sensitivity_factor"),
        ("Extremidad", "limb_sensitivity_factor"),
    ):
        lines.append(
            f"  {label}: "
            + transition(result.parameters_before, result.parameters_after, attribute)
        )
    lines.append("Pesos:")
    for label, attribute in (
        ("Voz", "voice"), ("Cabeza", "head"),
        ("Extremidad", "limb"), ("Gestos", "gesture"),
    ):
        lines.append(
            f"  {label}: "
            + transition(result.weights_before, result.weights_after, attribute)
        )
    lines.append(f"Epsilon: {number(result.epsilon, 4)}")
    # One print reduces interleaving with other console producers.
    print("\n".join(lines))


from presentation.native_privacy import authorize


def build_local_api(
    *,
    system_mode_manager,
    session_manager,
    adaptive_parameters_manager,
    adaptive_channel_weights,
    q_learning_agent,
    voice_mode_manager,
    zoom_mode_manager,
    commands_presenter,
    adaptive_runtime,
    control=None,
    context=None,
    consent=None,
):
    """Compose the API facade from the exact instances used by the motor."""
    facade = ZeroUIApplicationFacade(
        system_mode_manager=system_mode_manager,
        session_manager=session_manager,
        adaptive_parameters_manager=adaptive_parameters_manager,
        adaptive_channel_weights=adaptive_channel_weights,
        q_learning_agent=q_learning_agent,
        voice_mode_manager=voice_mode_manager,
        zoom_mode_manager=zoom_mode_manager,
        commands_presenter=commands_presenter,
        command_catalog_provider=get_command_catalog,
        adaptive_runtime=adaptive_runtime,
    )
    if context is not None:
        return facade, create_app(facade, control=control, context=context, consent=consent)
    return facade, create_app(facade, control=control) if control else create_app(facade)


def warn_api_unavailable():
    print("ADVERTENCIA: API local no disponible.")


EXIT_Q = "q"
EXIT_WITHDRAW = "withdraw"
EXIT_INTERRUPT = "interrupt"
EXIT_PERSISTENCE = "persistence"
EXIT_RELEASE_UNKNOWN = "release_unknown"
EXIT_ERROR = "error"
EXIT_BLOCKED = "blocked"
EXIT_UNKNOWN = "unknown"


class EngineExit(int):
    """Exit status with the explicit cause of the engine termination."""

    def __new__(cls, status, reason):
        result = super().__new__(cls, status)
        result.status = int(status)
        result.reason = reason
        return result

    @property
    def return_to_menu(self):
        return self.status == 0 and self.reason == EXIT_Q


def main(*, unassigned=False):
    paths = StoragePaths()
    if paths.legacy_state_requires_import(Path(__file__).resolve().parent):
        print("Hay calibración o aprendizaje sin importar. Ejecute primero la migración JSON.")
        return EngineExit(1, EXIT_BLOCKED)
    lifecycle = ProfileLifecycle(paths.root)
    try:
        with lifecycle.exclusive_context(), lifecycle.motor() as mark_safety:
            tracker = InteractionOutcomeTracker()
            with execution_context(paths, lifecycle, unassigned, tracker) as context:
                return _run_engine(mark_safety, context, paths, tracker)
    except (StorageError, RuntimeError) as error:
        print(f"Inicio bloqueado ({type(error).__name__}). Revise la selección, los datos y la liberación pendiente. --unassigned solo permite el modo histórico explícito.")
        return EngineExit(1, EXIT_BLOCKED)


def _run_engine(mark_safety, context, paths, tracker):
    visual = bool(context.channels & {Channel.HEAD, Channel.LIMB})
    with authorize(context, visual) as consent:
        if not all(consent.allowed(d) for d in consent.required):
            print("Inicio cancelado por falta de consentimiento.")
            return EngineExit(1, EXIT_BLOCKED)
        status = _run_authorized(mark_safety, context, paths, tracker, consent)
    # X can withdraw consent while authorize waits for the panel owner to exit.
    if status.return_to_menu and consent.withdrawn.is_set():
        status = EngineExit(0, EXIT_WITHDRAW)
    if status == 0:
        print("ZeroUI-AC finalizado.")
    return status


STARTUP_BANNER = (
    "",
    "==============================",
    "          ZeroUI-AC",
    "==============================",
    "",
)


def print_startup_banner():
    print("\n".join(STARTUP_BANNER))


def _run_authorized(mark_safety, context, paths, interaction_outcome_tracker, consent):
    print_startup_banner()

    calibration_service = context.calibration
    profile = (
        calibration_service
        .get_profile()
    )

    # ---------------------------------
    # Sprint 4 - Adaptación
    # ---------------------------------

    adaptive_parameters_manager = (
        AdaptiveParametersManager()
    )

    adaptive_channel_weights = (
        AdaptiveChannelWeights()
    )

    adaptive_action_applier = (
        AdaptiveActionApplier(
            parameters_manager=(
                adaptive_parameters_manager
            ),
            channel_weights=(
                adaptive_channel_weights
            )
        )
    )

    q_learning_agent = (
        QLearningAgent(
            learning_rate=0.20,
            discount_factor=0.90,
            epsilon=0.10,
            epsilon_min=0.02,
            epsilon_decay=0.995
        )
    )

    personal = context.profile_id is not None
    print("Modo de ejecución:", context.mode)
    q_learning_persistence = (
        ProfileLearning(paths, context.profile_id, adaptive_parameters_manager, adaptive_channel_weights)
        if personal else QLearningPersistence(storage_root=paths.root)
    )

    try:

        learning_loaded = (
            q_learning_persistence
            .load(
                q_learning_agent
            )
        )

        if learning_loaded:

            print(
                "Aprendizaje Q-learning "
                "recuperado."
            )

        else:

            print(
                "No existe aprendizaje "
                "Q-learning previo."
            )

    except ValueError as error:
        if personal:
            raise StorageError(f"No se pudo iniciar el aprendizaje individual: {type(error).__name__}") from error
        print(
            "ADVERTENCIA Q-LEARNING: "
            f"{type(error).__name__}"
        )

    resources = EngineResources()
    resources.consent = consent
    consent.resources = resources
    mark_safety(release_pending=True)
    status = 0
    reason = EXIT_UNKNOWN
    try:
        _interact(resources, context, interaction_outcome_tracker, profile, calibration_service,
                  adaptive_parameters_manager, adaptive_channel_weights, adaptive_action_applier,
                  q_learning_agent, q_learning_persistence if personal else None)
        if resources.started and consent.withdrawn.is_set():
            reason = EXIT_WITHDRAW
        elif resources.started and getattr(resources.vision, "exit_requested", False):
            reason = EXIT_Q
    except KeyboardInterrupt:
        print("Interrupción solicitada por el usuario.")
        reason = EXIT_INTERRUPT
        if not resources.started:
            status = 1
    except Exception as error:
        print(f"Error de ejecución: {type(error).__name__}")
        reason = EXIT_PERSISTENCE if isinstance(error, StorageError) else EXIT_ERROR
        status = 3 if isinstance(error, StorageError) else 1
    finally:
        consent.boundary.close()
        try:
            resources.close()
        finally:
            consent.control.revoke(close=True)

    if resources.voice is not None and resources.voice.worker_error is not None:
        error = resources.voice.worker_error
        print(f"Error del trabajador de voz: {type(error).__name__}")
        status = max(status, 1)
        reason = EXIT_ERROR
    if resources.runtime is not None:
        error = resources.runtime.get_last_error()
        if error:
            print(f"Evaluación adaptativa incompleta: {type(error).__name__}")
            status = max(status, 2)
            reason = EXIT_ERROR

    if not resources.errors:
        try:
            mark_safety(release_pending=False)
        except StorageError as error:
            print(f"No se pudo confirmar el cierre en disco: {type(error).__name__}")
            status = 4
            reason = EXIT_RELEASE_UNKNOWN
    else:
        print("Liberación sin confirmar. Se conserva el marcador preventivo.")
        status = 4
        reason = EXIT_RELEASE_UNKNOWN

    if resources.started:
        persistence_status = _persist(
            resources.sessions, interaction_outcome_tracker, adaptive_parameters_manager,
            adaptive_channel_weights, q_learning_agent, q_learning_persistence, resources.runtime,
        )
        if persistence_status:
            status = max(status, persistence_status)
            if reason != EXIT_RELEASE_UNKNOWN:
                reason = EXIT_PERSISTENCE

    if status != 0 and reason in (EXIT_Q, EXIT_WITHDRAW):
        reason = EXIT_ERROR
    return EngineExit(status, reason)


def _interact(resources, context, interaction_outcome_tracker, profile, calibration_service,
              adaptive_parameters_manager, adaptive_channel_weights, adaptive_action_applier,
              q_learning_agent, checkpoint):
    mouse_controller = resources.mouse = (
        MouseController()
    )

    magnification_controller = resources.magnifier = (
        MagnificationController()
    )

    magnification_controller.start()
    zoom_service = resources.zoom = (
        ZoomService(
            magnification_controller=(
                magnification_controller
            ),
            mouse_controller=(
                mouse_controller
            )
        )
    )

    keyboard_controller = (
        KeyboardController()
    )

    action_executor = (
        ActionExecutor(
            mouse_controller,
            keyboard_controller
        )
    )

    session_manager = SessionManager(
        persistence=context.sessions, outcome_tracker=interaction_outcome_tracker, channels=context.channels,
    )
    def mode_changed(paused):
        resources.consent.suspended = paused
        session_manager.observe_mode(paused)

    def release_inputs():
        try:
            mouse_controller.stop_drag()
        finally:
            keyboard_controller.release_owned()

    def inputs_pending():
        return (getattr(mouse_controller, "release_pending", False) is True
                or keyboard_controller.release_pending is True)

    mouse_controller.permitted = keyboard_controller.permitted = resources.consent.boundary.permits
    system_mode_manager = resources.mode = SystemModeManager(
        boundary=resources.consent.boundary,
        on_transition=mode_changed,
        release_held_actions=release_inputs,
        inputs_pending=inputs_pending,
    )

    overlay_service = resources.overlay = (
        AnnotationOverlay(system_mode_manager=system_mode_manager)
    )

    overlay_service.start()

    audio_feedback_service = (
        AudioFeedbackService(
            enabled=True
        )
    )

    event_bus = (
        EventBus()
    )


    fusion_engine = (
        FusionEngine(
            channel_weights=(
                adaptive_channel_weights
            )
        )
    )

    adaptive_runtime = (
        AdaptiveRuntimeController(
            system_mode_manager=system_mode_manager,
            session_manager=(
                session_manager
            ),
            action_applier=(
                adaptive_action_applier
            ),
            q_agent=(
                q_learning_agent
            ),
            interaction_outcome_tracker=(
                interaction_outcome_tracker
            ),

            # Nunca se adapta por frame.
            adaptation_interval_seconds=30.0,

            # El hilo solo consulta una vez
            # por segundo si corresponde.
            worker_poll_seconds=1.0,

            min_user_events=5,
            on_adaptation=print_adaptation_summary,
            checkpoint=checkpoint,
            review=automatic_review,
        )
    )

    multimodal_coordinator = resources.coordinator = (
        MultimodalCoordinator(
            channels=context.channels,
            system_mode_manager=system_mode_manager,
            event_bus=event_bus,
            fusion_engine=(
                fusion_engine
            ),
            action_executor=(
                action_executor
            ),
            mouse_controller=(
                mouse_controller
            ),
            overlay_service=(
                overlay_service
            ),
            zoom_service=(
                zoom_service
            ),
            audio_feedback_service=(
                audio_feedback_service
            ),
            session_manager=(
                session_manager
            ),

            interaction_outcome_tracker=(
                interaction_outcome_tracker
            )
        )
    )

    voice_mode_manager = (
        VoiceModeManager()
    )

    zoom_mode_manager = (
        ZoomModeManager()
    )

    dictation_recognizer = DictationRecognizer(sample_rate=profile.microphone_sample_rate)

    text_input_controller = (
        TextInputController(keyboard=keyboard_controller)
    )

    text_input_controller.permitted = lambda: (
        resources.consent.allowed("microphone") and system_mode_manager.is_active()
    )
    dictation_service = (
        DictationService(
            recognizer=(
                dictation_recognizer
            ),
            text_input_controller=(
                text_input_controller
            ),
            voice_mode_manager=(
                voice_mode_manager
            )
        )
    )

    voice_service = (
        VoiceControlService(
            observe=session_manager.observe,
            system_mode_manager=system_mode_manager,
            event_bus=event_bus,
            calibration_profile=profile,
            dictation_service=(
                dictation_service
            ),
            voice_mode_manager=(
                voice_mode_manager
            ),
            zoom_mode_manager=(
                zoom_mode_manager
            )
        )
    )

    vision_service = None
    if context.channels & {Channel.HEAD, Channel.LIMB}:
        vision_service = resources.vision = MultimodalVisionService(
            channels=context.channels,
            system_mode_manager=system_mode_manager,
            event_bus=event_bus,

            mouse_controller=(
                mouse_controller
            ),

            calibration_service=(
                calibration_service
            ),

            zoom_mode_manager=(
                zoom_mode_manager
            ),

            adaptive_parameters_manager=(
                adaptive_parameters_manager
            )
        )

        vision_service.consent = resources.consent
        resources.consent.check("camera")
        vision_service.open_trackers()

    api_server = None
    try:
        api_facade, api_app = build_local_api(
            control=resources.consent.control, context=context, consent=resources.consent,
            system_mode_manager=system_mode_manager,
            session_manager=session_manager,
            adaptive_parameters_manager=adaptive_parameters_manager,
            adaptive_channel_weights=adaptive_channel_weights,
            q_learning_agent=q_learning_agent,
            voice_mode_manager=voice_mode_manager,
            zoom_mode_manager=zoom_mode_manager,
            commands_presenter=overlay_service,
            adaptive_runtime=adaptive_runtime,
        )
        api_server = LocalApiServer(
            api_app,
            on_error=warn_api_unavailable,
        )
    except Exception:
        warn_api_unavailable()

    resources.sessions = session_manager
    session_id = (
        session_manager
        .start_session(context.session_id)
    )

    print("")
    print(
        "Sesion iniciada: "
        "local"
    )
    print("")

    resources.runtime = adaptive_runtime
    resources.consent.check("microphone")
    adaptive_started = (
        adaptive_runtime.start()
    )

    if adaptive_started and not adaptive_runtime.safety_status()["policy_configured"]:
        print("Adaptación en espera de política de seguridad. Interacción ordinaria disponible.")
    elif adaptive_started:

        print(
            "Adaptacion inteligente: "
            "ACTIVA"
        )

        print(
            "Intervalo adaptativo: "
            "30 segundos"
        )

    else:

        print(
            "ADVERTENCIA: "
            "no se pudo iniciar "
            "la adaptacion."
        )

    print("")

    if api_server is not None:
        try:
            resources.api = api_server
            api_server.start()
        except Exception:
            warn_api_unavailable()

    resources.voice = voice_service
    voice_service.consent = resources.consent
    resources.consent.check("microphone")
    voice_service.start()
    resources.started = True
    if vision_service is None:
        print("Solo voz. Pulse Ctrl+C para salir.")
        while voice_service.thread.is_alive():
            voice_service.stop_event.wait(0.25)
        if resources.consent.withdrawn.is_set():
            return
        raise RuntimeError("El servicio de voz se detuvo inesperadamente.")
    vision_service.run(check_voice=voice_service.require_running)


def print_final_decisions(safety):
    """Only project aggregate counts and a known action, never journal payloads."""
    from modules.adaptation.adaptive_actions import AdaptiveAction

    entries = [item for item in safety["history"] if "restored" in item]
    if not entries:
        return
    restored = sum(item["restored"] is True for item in entries)
    failures = sum(item["restored"] is False for item in entries)
    last = entries[-1]
    action = next((a.name for a in AdaptiveAction if a.value == last.get("action")),
                  "acción no disponible")
    outcome = "restauración confirmada" if last["restored"] else "fallo de restauración"
    print(f"Decisiones recientes (máximo 64 entradas del diario) · "
          f"Descartes restaurados: {restored} · Fallos de restauración: {failures} · "
          f"Último intento: {action}, {outcome}")


def _persist(session_manager, interaction_outcome_tracker, adaptive_parameters_manager,
             adaptive_channel_weights, q_learning_agent, q_learning_persistence, adaptive_runtime):
    status = 0
    safety = None
    try:

        safety = adaptive_runtime.safety_status()
        if safety["blocked"] or safety["provisional"] is not None:
            raise RuntimeError("Guardado omitido por restauración adaptativa pendiente")
        q_learning_persistence.save(
            q_learning_agent
        )

        print(
            "Aprendizaje Q-learning "
            "guardado."
        )

    except Exception as error:
        status = 3
        print(
            "ADVERTENCIA AL GUARDAR "
            "Q-LEARNING: "
            f"{type(error).__name__}"
        )

    try:
        session_summary = session_manager.end_session()
    except Exception as error:
        print(f"Error al finalizar la sesión: {type(error).__name__}")
        return 3

    if safety is not None:
        try:
            print_final_decisions(safety)
        except Exception:
            # Optional console output must never change persistence or exit status.
            pass

    q_table_snapshot = (
        q_learning_agent
        .get_q_table_snapshot()
    )

    print(
        "Estados Q aprendidos: "
        f"{len(q_table_snapshot)}"
    )

    print(
        "Epsilon actual: "
        f"{q_learning_agent.epsilon:.4f}"
    )

    print_session_summary(
        session_summary
    )

    outcome_summary = (
        interaction_outcome_tracker
        .snapshot()
    )

    print_outcome_summary(outcome_summary)

    adaptive_parameters = (
        adaptive_parameters_manager
        .snapshot()
    )

    adaptive_weights = (
        adaptive_channel_weights
        .snapshot()
    )

    print("")
    print("==============================")
    print("      ESTADO ADAPTATIVO")
    print("==============================")

    print(
        "Sensibilidad cabeza: "
        f"{adaptive_parameters.head_sensitivity_factor:.2f}"
    )

    print(
        "Sensibilidad extremidad: "
        f"{adaptive_parameters.limb_sensitivity_factor:.2f}"
    )

    print(
        "Peso voz: "
        f"{adaptive_weights.voice:.2f}"
    )

    print(
        "Peso cabeza: "
        f"{adaptive_weights.head:.2f}"
    )

    print(
        "Peso extremidad: "
        f"{adaptive_weights.limb:.2f}"
    )

    print(
        "Peso gestos: "
        f"{adaptive_weights.gesture:.2f}"
    )

    last_reward = (
        adaptive_runtime
        .get_last_reward()
    )

    if last_reward is not None:

        print(
            "Ultima recompensa RL: "
            f"{last_reward:.3f}"
        )

    persistence_error = (
        session_manager
        .get_last_persistence_error()
    )

    if persistence_error:
        status = 3

        print(
            "Advertencia persistencia: "
            "SESSION_WRITE"
        )

    print("==============================")
    print("")

    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--unassigned", action="store_true", help="Run in the historical unassigned mode.")
    raise SystemExit(main(unassigned=parser.parse_args().unassigned))
