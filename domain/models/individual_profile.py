from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from uuid import UUID

from domain.models.calibration_profile import CalibrationProfile


class SetupMode(str, Enum):
    MANUAL = "manual"
    ASSISTED = "assisted"


class SetupStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"


class Channel(str, Enum):
    HEAD = "head"
    LIMB = "limb"
    VOICE = "voice"


@dataclass(frozen=True)
class ProfilePreferences:
    channels: tuple[Channel, ...]


# Keep coordinates of a single measurement together. Other parameters can
# change independently. This metadata is never part of the stored document.
CALIBRATION_GROUPS = {
    "neutral": ("neutral_yaw", "neutral_pitch", "neutral_roll", "is_calibrated"),
    "range": ("cervical_yaw_min", "cervical_yaw_max", "cervical_pitch_min", "cervical_pitch_max"),
    "gain": ("microphone_gain",),
    "sample_rate": ("microphone_sample_rate",),
    "limb": ("selected_limb",),
    "x": ("sensitivity_x",),
    "y": ("sensitivity_y",),
    "dead_zone": ("dead_zone",),
}


def differs(left, right, names):
    return any(getattr(left, name) != getattr(right, name) for name in names)


@dataclass(frozen=True)
class AssistedDraft:
    calibration: CalibrationProfile
    available: tuple[Channel, ...] = ()
    preferences: ProfilePreferences | None = None
    limb_confirmed: bool = False
    voice_confirmed: bool = False
    verified: bool = False

    def after_calibration(self, previous, current):
        if previous == current:
            return self
        # Rebase inherited values, retaining divergent user edits for review.
        changes = {}
        for names in CALIBRATION_GROUPS.values():
            if not differs(self.calibration, previous, names):
                changes.update({key: getattr(current, key) for key in names})
        return replace(self, calibration=replace(self.calibration, **changes), verified=False)

    def pending_steps(self):
        if self.preferences is None:
            return ("channels",)
        channels = self.preferences.channels
        steps = []
        if Channel.HEAD in channels and not self.calibration.is_calibrated:
            steps.append("neutral")
        if Channel.LIMB in channels and not self.limb_confirmed:
            steps.append("limb")
        if Channel.VOICE in channels and not self.voice_confirmed:
            steps.append("voice")
        if not self.verified:
            steps.append("verification")
        return tuple(steps)


@dataclass(frozen=True)
class IndividualProfile:
    profile_id: UUID
    name: str
    enabled: bool
    mode: SetupMode
    status: SetupStatus
    created_at: datetime
    updated_at: datetime
    preferences: ProfilePreferences
    calibration: CalibrationProfile
    draft: AssistedDraft | None = None
