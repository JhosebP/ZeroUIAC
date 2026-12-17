from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from domain.models.calibration_profile import CalibrationProfile
from domain.models.individual_profile import (
    AssistedDraft, Channel, IndividualProfile, ProfilePreferences, SetupMode, SetupStatus,
)
from infrastructure.persistence.configuration_repository import validate_calibration
from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository, encode
from infrastructure.persistence.schema import object_data, version
from infrastructure.persistence.storage_paths import StoragePaths


def _fields(data, required):
    version(data, 1)
    if object_data(data).keys() != set(required.split()):
        raise InvalidDocument("Unexpected or missing profile fields.")


def _enum(cls, value):
    try:
        return cls(value)
    except (TypeError, ValueError):
        raise InvalidDocument("Invalid profile enumeration.") from None


def _uuid(value):
    if not isinstance(value, str):
        raise InvalidDocument("Expected a canonical UUID.")
    identifier = _enum(UUID, value)
    if str(identifier) != value:
        raise InvalidDocument("Expected a canonical UUID.")
    return identifier


def _boolean(value):
    if type(value) is not bool:
        raise InvalidDocument("Expected a profile boolean.")
    return value


def _date(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise InvalidDocument("Invalid profile timestamp.") from None
    if stamp.utcoffset() is None:
        raise InvalidDocument("Profile timestamp requires a UTC offset.")
    return stamp


def validate_name(name):
    if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 120
            or any(not char.isprintable() for char in name)):
        raise InvalidDocument("Invalid profile display name.")
    return name.strip()


def _channels(data):
    if not isinstance(data, list):
        raise InvalidDocument("Expected a channel list.")
    channels = tuple(_enum(Channel, item) for item in data)
    if len(set(channels)) != len(channels):
        raise InvalidDocument("Duplicate interaction channel.")
    return channels


def _preferences(data):
    _fields(data, "schema_version channels")
    channels = _channels(data["channels"])
    # Voice is the accessible pause/recovery path of the current engine.
    if Channel.VOICE not in channels:
        raise InvalidDocument("Voice is required for accessible system controls.")
    return ProfilePreferences(channels)


def _calibration(data):
    version(data, 1)
    fields = validate_calibration(data)
    fields.pop("schema_version")
    if (fields["sensitivity_x"] <= 0 or fields["sensitivity_y"] <= 0
            or fields["dead_zone"] < 0 or fields["microphone_gain"] <= 0):
        raise InvalidDocument("Settings must preserve movement and voice input.")
    return CalibrationProfile.from_dict(fields)


def _draft(data):
    if data is None:
        return None
    _fields(data, "schema_version calibration available preferences limb_confirmed voice_confirmed verified")
    available = _channels(data["available"])
    preferences = None if data["preferences"] is None else _preferences(data["preferences"])
    draft = AssistedDraft(
        _calibration(data["calibration"]), available, preferences,
        _boolean(data["limb_confirmed"]), _boolean(data["voice_confirmed"]),
        _boolean(data["verified"]),
    )
    if preferences and not set(preferences.channels).issubset(available):
        raise InvalidDocument("Draft selects an unavailable channel.")
    if draft.verified and draft.pending_steps():
        raise InvalidDocument("Incomplete assisted draft cannot be verified.")
    return draft


def _profile(data):
    _fields(data, "schema_version id name enabled mode status created_at updated_at preferences calibration draft")
    profile = IndividualProfile(
        _uuid(data["id"]), validate_name(data["name"]), _boolean(data["enabled"]),
        _enum(SetupMode, data["mode"]), _enum(SetupStatus, data["status"]),
        _date(data["created_at"]), _date(data["updated_at"]),
        _preferences(data["preferences"]), _calibration(data["calibration"]), _draft(data["draft"]),
    )
    if profile.updated_at < profile.created_at:
        raise InvalidDocument("Profile update precedes creation.")
    if (profile.status == SetupStatus.READY and Channel.HEAD in profile.preferences.channels
            and not profile.calibration.is_calibrated):
        raise InvalidDocument("Head control requires a recorded neutral position.")
    return profile


def _prefs_json(prefs):
    return {"schema_version": 1, "channels": [channel.value for channel in prefs.channels]}


def _cal_json(cal):
    return {"schema_version": 1, **cal.to_dict()}


def _profile_json(profile):
    draft = profile.draft
    return {
        "schema_version": 1, "id": str(profile.profile_id), "name": profile.name,
        "enabled": profile.enabled, "mode": profile.mode.value, "status": profile.status.value,
        "created_at": profile.created_at.isoformat(), "updated_at": profile.updated_at.isoformat(),
        "preferences": _prefs_json(profile.preferences), "calibration": _cal_json(profile.calibration),
        "draft": None if draft is None else {
            "schema_version": 1, "calibration": _cal_json(draft.calibration),
            "available": [channel.value for channel in draft.available],
            "preferences": None if draft.preferences is None else _prefs_json(draft.preferences),
            "limb_confirmed": draft.limb_confirmed, "voice_confirmed": draft.voice_confirmed,
            "verified": draft.verified,
        },
    }


def _validate_registry(data):
    if object_data(data).get("schema_version") == 1:
        _fields(data, "schema_version profiles selected")
    else:
        version(data, 2)
        if data.keys() != {"schema_version", "profiles", "selected", "recovery_id"}:
            raise InvalidDocument("Invalid profile registry fields.")
        if data["recovery_id"] is not None:
            _uuid(data["recovery_id"])
    for key, value in object_data(data["profiles"]).items():
        if _profile(value).profile_id != _uuid(key):
            raise InvalidDocument("Profile identity does not match its registry key.")
    if data["selected"] is not None:
        _uuid(data["selected"])
        entry = data["profiles"].get(data["selected"])
        if entry is None or not entry["enabled"] or entry["status"] != SetupStatus.READY.value:
            raise InvalidDocument("Registry selection is unavailable.")
    return data


class _RegistryStore(JsonRepository):
    publication = None

    def _publish(self, temp, path):
        if self.publication and path == self.path:
            with self.publication():
                return super()._publish(temp, path)
        return super()._publish(temp, path)

    def _prepare_recovery(self, value, raw):
        # A fresh ID also prevents confirmation with a revision from an earlier recovery.
        restored = self.validate(dict(value, schema_version=2, recovery_id=str(uuid4())))
        return restored, encode(restored)


@dataclass
class ProfileRegistry:
    profiles: dict[UUID, IndividualProfile]
    selected_id: UUID | None
    revision: str | None
    recovery_id: UUID | None = None


class ProfileRepository:
    def __init__(self, storage_root=None, *, publication=None):
        self.paths = StoragePaths(storage_root)
        self._store = _RegistryStore(
            self.paths.root / "profiles" / "registry.json", self.paths.root, _validate_registry,
        )

        self._store.publication = publication

    def load(self):
        data, revision = self._store.load()
        if data is None:
            return ProfileRegistry({}, None, revision)
        return ProfileRegistry(
            {_uuid(key): _profile(value) for key, value in data["profiles"].items()},
            None if data["selected"] is None else _uuid(data["selected"]),
            revision,
            None if data.get("recovery_id") is None else _uuid(data["recovery_id"]),
        )

    def save(self, registry):
        return self._store.save({
            "schema_version": 2,
            "recovery_id": None if registry.recovery_id is None else str(registry.recovery_id),
            "profiles": {str(key): _profile_json(value) for key, value in registry.profiles.items()},
            "selected": None if registry.selected_id is None else str(registry.selected_id),
        }, expected=registry.revision)
