import os
from pathlib import Path
from uuid import UUID


class StoragePaths:
    def __init__(self, root=None):
        if root is None:
            local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            root = local / "ZeroUIAC"
        self.root = Path(root)
        if not self.root.is_absolute() or ".." in self.root.parts:
            raise ValueError("The storage root must be an absolute, normalized path.")

    @property
    def unassigned(self):
        return self.root / "unassigned"

    def profile_root(self, profile_id):
        if not isinstance(profile_id, UUID):
            raise ValueError("A profile storage key must be a UUID.")
        return self.root / "profiles" / str(profile_id)

    @property
    def calibration(self):
        return self.unassigned / "config" / "user_calibration.json"

    @property
    def learning(self):
        return self.unassigned / "adaptation" / "q_learning.json"

    @property
    def sessions(self):
        return self.unassigned / "sessions"

    def legacy_state_requires_import(self, legacy_root):
        """Prevent a fresh calibration or Q state over an unimported legacy install."""
        legacy = Path(legacy_root)
        return any(
            (legacy / old).is_file()
            and not new.exists()
            and not new.with_name(new.name + ".bak").exists()
            for old, new in (
                ("config/user_calibration.json", self.calibration),
                ("data/adaptation/q_learning.json", self.learning),
            )
        )
