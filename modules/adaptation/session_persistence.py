from datetime import datetime
from math import isclose
from pathlib import Path, PureWindowsPath
import re

from domain.events.event_types import EventSource
from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository
from infrastructure.persistence.schema import nonnegative_int, number, object_data, version
from infrastructure.persistence.storage_paths import StoragePaths


SCHEMA_VERSION = 1
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
COUNT_METRICS = {
    "total_events", "action_events", "cursor_events", "error_events",
    "voice_error_events", "channel_switches", "user_channel_switches",
    "action_interval_samples", "movement_samples",
}
NUMERIC_METRICS = {
    "active_seconds", "suspended_seconds", "idle_seconds",
    "duration_seconds", "average_action_interval_seconds",
    "average_movement_magnitude", "movement_variability",
}
RATES = {"error_rate", "voice_error_rate"}
SOURCES = {source.value for source in EventSource}
FATIGUE_COMPONENTS = {"duration", "voice_error", "action_interval", "movement", "switching"}


def validate_session_id(session_id):
    if not isinstance(session_id, str) or not SESSION_ID_PATTERN.fullmatch(session_id):
        raise InvalidDocument("Invalid session identifier.")
    if PureWindowsPath(f"{session_id}.json").is_reserved():
        raise InvalidDocument("Reserved session identifier.")
    return session_id


def _timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise InvalidDocument("Invalid session timestamp.") from None
    if stamp.utcoffset() is None:
        raise InvalidDocument("Session timestamp requires a UTC offset.")
    return stamp


def validate_session(data):
    version(data, SCHEMA_VERSION, unversioned=True)
    validate_session_id(data.get("session_id"))
    start, end = _timestamp(data.get("started_at")), _timestamp(data.get("ended_at"))
    if end < start:
        raise InvalidDocument("Session end precedes its start.")
    metrics = object_data(data.get("metrics"))
    for key, value in metrics.items():
        if key in COUNT_METRICS:
            nonnegative_int(value)
        elif key in NUMERIC_METRICS:
            number(value, minimum=0)
        elif key in RATES:
            number(value, minimum=0, maximum=1)
        elif key == "source_counts":
            for source, count in object_data(value).items():
                if source not in SOURCES:
                    raise InvalidDocument("Unknown event source.")
                nonnegative_int(count)
    if {"active_seconds", "suspended_seconds", "idle_seconds"}.intersection(metrics):
        total = number(metrics.get("duration_seconds"), minimum=0)
        active = number(metrics.get("active_seconds"), minimum=0, maximum=total)
        paused = number(metrics.get("suspended_seconds"), minimum=0, maximum=total)
        if not isclose(active + paused, total, rel_tol=1e-14, abs_tol=1e-9):
            raise InvalidDocument("Inconsistent session times.")
        if metrics.get("idle_seconds", 0) > active + 1e-9:
            raise InvalidDocument("Idle time exceeds active time.")
    fatigue = object_data(data.get("fatigue"))
    components = object_data(fatigue.get("components", {}))
    level = fatigue.get("level")
    if "score" not in fatigue:
        raise InvalidDocument("Missing fatigue score.")
    if level == "unavailable":
        if fatigue["score"] is not None or components:
            raise InvalidDocument("Unavailable fatigue cannot contain measurements.")
    elif level in ("low", "medium", "high"):
        number(fatigue["score"], minimum=0, maximum=1)
        for component, value in components.items():
            if component not in FATIGUE_COMPONENTS:
                raise InvalidDocument("Unknown fatigue component.")
            number(value, minimum=0, maximum=1)
    else:
        raise InvalidDocument("Unknown fatigue level.")
    if "coverage" in fatigue:
        if level == "unavailable":
            valid = fatigue["coverage"] in ("unavailable", "unknown")
        else:
            expected = "full" if components.keys() == FATIGUE_COMPONENTS else "partial"
            valid = bool(components) and fatigue["coverage"] == expected
        if not valid:
            raise InvalidDocument("Inconsistent fatigue coverage.")
    if "description" in data and not isinstance(data["description"], str):
        raise InvalidDocument("Session description must be text.")
    return {**data, "schema_version": SCHEMA_VERSION}


class SessionPersistence:
    SCHEMA_VERSION = SCHEMA_VERSION
    SESSION_ID_PATTERN = SESSION_ID_PATTERN

    def __init__(self, base_directory=None, *, storage_root=None, retention_days=None):
        paths = StoragePaths(storage_root) if base_directory is None or storage_root is not None else None
        self.base_directory = Path(base_directory) if base_directory is not None else paths.sessions
        self._root = paths.root if paths else self.base_directory
        # Reserved for a future explicit retention operation; never prunes on I/O.
        self.retention_days = None if retention_days is None else nonnegative_int(retention_days)

    def _validate_summary(self, data):
        return validate_session(data)

    def _repository(self, session_id):
        validate_session_id(session_id)

        def validate(data):
            value = self._validate_summary(data)
            if value["session_id"] != session_id:
                raise InvalidDocument("Session identifier does not match its file.")
            return value

        return JsonRepository(self.base_directory / f"{session_id}.json", self._root, validate)

    def save(self, summary):
        session_id = object_data(summary).get("session_id")
        store = self._repository(session_id)
        store.save(summary)
        return store.path

    def load(self, session_id):
        data, _ = self._repository(session_id).load()
        return data

    def _assert_context(self, owner, directory):
        paths = StoragePaths(self._root)
        expected = paths.profile_root(owner) if owner else paths.unassigned
        if directory != expected or self.base_directory != expected / "sessions":
            raise InvalidDocument("Session context mismatch.")

    def closed_ids(self, owner, directory):
        self._assert_context(owner, directory)
        return self.list_session_ids()

    def read_closed(self, session_id, owner, directory):
        self._assert_context(owner, directory)
        data = self._repository(session_id).read_source()
        if data is not None and data.get("profile_id") != (str(owner) if owner else None):
            raise InvalidDocument("Session owner mismatch.")
        return data

    def list_session_ids(self):
        return [
            path.stem for path in self._repository("listing").list_documents()
            if SESSION_ID_PATTERN.fullmatch(path.stem)
            and not PureWindowsPath(path.name).is_reserved()
        ]
