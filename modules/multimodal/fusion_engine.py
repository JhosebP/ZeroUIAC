from domain.commands.system_actions import SystemAction
from domain.events.event_types import EventType
from modules.multimodal.priority_resolver import (
    PriorityResolver
)

from modules.multimodal.channel_manager import (
    ChannelManager
)

#4ta capa de abstracción para los eventos de interacción del usuario.
#Evalúa eventos de interacción y resuelve prioridades para la fusión multimodal.
#evaluación de eventos de interacción y resolución de prioridades para la fusión multimodal

class FusionEngine:
    """
    Motor inicial de fusión multimodal
    de ZeroUI-AC.

    Recibe eventos procedentes de los
    diferentes canales y determina cuáles
    deben continuar hacia la ejecución.
    """

    def __init__(
        self,
        priority_resolver=None,
        channel_manager=None,
        channel_weights=None
    ):
    
        if priority_resolver is None:
    
            priority_resolver = (
                PriorityResolver(
                    channel_weights=(
                        channel_weights
                    )
                )
            )
    
        self.priority_resolver = (
            priority_resolver
        )
    
        self.channel_manager = (
            channel_manager
            or ChannelManager()
        )

    def process_events(self, events, *, drag_active=False):
        """
        Procesa uno o varios eventos
        detectados dentro de una misma
        ventana de interacción.
        """

        if not events:
            return []

        enabled_events = [

            event

            for event in events

            if self.channel_manager.is_enabled(
                event.source
            )
        ]

        if not enabled_events:
            return []

        if drag_active:
            release = next((event for event in enabled_events
                            if event.event_type == EventType.ACTION
                            and event.action == SystemAction.STOP_DRAG), None)
            if release is not None:
                # One release, no competing or restarting action in this batch.
                # Retain the original event for scoring and admission checks.
                enabled_events = [release] + [event for event in enabled_events
                                              if event.event_type != EventType.ACTION]

        return (
            self.priority_resolver
            .resolve(enabled_events)
        )

    def process_event(self, event):
        """
        Método auxiliar para procesar
        solamente un evento.
        """

        return self.process_events(
            [event]
        )
