"""Execution scope owned by the motor lease, never shared between runs."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from application.calibration.calibration_service import CalibrationService
from application.profiles.profile_lifecycle import ProfileRuntimeBlocked
from domain.models.individual_profile import Channel, SetupStatus
from infrastructure.persistence.configuration_repository import ConfigurationRepository
from infrastructure.persistence.json_repository import InvalidDocument, StorageConflict
from infrastructure.persistence.profile_repository import ProfileRepository
from infrastructure.persistence.schema import nonnegative_int
from modules.adaptation.session_persistence import SessionPersistence


class _ActiveCalibration:
    def __init__(self, repository, registry):
        self.repository = repository
        self.key = registry.selected_id
        self.revision = registry.revision
        self.initial = registry.profiles[self.key].calibration
        self.lock = RLock()
        self.closed = False

    def load(self):
        return replace(self.initial)

    def save(self, calibration):
        with self.lock:
            if self.closed:
                raise StorageConflict("La sesión de calibración terminó.")
            registry = self.repository.load()
            if (registry.revision != self.revision or registry.selected_id != self.key
                    or registry.recovery_id is not None):
                raise StorageConflict("Cambió el catálogo durante la sesión.")
            profile = registry.profiles[self.key]
            registry.profiles[self.key] = replace(
                profile, calibration=calibration,
                draft=(profile.draft.after_calibration(profile.calibration, calibration)
                       if profile.draft else None),
                updated_at=max(profile.updated_at, datetime.now(timezone.utc)),
            )
            self.revision = self.repository.save(registry)

    def close(self):
        with self.lock:
            self.closed = True


class ProfileSessions(SessionPersistence):
    COUNTERS = ("correction_events", "cursor_samples", "drag_attempts", "drag_successes", "drag_failures")

    def __init__(self, paths, key, tracker):
        super().__init__(paths.profile_root(key) / "sessions", storage_root=paths.root)
        self.key = str(key)
        self.tracker = tracker

    def _validate_summary(self, data):
        value = super()._validate_summary(data)
        if value.get("profile_id") != self.key or data.get("schema_version") != 1:
            raise InvalidDocument("Sesión ajena o sin versión.")
        for name in self.COUNTERS:
            nonnegative_int(value["metrics"].get(name))
        return value

    def save(self, summary):
        outcomes = self.tracker.snapshot()
        metrics = dict(summary["metrics"], **{k: outcomes[k] for k in self.COUNTERS})
        return super().save(dict(summary, schema_version=1, profile_id=self.key, metrics=metrics))


@dataclass(frozen=True)
class ExecutionContext:
    profile_id: UUID | None
    session_id: str
    directory: Path
    channels: frozenset[Channel]
    calibration: CalibrationService
    sessions: SessionPersistence
    profile_name: str | None = None

    @property
    def mode(self):
        return "unassigned" if self.profile_id is None else "personalized"


@contextmanager
def execution_context(paths, lifecycle, unassigned, tracker):
    # Caller holds lifecycle.motor() throughout construction, use and teardown.
    repository = ProfileRepository(paths.root)
    registry = None if unassigned else repository.load()
    if registry is not None:
        lifecycle.require_certain_selection(registry)
    key = registry.selected_id if registry else None
    session_id = str(uuid4())
    active = None
    if key is None:
        directory = paths.unassigned
        channels = frozenset(Channel)
        sessions = SessionPersistence(storage_root=paths.root)
        config = ConfigurationRepository(storage_root=paths.root)
    else:
        profile = registry.profiles.get(key)
        if not profile or not profile.enabled or profile.status != SetupStatus.READY:
            raise ProfileRuntimeBlocked("El perfil seleccionado no está disponible.")
        directory = paths.profile_root(key)
        channels = frozenset(profile.preferences.channels)
        sessions = ProfileSessions(paths, key, tracker)
        if sessions.load(session_id) is not None:
            raise StorageConflict("Ya existe la sesión.")
        active = config = _ActiveCalibration(repository, registry)
    try:
        yield ExecutionContext(key, session_id, directory, channels, CalibrationService(config), sessions,
                               profile.name if key is not None else None)
    finally:
        if active is not None:
            active.close()
