from contextlib import contextmanager

from infrastructure.persistence.json_repository import InvalidDocument, JsonRepository, StorageConflict
from infrastructure.persistence.schema import version
from infrastructure.persistence.storage_paths import StoragePaths


class ProfileRuntimeBlocked(StorageConflict):
    pass


def _validate_runtime_state(data):
    version(data, 1)
    if data.keys() != {"schema_version", "release_pending"} or type(data["release_pending"]) is not bool:
        raise InvalidDocument("Invalid engine safety marker.")
    return data


class ProfileLifecycle:
    """Serialize profile changes with a running motor, including across processes."""

    def __init__(self, storage_root=None):
        root = StoragePaths(storage_root).root
        self._context_lease = JsonRepository(root / "profiles" / "execution-context-lease", root, _validate_runtime_state)
        self._lease = JsonRepository(root / "profiles" / "motor-lease", root, _validate_runtime_state)
        self._marker = JsonRepository(root / "profiles" / "motor-state.json", root, _validate_runtime_state)

    @contextmanager
    def exclusive_context(self):
        """Exclude independent administrative and engine entry points."""
        with self._context_lease.exclusive(wait=False):
            yield

    @contextmanager
    def stopped(self):
        with self._lease.exclusive(wait=False):
            self._ensure_safe()
            yield

    @contextmanager
    def motor(self):
        with self._lease.exclusive(wait=False):
            revision = self._ensure_safe()

            def mark(*, release_pending):
                nonlocal revision
                revision = self._marker.save(
                    {"schema_version": 1, "release_pending": release_pending}, expected=revision,
                )

            yield mark

    def _ensure_safe(self):
        # Reading a backup could hide a crash marker behind a previous clean exit.
        # Only an intact primary can authorize a transition.
        state = self._marker.read_source()
        if state is None and self._marker.backup.exists():
            raise ProfileRuntimeBlocked("The motor safety marker is missing.")
        if state is not None and state["release_pending"]:
            raise ProfileRuntimeBlocked("Physical release from the previous run is unconfirmed.")
        # The primary was checked under the shared lease; acquire its save revision.
        _, revision = self._marker.load()
        return revision

    @staticmethod
    def require_certain_selection(registry):
        if registry.recovery_id is not None:
            raise ProfileRuntimeBlocked(
                "Catálogo recuperado de un respaldo. Confirme la selección de perfil o la ausencia "
                "de selección. Para una sola ejecución histórica use --unassigned."
            )
