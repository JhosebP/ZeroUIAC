import threading

from domain.commands.system_actions import (
    SystemAction
)

from domain.events.event_types import (
    EventType,
    EventSource,
)
from application.interaction.system_mode_manager import SystemModeManager
from modules.voice.voice_commands import SYSTEM_CONTROL_COMMANDS

#3ra capa de abstracción para los eventos de interacción del usuario.
#Agrupa y coordina eventos multimodales para su ejecución.

class MultimodalCoordinator:
    """
    Coordina la salida del motor multimodal.

    Recibe eventos desde EventBus,
    los procesa mediante FusionEngine
    y ejecuta solamente los eventos
    seleccionados.

    También genera retroalimentación
    visual y auditiva después de
    ejecutar acciones.
    """

    ACTION_LABELS = {
        SystemAction.LEFT_CLICK:
            "Clic",

        SystemAction.RIGHT_CLICK:
            "Clic derecho",

        SystemAction.DOUBLE_CLICK:
            "Doble clic",

        SystemAction.START_DRAG:
            "Arrastrar",

        SystemAction.STOP_DRAG:
            "Soltar",

        SystemAction.COPY:
            "Copiar",

        SystemAction.PASTE:
            "Pegar",

        SystemAction.CUT:
            "Cortar",

        SystemAction.UNDO:
            "Deshacer",

        SystemAction.SAVE:
            "Guardar",

        SystemAction.SELECT_ALL:
            "Seleccionar todo",

        SystemAction.DELETE:
            "Eliminar",

        SystemAction.ENTER:
            "Enter ejecutado",

        SystemAction.SWITCH_APP:
            "Cambiar aplicación",

        SystemAction.NAV_UP:
            "Arriba",

        SystemAction.NAV_DOWN:
            "Abajo",

        SystemAction.NAV_LEFT:
            "Izquierda",

        SystemAction.NAV_RIGHT:
            "Derecha",
    }

    def __init__(
        self,
        event_bus,
        fusion_engine,
        action_executor,
        mouse_controller,
        overlay_service=None,
        zoom_service=None,
        audio_feedback_service=None,
        session_manager=None,
        interaction_outcome_tracker=None,
        fusion_window=0.08,
        system_mode_manager=None,
        channels=None,
    ):
        self.channels = channels

        self.event_bus = (
            event_bus
        )
        self.system_mode_manager = system_mode_manager or SystemModeManager()

        self.fusion_engine = (
            fusion_engine
        )

        self.action_executor = (
            action_executor
        )

        self.mouse = (
            mouse_controller
        )

        self.overlay_service = (
            overlay_service
        )

        self.zoom_service = (
            zoom_service
        )

        self.audio_feedback_service = (
            audio_feedback_service
        )

        self.session_manager = (
            session_manager
        )

        self.interaction_outcome_tracker = (
            interaction_outcome_tracker
        )

        self.fusion_window = (
            fusion_window
        )

        self._pending_events = []
        self._pending_generations = {}
        self._tickets = []

        self._lock = (
            threading.RLock()
        )

        self._timer = None
        self._stopped = False
        self._stop_complete = False
        self._stop_thread = None
        self._active_flush_threads = []
        self._condition = threading.Condition(self._lock)

        # Publish only after all synchronization state is initialized.
        self.event_bus.subscribe_all(
            self._receive_event
        )

    def _enabled(self, event):
        if self.channels is None or event.source == EventSource.SYSTEM:
            return True
        key = "limb" if event.source == EventSource.GESTURE else event.source.value
        return key in self.channels

    def _observe(self, stage, event=None):
        if self.session_manager is not None:
            try:
                self.session_manager.observe(stage, event.source.value if event else None)
            except Exception:
                pass  # Observation cannot block the command path.

    def _finish_tickets(self, tickets):
        for ticket in tickets:
            self.session_manager.finish_batch_event(ticket)

    def _receive_event(
        self,
        event
    ):
        """
        Recibe eventos procedentes
        de cualquier canal.
        """

        # Do not wait for the admission barrier after shutdown has begun.
        with self._lock:
            if self._stopped:
                return

        ticket = None
        generation = self.system_mode_manager.generation
        if not self._is_system_control(event):
            with self.system_mode_manager.processing(event.timestamp) as active:
                if not active:
                    return
                generation = self.system_mode_manager.generation
                if self._enabled(event) and hasattr(type(self.session_manager), "begin_batch_event"):
                    ticket = self.session_manager.begin_batch_event()

        with self._lock:

            if self._stopped:
                if ticket is not None:
                    self._finish_tickets([ticket])
                return

            if self._is_system_control(event) and event.payload['command'] == 'zero ui suspender':
                self._pending_events.clear()
                self._pending_generations.clear()
                self._finish_tickets(self._tickets)
                self._tickets.clear()
            if ticket is not None:
                self._tickets.append(ticket)

            self._pending_events.append(
                event
            )
            self._pending_generations[id(event)] = generation

            if self._timer is None:

                self._timer = (
                    threading.Timer(
                        self.fusion_window,
                        self._flush
                    )
                )

                self._timer.daemon = True

                self._timer.start()

    def _record_session_event(
        self,
        event
    ):
        """
        Registra únicamente eventos que
        ya fueron aceptados por FusionEngine.

        Un fallo en las métricas nunca debe
        interrumpir la interacción principal.
        """

        if self.session_manager is None:
            return

        try:

            self.session_manager.record_event(
                event
            )

        except Exception as error:
            self._observe("measurement_failed", event)

            print(
                "ERROR METRICAS DE SESION: "
                f"{type(error).__name__}: "
                f"{error}"
            )

    def _result(self, event, success):
        self._observe("action_ok" if success else "action_failed", event)
        self._record_action_outcome(event.action, success)
        self._record_session_event(event)

    def _record_action_outcome(
        self,
        action,
        success
    ):
        """
        Registra el resultado técnico
        de una acción.
    
        Un fallo del tracker nunca debe
        detener la interacción principal.
        """
    
        if (
            self.interaction_outcome_tracker
            is None
        ):
            return
    
        try:
        
            self.interaction_outcome_tracker \
                .record_action_result(
                    action,
                    success
                )
    
        except Exception as error:
            self._observe("measurement_failed")
        
            print(
                "ERROR RESULTADO INTERACCION: "
                f"{type(error).__name__}: "
                f"{error}"
            )
    
    
    def _record_cursor_outcome(
        self,
        event
    ):
        """
        Registra el patrón de movimiento
        ejecutado por el cursor.
        """
    
        if (
            self.interaction_outcome_tracker
            is None
        ):
            return
    
        try:
        
            self.interaction_outcome_tracker \
                .record_cursor_event(
                    event
                )
    
        except Exception as error:
            self._observe("measurement_failed", event)
        
            print(
                "ERROR RESULTADO CURSOR: "
                f"{type(error).__name__}: "
                f"{error}"
            )

    def _flush(self):
        """
        Procesa conjuntamente los eventos
        recibidos dentro de una pequeña
        ventana temporal.
        """

        with self._lock:
            if self._stopped:
                return
        batch_generation = self.system_mode_manager.generation
        thread_id = threading.get_ident()
        with self._condition:
            if self._stopped:
                return

            events = list(self._pending_events)
            generations = self._pending_generations.copy()
            tickets, self._tickets = self._tickets, []
            self._pending_events.clear()
            self._pending_generations.clear()
            self._timer = None
            if not events:
                return

            self._active_flush_threads.append(thread_id)

        try:
            controls = [event for event in events if self._is_system_control(event)]
            for event in controls:
                with self._lock:
                    if self._stopped:
                        return
                self._execute_system_control(
                    event, generations.get(id(event), batch_generation),
                )

            admitted = []
            for event in events:
                if self._is_system_control(event):
                    continue
                with self.system_mode_manager.processing(
                    event.timestamp, generations.get(id(event), batch_generation),
                ) as active:
                    if active and self._enabled(event):
                        self._observe("detected_" + event.source.value, event)
                        admitted.append(event)
            resolved_events = self.fusion_engine.process_events(admitted) if admitted else []

            selected_ids = {id(event) for event in resolved_events}
            for event in admitted:
                if id(event) not in selected_ids:
                    with self.system_mode_manager.processing(
                        event.timestamp, generations.get(id(event), batch_generation),
                    ) as active:
                        if active:
                            self._observe("discarded", event)
            for event in resolved_events:
                with self._lock:
                    if self._stopped:
                        break

                with self.system_mode_manager.processing(
                    event.timestamp, generations.get(id(event), batch_generation),
                ) as active:
                    if not active or not self._enabled(event):
                        continue
                    if event.event_type == EventType.ACTION:
                        self._observe("requested_action", event)
                    elif event.event_type == EventType.CURSOR_MOVE:
                        self._observe("requested_cursor", event)
                    try:
                        self._execute_event(event)
                    except Exception as error:
                        if event.action in (SystemAction.DRAW, SystemAction.ERASE,
                                            SystemAction.ERASER_ON, SystemAction.ERASER_OFF):
                            self._observe("overlay_failed", event)
                        print(
                            "ERROR MULTIMODAL: "
                            f"{type(error).__name__}: {error}"
                        )
                        self._show_error_feedback("No se pudo ejecutar la acción")
        finally:
            self._finish_tickets(tickets)
            # Includes fusion, execution, outcomes and feedback failures.
            with self._condition:
                self._active_flush_threads.remove(thread_id)
                self._condition.notify_all()

    @staticmethod
    def _is_system_control(event):
        return (
            event.source == EventSource.SYSTEM
            and event.event_type == EventType.STATUS
            and event.payload.get('level') == 'system_control'
            and event.payload.get('command') in SYSTEM_CONTROL_COMMANDS
        )

    def _execute_system_control(self, event, generation=None):
        command = event.payload['command']
        with self.system_mode_manager.processing(event.timestamp, generation) as active:
            if generation is not None and generation != self.system_mode_manager.generation:
                return
            if not active and command not in ('zero ui activar', 'zero ui suspender'):
                return
            try:
                if error := event.payload.get('transition_error'):
                    self._show_error_feedback(error)
                    return
                if self.overlay_service is not None:
                    if command == 'zero ui mostrar comandos':
                        self.overlay_service.show_commands()
                    elif command == 'zero ui ocultar comandos':
                        self.overlay_service.hide_commands()
                self._show_feedback(SYSTEM_CONTROL_COMMANDS[command], 'system_control')
            except Exception:
                pass

    def _show_feedback(
        self,
        text,
        feedback_type="success"
    ):
        """
        Solicita mostrar una confirmación
        visual mediante el overlay.
        """

        if (
            self.overlay_service
            is None
        ):

            return

        try:
            self.overlay_service.show_feedback(text, feedback_type=feedback_type)
        except Exception:
            self._observe("feedback_failed")

    def _show_error_feedback(
        self,
        text
    ):
        """
        Muestra un mensaje de error
        diferenciado en el overlay.
        """
    
        if (
            self.overlay_service
            is None
        ):
    
            return
    
        try:
            self.overlay_service.show_error_feedback(text)
        except Exception:
            self._observe("feedback_failed")

    def _play_audio_feedback(self):
        """
        Reproduce el tono de confirmación
        cuando el servicio de audio
        se encuentra disponible.
        """

        if (
            self.audio_feedback_service
            is None
        ):

            return

        try:
            self.audio_feedback_service.play_success()
        except Exception:
            self._observe("feedback_failed")

    def _execute_event(
        self,
        event
    ):
        with self.system_mode_manager.processing(event.timestamp) as active:
            if active:
                self._execute_active_event(event)

    def _apply_overlay(self, event):
        overlay = self.overlay_service
        if overlay is None:
            self._observe("not_executed", event)
            if event.action == SystemAction.ERASER_ON:
                self._show_error_feedback("Borrador no disponible")
            return

        drawing = event.action == SystemAction.DRAW
        mode = overlay.MODE_DRAW if drawing else overlay.MODE_ERASE
        before = bool(overlay.is_active and overlay.mode == mode)
        desired = {SystemAction.ERASER_ON: True, SystemAction.ERASER_OFF: False}.get(
            event.action, not before)
        if before != desired:
            if drawing:
                overlay.toggle_draw()
            else:
                overlay.toggle_erase()
        if bool(overlay.is_active and overlay.mode == mode) != desired:
            self._observe("result_unconfirmed", event)
            return

        self._observe("overlay_applied" if before != desired else "overlay_unchanged", event)
        self._record_session_event(event)
        label = "Dibujo" if drawing else "Borrador"
        status = "activado" if desired else "desactivado"
        feedback = "success" if event.source == EventSource.GESTURE else "mode"
        self._show_feedback(f"{label} {status}", feedback_type=feedback)
        self._play_audio_feedback()

    def _execute_active_event(
        self,
        event
    ):
        """
        Ejecuta el evento aprobado
        por FusionEngine.
        """

        with self._lock:
            if self._stopped:
                return

        if (
            event.event_type
            == EventType.ACTION
        ):

            if event.action is None:
                self._observe("not_executed", event)
                return

            if event.action in (SystemAction.DRAW, SystemAction.ERASE,
                                 SystemAction.ERASER_ON, SystemAction.ERASER_OFF):
                self._apply_overlay(event)
                return

            if event.action in (SystemAction.ZOOM_IN, SystemAction.ZOOM_OUT) and self.zoom_service is None:
                self._observe("not_executed", event)
                return

            # A limit and an unconfirmed native zoom can both return False.
            if event.action in (SystemAction.ZOOM_IN, SystemAction.ZOOM_OUT) and self.zoom_service is not None:
                operation = (self.zoom_service.zoom_in if event.action == SystemAction.ZOOM_IN
                             else self.zoom_service.zoom_out)
                try:
                    result = operation()
                except Exception:
                    self._result(event, False)
                    raise
                if result:
                    self._observe("zoom_applied", event)
                    self._record_session_event(event)
                    percentage = int(self.zoom_service.current_zoom * 100)
                    self._show_feedback(f"Zoom {percentage}%")
                    self._play_audio_feedback()
                else:
                    self._observe("zoom_unconfirmed", event)
                return

            # ACCIONES NORMALES
            # -----------------------------

            try:

                success = (
                    self.action_executor
                    .execute(
                        event.action
                    )
                )

            except Exception:
                self._result(event, False)
                raise

            if success is None:
                self._observe("result_unconfirmed", event)
                return
            success = bool(success)
            self._result(event, success)

            if not success:
            
                self._show_error_feedback(
                    "Acción no ejecutada"
                )

                return


            label = (
                self.ACTION_LABELS
                .get(
                    event.action
                )
            )

            if label is not None:
            
                self._show_feedback(
                    label
                )

            self._play_audio_feedback()

            return

        if (
            event.event_type
            == EventType.STATUS
        ):
        
            payload = (
                event.payload
                or {}
            )
        
            level = (
                payload.get(
                    "level"
                )
            )
        
            message = (
                payload.get(
                    "message"
                )
            )
        
            if level == "error" and payload.get("reason") not in ("unknown_command", "low_confidence"):
                if event.source == EventSource.VOICE:
                    self._observe("voice_error", event)
                self._record_session_event(event)

            if (
                level == "error"
                and message
            ):
        
                self._show_error_feedback(
                    message
                )
        
                return
        
            if (
                level in ("success", "mode")
                and message
            ):
        
                self._show_feedback(
                    message, feedback_type=level
                )
        
                if (
                    self.audio_feedback_service
                    is not None
                ):
        
                    self._play_audio_feedback()
        
                return
        
            return

        # -----------------------------
        # MOVIMIENTO DEL CURSOR
        # -----------------------------

        if (
            event.event_type
            == EventType.CURSOR_MOVE
        ):

            payload = event.payload
            try:
                if payload.get("mode") == "relative":
                    result = self.mouse.move_relative(payload.get("dx", 0), payload.get("dy", 0))
                elif payload.get("mode") == "absolute" and None not in (payload.get("x"), payload.get("y")):
                    result = self.mouse.move_to(payload["x"], payload["y"])
                else:
                    self._observe("cursor_unconfirmed", event)
                    return
            except Exception:
                self._observe("cursor_failed", event)
                raise
            if result is not True:
                self._observe("cursor_failed" if result is False else "cursor_unconfirmed", event)
                return
            self._observe("cursor_accepted", event)
            self._record_cursor_outcome(event)
            self._record_session_event(event)

    def stop(self):
        """Reject new events and wait for active batches before finalizing.

        Must be called outside a flush callback: a worker cannot wait for
        its own execution to finish.
        """
        thread_id = threading.get_ident()
        with self._condition:
            if (
                thread_id in self._active_flush_threads
                or thread_id == self._stop_thread
            ):
                raise RuntimeError(
                    "stop() no puede ejecutarse desde un callback activo "
                    "del coordinador."
                )

            if self._stopped:
                self._condition.wait_for(lambda: self._stop_complete)
                return

            self._stopped = True
            self._stop_thread = thread_id
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._pending_events.clear()
            self._finish_tickets(self._tickets)
            self._tickets.clear()
            self._pending_generations.clear()

        try:
            # Do not hold the coordinator lock while calling the EventBus.
            try:
                self.event_bus.unsubscribe_all(self._receive_event)
            except Exception as error:
                # The stopped guard also rejects callbacks already copied
                # by EventBus.publish() before unsubscription.
                print(
                    "ERROR DESUSCRIPCION MULTIMODAL: "
                    f"{type(error).__name__}: {error}"
                )

            with self._condition:
                self._condition.wait_for(
                    lambda: not self._active_flush_threads
                )

            if self.interaction_outcome_tracker is not None:
                try:
                    self.interaction_outcome_tracker.finalize_pending_drag()
                except Exception as error:
                    print(
                        "ERROR CIERRE INTERACCION: "
                        f"{type(error).__name__}: {error}"
                    )
        finally:
            with self._condition:
                self._stop_complete = True
                self._stop_thread = None
                self._condition.notify_all()
