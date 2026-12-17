from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

from application.calibration.calibration_service import CalibrationService
from application.profiles.profile_lifecycle import ProfileLifecycle
from domain.models.calibration_profile import CalibrationProfile
from domain.models.individual_profile import (
    AssistedDraft, CALIBRATION_GROUPS, Channel, IndividualProfile, ProfilePreferences,
    SetupMode, SetupStatus, differs,
)
from infrastructure.persistence.json_repository import InvalidDocument, StorageConflict
from infrastructure.persistence.profile_repository import ProfileRepository, validate_name
from infrastructure.persistence.schema import number, object_data


class ProfileNotFound(ValueError):
    pass


class ProfileStepConflict(InvalidDocument):
    pass


class _DraftCalibration:
    """In-memory repository for reusing the real sample calculations."""

    def __init__(self, calibration):
        self.calibration = replace(calibration)

    def load(self):
        return self.calibration

    def save(self, profile):
        self.calibration = profile


class ProfileService:
    def __init__(self, storage_root=None, *, publication=None):
        self.repository = ProfileRepository(storage_root, publication=publication)
        self.lifecycle = ProfileLifecycle(self.repository.paths.root)

    def snapshot(self):
        """Return profiles, selection and the revision required for a mutation."""
        return self.repository.load()

    @staticmethod
    def _find(registry, profile_id):
        if not isinstance(profile_id, UUID):
            raise InvalidDocument("A profile identifier must be a UUID.")
        if profile_id not in registry.profiles:
            raise ProfileNotFound("Profile does not exist.")
        return registry.profiles[profile_id]

    def get(self, profile_id):
        return self._find(self.snapshot(), profile_id)

    def profile_storage_root(self, profile_id):
        """Address for future isolated motor data; does not create directories."""
        return self.repository.paths.profile_root(self.get(profile_id).profile_id)

    def list_profiles(self):
        return tuple(self.snapshot().profiles.values())

    def selected(self):
        registry = self.snapshot()
        return None if registry.selected_id is None else self._find(registry, registry.selected_id)

    def configuration_status(self, profile_id):
        profile = self.get(profile_id)
        return profile.status, None if profile.draft is None else profile.draft.pending_steps()

    @contextmanager
    def _edit(self, revision):
        with self.lifecycle.stopped():
            registry = self.snapshot()
            if registry.revision != revision:
                raise StorageConflict("Profile registry changed; reload before saving.")
            yield registry
            self.repository.save(registry)

    @contextmanager
    def _profile_edit(self, profile_id, revision):
        with self._edit(revision) as registry:
            yield registry, self._find(registry, profile_id)

    @staticmethod
    def _put(registry, profile, **changes):
        profile = replace(
            profile, updated_at=max(datetime.now(timezone.utc), profile.updated_at), **changes,
        )
        registry.profiles[profile.profile_id] = profile
        if registry.selected_id == profile.profile_id and (
            not profile.enabled or profile.status != SetupStatus.READY
        ):
            registry.selected_id = None
        return profile

    @staticmethod
    def _preferences(channels):
        return ProfilePreferences(tuple(Channel(item) for item in channels))

    def create(self, name, mode, *, revision):
        with self._edit(revision) as registry:
            profile_id = uuid4()
            while profile_id in registry.profiles:
                profile_id = uuid4()
            now = datetime.now(timezone.utc)
            profile = IndividualProfile(
                profile_id, validate_name(name), True, SetupMode(mode), SetupStatus.PENDING,
                now, now, ProfilePreferences((Channel.VOICE,)), CalibrationProfile(),
            )
            registry.profiles[profile_id] = profile
        return profile

    def rename(self, profile_id, name, *, revision):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            return self._put(registry, profile, name=validate_name(name))

    def set_enabled(self, profile_id, enabled, *, revision):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            return self._put(registry, profile, enabled=enabled)

    def select(self, profile_id, *, revision):
        with self._edit(revision) as registry:
            if profile_id is not None:
                profile = self._find(registry, profile_id)
                if not profile.enabled or profile.status != SetupStatus.READY:
                    raise InvalidDocument("Profile is disabled or not ready.")
            registry.selected_id = profile_id
            registry.recovery_id = None

    def update_preferences(self, profile_id, channels, *, revision):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            preferences = self._preferences(channels)
            status = profile.status
            if Channel.HEAD in preferences.channels and not profile.calibration.is_calibrated:
                status = SetupStatus.PENDING
            return self._put(registry, profile, preferences=preferences, status=status)

    def configure_manual(self, profile_id, channels, *, revision, neutral=None, **settings):
        allowed = {
            "sensitivity_x", "sensitivity_y", "dead_zone", "selected_limb",
            "microphone_gain", "microphone_sample_rate",
        }
        if settings.keys() - allowed:
            raise InvalidDocument("Unsupported manual calibration field.")
        with self._profile_edit(profile_id, revision) as (registry, profile):
            if profile.draft is not None:
                raise ProfileStepConflict("Cancel or confirm the assisted draft first.")
            calibration = replace(profile.calibration, **settings)
            if neutral is not None:
                calibration = self._samples(calibration, [neutral], cervical=False)
            preferences = self._preferences(channels)
            ready = Channel.HEAD not in preferences.channels or calibration.is_calibrated
            return self._put(
                registry, profile, preferences=preferences, calibration=calibration,
                mode=SetupMode.MANUAL, status=SetupStatus.READY if ready else SetupStatus.PENDING,
            )

    def begin_assisted(self, profile_id, *, revision):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            if profile.draft is not None:
                return profile
            return self._put(registry, profile, draft=AssistedDraft(replace(profile.calibration)))

    def _update_draft(self, profile_id, revision, update):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            if profile.draft is None:
                raise ProfileStepConflict("No assisted configuration is in progress.")
            return self._put(registry, profile, draft=update(profile.draft))

    def choose_assisted_channels(self, profile_id, available, selected, *, revision):
        def choose(draft):
            return replace(
                draft, available=tuple(Channel(item) for item in available),
                preferences=self._preferences(selected), limb_confirmed=False,
                voice_confirmed=False, verified=False,
            )
        return self._update_draft(profile_id, revision, choose)

    @staticmethod
    def _require_channel(draft, channel):
        if draft.preferences is None or channel not in draft.preferences.channels:
            raise ProfileStepConflict("This step does not apply to the selected channels.")

    @staticmethod
    def _samples(calibration, samples, *, cervical):
        checked = []
        axes = ("yaw", "pitch") if cervical else ("yaw", "pitch", "roll")
        for sample in samples:
            sample = object_data(sample)
            checked.append({axis: number(sample.get(axis)) for axis in axes})
        if not checked:
            raise InvalidDocument("At least one actual pose sample is required.")
        repository = _DraftCalibration(calibration)
        service = CalibrationService(repository)
        if cervical:
            service.calibrate_cervical_range(checked)
        else:
            service.calibrate_neutral(checked)
        return service.get_profile()

    @staticmethod
    def measured_neutral(samples):
        measured = ProfileService._samples(CalibrationProfile(), samples, cervical=False)
        return {axis: getattr(measured, "neutral_" + axis) for axis in ("yaw", "pitch", "roll")}

    def record_assisted_pose(self, profile_id, samples, *, revision, cervical=False):
        def record(draft):
            self._require_channel(draft, Channel.HEAD)
            return replace(
                draft, calibration=self._samples(draft.calibration, samples, cervical=cervical),
                verified=False,
            )
        return self._update_draft(profile_id, revision, record)

    def configure_assisted_limb(self, profile_id, lateralidad, *, revision):
        def configure(draft):
            self._require_channel(draft, Channel.LIMB)
            return replace(
                draft, calibration=replace(draft.calibration, selected_limb=lateralidad),
                limb_confirmed=True, verified=False,
            )
        return self._update_draft(profile_id, revision, configure)

    def configure_assisted_voice(self, profile_id, gain, sample_rate, *, revision):
        def configure(draft):
            self._require_channel(draft, Channel.VOICE)
            return replace(
                draft, calibration=replace(
                    draft.calibration, microphone_gain=gain, microphone_sample_rate=sample_rate,
                ),
                voice_confirmed=True, verified=False,
            )
        return self._update_draft(profile_id, revision, configure)

    def verify_assisted(self, profile_id, *, revision):
        def verify(draft):
            if replace(draft, verified=True).pending_steps():
                raise ProfileStepConflict("Complete the applicable assisted steps before verification.")
            return replace(draft, verified=True)
        return self._update_draft(profile_id, revision, verify)

    @staticmethod
    def _applicable(draft):
        channels = draft.preferences.channels
        groups = ["gain", "sample_rate"]
        if Channel.LIMB in channels:
            groups.append("limb")
        if Channel.HEAD in channels:
            groups.extend(("neutral", "range"))
        return groups

    @classmethod
    def review_fields(cls, profile):
        # Older drafts have no persisted base revision. Never infer which of
        # two distinct recorded poses was measured last from a fresh GET.
        draft = profile.draft
        if not draft or not draft.preferences:
            return []
        return [key for key in cls._applicable(draft)
                if differs(profile.calibration, draft.calibration, CALIBRATION_GROUPS[key])
                and (profile.calibration.is_calibrated if key == "neutral" else
                     profile.status == SetupStatus.READY or profile.calibration.is_calibrated)]

    def confirm_assisted(self, profile_id, *, revision, resolutions=None):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            draft = profile.draft
            if draft is None or draft.pending_steps():
                raise ProfileStepConflict("Assisted configuration is incomplete.")
            resolutions = {} if resolutions is None else resolutions
            if (set(resolutions) != set(self.review_fields(profile))
                    or any(choice not in ("current", "draft") for choice in resolutions.values())):
                raise ProfileStepConflict("Review calibration differences before confirming.")
            # Only fields explicitly configurable in this assisted flow may
            # replace live settings. Hidden and unrelated fields stay current.
            changes = {name: getattr(draft.calibration, name)
                       for key in self._applicable(draft)
                       if resolutions.get(key, "draft") == "draft"
                       for name in CALIBRATION_GROUPS[key]}
            return self._put(
                registry, profile, preferences=draft.preferences,
                calibration=replace(profile.calibration, **changes),
                mode=SetupMode.ASSISTED, status=SetupStatus.READY, draft=None,
            )

    def cancel_assisted(self, profile_id, *, revision):
        with self._profile_edit(profile_id, revision) as (registry, profile):
            return self._put(registry, profile, draft=None)
