import threading

from domain.events.event_types import (
    EventSource,
    EventType
)

from domain.events.interaction_event import (
    InteractionEvent
)

from modules.voice.microphone import (
    MicrophoneStream
)

from modules.voice.recognizer import (
    VoiceRecognizer
)

from modules.voice.voice_commands import (
    VOICE_ACTION_MAP,
    SYSTEM_CONTROL_COMMANDS,
)

from application.interaction.system_mode_manager import (
    SystemModeManager,
    UnsafeSystemStateError,
)

from application.interaction.dictation_service import (
    DictationService
)

from application.interaction.zoom_mode_manager import (
    ZoomModeManager
)


class VoiceControlService:
    """
    Gestiona el canal de voz de ZeroUI-AC.

    El audio puede trabajar en dos modos:

    COMMAND:
        Reconoce comandos predefinidos.

    DICTATION:
        Reconoce texto libre y lo escribe
        en la aplicación activa.
    """

    ACTIVATE_DICTATION_COMMAND = (
        "activar dictado"
    )

    ACTIVATE_ZOOM_COMMAND = (
        "activar zoom"
    )

    DEACTIVATE_ZOOM_COMMAND = (
        "desactivar zoom"
    )

    def __init__(
        self,
        event_bus,
        calibration_profile,
        dictation_service,
        voice_mode_manager,
        zoom_mode_manager=None,
        system_mode_manager=None,
        observe=None,
    ):
        self._observer = observe
        self.event_bus = (
            event_bus
        )
        self.system_mode_manager = system_mode_manager or SystemModeManager()

        self.profile = (
            calibration_profile
        )

        self.dictation_service = (
            dictation_service
        )

        self.voice_mode_manager = (
            voice_mode_manager
        )

        if zoom_mode_manager is None:

            zoom_mode_manager = (
                ZoomModeManager()
            )

        self.zoom_mode_manager = (
            zoom_mode_manager
        )

        self.stop_event = (
            threading.Event()
        )

        self.thread = None
        self._ready = threading.Event()
        self._failure = None
        self.release_error = None

    def _observe(self, stage):
        if self._observer is not None:
            try:
                self._observer(stage)
            except Exception:
                pass  # Diagnostic failure cannot disable system controls.

    def _publish_voice_error(
        self,
        message,
        reason
    ):
        """
        Publica un evento de estado
        correspondiente a un error
        de reconocimiento de voz.
        """

        event = InteractionEvent(
            source=EventSource.VOICE,
            event_type=EventType.STATUS,
            payload={
                "level": "error",
                "message": message,
                "reason": reason
            }
        )

        self.event_bus.publish(
            event
        )

    def _publish_voice_feedback(
        self,
        message,
        reason
    ):
        """
        Publica una confirmación de estado
        producida por un comando de voz.
        """

        event = InteractionEvent(
            source=EventSource.VOICE,
            event_type=EventType.STATUS,
            payload={
                "level": "mode",
                "message": message,
                "reason": reason
            }
        )

        try:
            self.event_bus.publish(event)
        except Exception:
            # A failed status notification must not undo a mode change.
            pass

    def _handle_system_control(self, command, recognizer):
        if command not in SYSTEM_CONTROL_COMMANDS:
            return False
        retry = (
            command == "zero ui suspender" and self.system_mode_manager.release_pending
        )
        if self.system_mode_manager.is_suspended() and command != "zero ui activar" and not retry:
            return False

        error_message = None
        try:
            if command == "zero ui suspender":
                self.system_mode_manager.suspend()
            elif command == "zero ui activar":
                self.system_mode_manager.activate()
        except UnsafeSystemStateError:
            error_message = "No se pudo liberar la acción con seguridad."
            print(error_message)

        if command in ("zero ui suspender", "zero ui activar"):
            recognizer.reset()
            # Discard buffered dictation while preserving its selected mode.
            self.dictation_service.recognizer.reset()

        # UI controls are SYSTEM status, never technical Windows actions.
        event = InteractionEvent(
            source=EventSource.SYSTEM,
            event_type=EventType.STATUS,
            payload={
                "level": "system_control",
                "command": command,
                "message": SYSTEM_CONTROL_COMMANDS[command],
                "transition_error": error_message,
            },
        )
        try:
            self.event_bus.publish(event)
        except Exception:
            pass
        return True

    def _process_command_mode(
        self,
        audio,
        recognizer
    ):
        """
        Procesa audio cuando el sistema
        está en modo COMMAND.
        """

        command = (
            recognizer
            .process_audio(
                audio
            )
        )

        if command is None:
            status = getattr(recognizer, "last_status", None)
            if status in ("partial", "unknown", "low_confidence", "empty", "invalid_result"):
                self._observe("voice_" + status)
            # A rejected hypothesis does not establish a command attempt.
            return None

        self._observe("voice_recognized")
        if self._handle_system_control(command, recognizer):
            return command

        if (
            command
            == self.ACTIVATE_DICTATION_COMMAND
        ):

            recognizer.reset()

            if self.dictation_service.start() is False:
                return None

            self._publish_voice_feedback(
                message="Dictado activado",
                reason="dictation_mode_enabled",
            )

            print(
                "Modo dictado activado."
            )

            return (
                self.ACTIVATE_DICTATION_COMMAND
            )

        if (
            command
            == self.ACTIVATE_ZOOM_COMMAND
        ):
        
            self.zoom_mode_manager.enable()
        
            self._publish_voice_feedback(
                message="Zoom activado",
                reason="zoom_mode_enabled"
            )
        
            print(
                "Modo zoom activado."
            )
        
            return command
        
        
        if (
            command
            == self.DEACTIVATE_ZOOM_COMMAND
        ):
        
            self.zoom_mode_manager.disable()
        
            self._publish_voice_feedback(
                message="Zoom desactivado",
                reason="zoom_mode_disabled"
            )
        
            print(
                "Modo zoom desactivado."
            )
        
            return command

        action = (
            VOICE_ACTION_MAP
            .get(command)
        )

        if action is None:

            self._publish_voice_error(
                message=(
                    "Comando sin acción disponible"
                ),
                reason=(
                    "action_not_available"
                )
            )

            return command

        event = InteractionEvent(
            source=EventSource.VOICE,
            event_type=EventType.ACTION,
            action=action,
            confidence=1.0,
            conflict_key="action"
        )

        self.event_bus.publish(
            event
        )

        return command

    def _process_dictation_mode(
        self,
        audio,
        recognizer
    ):
        """
        Procesa audio cuando el sistema
        está en modo DICTATION.
        """

        result = (
            self.dictation_service
            .process_audio(
                audio
            )
        )

        if result is None:
            return None

        if result in SYSTEM_CONTROL_COMMANDS:
            self._handle_system_control(result, recognizer)
            return result

        if (
            result
            == DictationService.EXIT_PHRASE
        ):

            recognizer.reset()

            self._publish_voice_feedback(
                message="Dictado desactivado",
                reason="dictation_mode_disabled",
            )

            print(
                "Modo dictado finalizado."
            )

            print(
                "Modo comandos activado."
            )

            return result

        return result

    def process_audio(
        self,
        audio,
        recognizer
    ):
        """
        Decide qué reconocedor debe procesar
        el audio según el modo actual.
        """

        with self.system_mode_manager.processing() as active:
            if not active:
                # Keep the command recognizer/microphone alive. All other
                # recognized phrases and recognition errors stay silent.
                command = recognizer.process_audio(audio)
                if command == "zero ui activar" or (
                    command == "zero ui suspender" and self.system_mode_manager.release_pending
                ):
                    self._handle_system_control(command, recognizer)
                    return command
                if command is not None:
                    self._observe("ignored_command")
                return None
            if audio is not None:
                self._observe("audio_block")
            return self._process_active_audio(audio, recognizer)

    def _process_active_audio(self, audio, recognizer):
        if (
            self.voice_mode_manager
            .is_dictation_mode()
        ):

            return (
                self._process_dictation_mode(
                    audio,
                    recognizer
                )
            )

        return (
            self._process_command_mode(
                audio,
                recognizer
            )
        )

    def _run(self):

        self.consent.check("microphone")
        recognizer = VoiceRecognizer(sample_rate=self.profile.microphone_sample_rate)

        microphone = MicrophoneStream(
            sample_rate=(
                self.profile
                .microphone_sample_rate
            ),
            gain=(
                self.profile
                .microphone_gain
            )
        )

        try:
            if self.stop_event.is_set():
                return
            microphone.permitted = lambda: self.consent.allowed("microphone")
            self.consent.check("microphone")
            try:
                microphone.start()
            except Exception:
                self.consent.report("microphone", "apertura fallida")
                raise
            self.consent.report("microphone", "abierto")
            self._ready.set()

            print(
                "Reconocimiento de voz iniciado."
            )

            while (
                self.consent.allowed('microphone') and not self.stop_event.is_set()
            ):

                audio = (
                    microphone.read()
                )

                if self.stop_event.is_set():
                    break
                if audio is None:
                    continue

                if not self.consent.allowed("microphone"):
                    break
                self.consent.report("microphone", "captura observada")
                self.process_audio(
                    audio,
                    recognizer
                )

        finally:

            try:
                microphone.stop()
                self.consent.report("microphone", "cerrado")
            except Exception as error:
                # Preserve any simultaneous recognition error independently.
                self.release_error = error
                self.consent.report("microphone", "liberación sin confirmar")

    def _worker(self):
        try:
            self._run()
        except Exception as error:
            self._failure = error
        finally:
            self._ready.set()

    def require_running(self):
        if self._failure is not None or not self.thread.is_alive():
            raise RuntimeError("No está disponible la voz para suspensión y reactivación.") from self._failure

    def start(self):

        self._ready.clear()
        self._failure = None
        self.release_error = None
        self.stop_event.clear()

        self.thread = (
            threading.Thread(
                target=self._worker,
                daemon=True
            )
        )

        self.thread.start()
        if not self._ready.wait(timeout=30):
            raise RuntimeError("Tiempo de inicio de voz agotado.")
        self.require_running()

    @property
    def worker_error(self):
        return self._failure

    def stop(self):

        self.stop_event.set()

        if self.thread is not None and self.thread.ident is not None:
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                raise RuntimeError("No se pudo confirmar el cierre del servicio de voz.")
