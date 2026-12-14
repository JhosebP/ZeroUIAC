from dataclasses import replace
from statistics import mean
from threading import RLock

from infrastructure.persistence.configuration_repository import (
    ConfigurationRepository
)


class CalibrationService:
    """
    Gestiona la calibración inicial del usuario.
    """

    def __init__(self, repository=None):

        self.repository = repository if repository is not None else ConfigurationRepository()
        self._lock = RLock()

        self.profile = self.repository.load()

    def _save_changes(self, **changes):
        with self._lock:
            candidate = replace(self.profile, **changes)
            self.repository.save(candidate)
            # Vision and voice keep references to this profile.
            vars(self.profile).update(changes)

    def calibrate_neutral(self, samples):
        """
        Calcula la posición neutra de la cabeza
        utilizando varias muestras.
        """

        if not samples:
            return False

        self._save_changes(
            neutral_yaw=mean(sample["yaw"] for sample in samples),
            neutral_pitch=mean(sample["pitch"] for sample in samples),
            neutral_roll=mean(sample["roll"] for sample in samples),
            is_calibrated=True,
        )

        return True

    def calibrate_cervical_range(self, samples):
        """
        Registra los límites aproximados
        del movimiento cervical.
        """

        if not samples:
            return False

        yaw_values = [
            sample["yaw"]
            for sample in samples
        ]

        pitch_values = [
            sample["pitch"]
            for sample in samples
        ]

        self._save_changes(
            cervical_yaw_min=min(yaw_values),
            cervical_yaw_max=max(yaw_values),
            cervical_pitch_min=min(pitch_values),
            cervical_pitch_max=max(pitch_values),
        )

        return True

    def set_microphone_gain(self, gain):
        """
        Guarda la sensibilidad inicial
        del micrófono.
        """

        self._save_changes(microphone_gain=gain)

    def set_selected_limb(self, limb):
        """
        Establece qué extremidad será rastreada.
        """

        if limb not in (
            "izquierda",
            "derecha"
        ):
            return False

        self._save_changes(selected_limb=limb)

        return True

    def get_profile(self):
        """
        Devuelve el perfil de calibración actual.
        """

        return self.profile
