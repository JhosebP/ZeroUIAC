from dataclasses import dataclass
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


@dataclass(frozen=True)
class AssistedDraft:
    calibration: CalibrationProfile
    available: tuple[Channel, ...] = ()
    preferences: ProfilePreferences | None = None
    limb_confirmed: bool = False
    voice_confirmed: bool = False
    verified: bool = False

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
