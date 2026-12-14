from pathlib import Path
from threading import RLock

from domain.models.calibration_profile import CalibrationProfile
from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository
from infrastructure.persistence.schema import nonnegative_int, number, version
from infrastructure.persistence.storage_paths import StoragePaths


SCHEMA_VERSION = 1


def validate_calibration(data):
    version(data, SCHEMA_VERSION, unversioned=True)
    defaults = CalibrationProfile().to_dict()
    fields = {key: value for key, value in data.items() if key != "schema_version"}
    if fields.keys() - defaults.keys():
        raise InvalidDocument("Unknown calibration field.")
    if "schema_version" in data and fields.keys() != defaults.keys():
        raise InvalidDocument("Versioned calibration is missing fields.")
    fields = {**defaults, **fields}
    for key, default in defaults.items():
        value = fields[key]
        if type(default) is float:
            number(value)
        elif key == "microphone_sample_rate":
            if nonnegative_int(value) == 0:
                raise InvalidDocument("Microphone sample rate must be positive.")
        elif key == "selected_limb" and value not in ("izquierda", "derecha"):
            raise InvalidDocument("Invalid calibration laterality.")
        elif key == "is_calibrated" and type(value) is not bool:
            raise InvalidDocument("Expected a boolean calibration status.")
    for axis in ("yaw", "pitch"):
        if fields[f"cervical_{axis}_min"] > fields[f"cervical_{axis}_max"]:
            raise InvalidDocument("Invalid cervical range.")
    return {"schema_version": SCHEMA_VERSION, **fields}


class ConfigurationRepository:
    def __init__(self, file_path=None, *, storage_root=None):
        paths = StoragePaths(storage_root) if file_path is None or storage_root is not None else None
        self.file_path = Path(file_path) if file_path is not None else paths.calibration
        self._store = JsonRepository(
            self.file_path, paths.root if paths else self.file_path.parent,
            validate_calibration,
        )
        self._revision = None
        self._lock = RLock()

    def save(self, profile):
        with self._lock:
            self._revision = self._store.save(
                {"schema_version": SCHEMA_VERSION, **profile.to_dict()},
                expected=self._revision,
            )

    def load(self):
        with self._lock:
            data, self._revision = self._store.load()
            if data is None:
                return CalibrationProfile()
            return CalibrationProfile.from_dict({
                key: value for key, value in data.items() if key != "schema_version"
            })
