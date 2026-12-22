"""Strict primary and prospective incident records. No recovery grant."""
import ctypes
import hashlib
import os
import re
from uuid import uuid4

from infrastructure.persistence.json_repository import (
    InvalidDocument, JsonRepository, StorageConflict, decode, encode,
)
from infrastructure.persistence.schema import object_data, version


def uptime_sample():
    """Diagnostic hints only. Neither clock attests a full Windows restart."""
    if os.name != "nt":
        return None
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        tick = kernel.GetTickCount64
        tick.argtypes, tick.restype = [], ctypes.c_ulonglong
        awake = ctypes.c_ulonglong()
        query = kernel.QueryUnbiasedInterruptTime
        query.argtypes, query.restype = [ctypes.POINTER(ctypes.c_ulonglong)], ctypes.c_int
        if query(ctypes.byref(awake)):
            return {"uptime_ms": tick(), "awake_ms": awake.value // 10000}
    except (AttributeError, OSError):
        pass
    return None


def storage_identity(root):
    stat = root.stat()
    if not stat.st_ino:
        return None
    return hashlib.sha256(f"{stat.st_dev}:{stat.st_ino}".encode("ascii")).hexdigest()


def _sample(value):
    return value is None or (
        type(value) is dict and value.keys() == {"uptime_ms", "awake_ms"}
        and all(type(n) is int and 0 <= n < 2**64 for n in value.values())
    )


def clock_observation(state):
    """Compare diagnostic clocks only; never give a positive reboot verdict."""
    audit = state["audit"]
    earlier = audit["sample"] if audit else state["armed"]
    now = uptime_sample()
    if not earlier or not now:
        return "Sin muestras comparables."
    if any(now[key] < earlier[key] for key in earlier):
        return "Discontinuidad de reloj. No acredita reinicio completo."
    return "Sin discontinuidad observable. Arranque indeterminado."


def _hex(value, length):
    return type(value) is str and len(value) == length and re.fullmatch("[0-9a-f]+", value)


def validate_marker(data):
    object_data(data)
    if data.get("schema_version") == 1:
        version(data, 1)
        if data.keys() == {"schema_version", "release_pending"} and type(data["release_pending"]) is bool:
            return data
        raise InvalidDocument("Invalid historical marker.")
    version(data, 2)
    if (data.keys() != {"schema_version", "release_pending", "incident", "storage", "armed", "audit"}
            or data["release_pending"] is not True or not _hex(data["incident"], 32)
            or not (data["storage"] is None or _hex(data["storage"], 64))
            or not _sample(data["armed"])):
        raise InvalidDocument("Invalid incident.")
    audit = data["audit"]
    if audit is not None:
        if (type(audit) is not dict or audit.keys() != {"event", "revision", "sample"}
                or audit["event"] != "prepared_blocked" or not _hex(audit["revision"], 64)
                or not _sample(audit["sample"])):
            raise InvalidDocument("Invalid incident audit.")
        original = encode(dict(data, audit=None))
        if hashlib.sha256(original).hexdigest() != audit["revision"]:
            raise InvalidDocument("Incident audit does not match.")
    return data


def armed_marker(root):
    return {"schema_version": 2, "release_pending": True, "incident": uuid4().hex,
            "storage": storage_identity(root), "armed": uptime_sample(), "audit": None}


class RuntimeMarker(JsonRepository):
    """Never recover a motor marker from a backup, even inside save()."""

    def _current(self):
        raw = self._read(self.path)
        if raw is None:
            self._check(self.backup)
            if self.backup.exists():
                raise StorageConflict("Missing primary marker.")
            return None, None
        return self.validate(decode(raw)), raw

    def _prepare_blocked(self, revision):
        # Caller holds both lifecycle leases. Never rotate the original backup.
        with self.exclusive(wait=False, existing_only=True):
            state, raw = self._current()
            if (state is None or state["schema_version"] != 2 or state["audit"] is not None
                    or not state["storage"] or state["storage"] != storage_identity(self.root)
                    or raw != encode(state) or hashlib.sha256(raw).hexdigest() != revision):
                raise StorageConflict("Ineligible incident or changed revision.")
            audit = {"event": "prepared_blocked", "revision": revision, "sample": uptime_sample()}
            updated = encode(self.validate(dict(state, audit=audit)))
            if self._read(self.path) != raw:
                raise StorageConflict("Marker changed during preparation.")
            self._replace(self.path, updated)
            if self._read(self.path) != updated:
                raise StorageConflict("Unconfirmed audit publication.")
