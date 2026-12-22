from contextlib import contextmanager
from threading import get_ident

from application.profiles.runtime_marker import RuntimeMarker, armed_marker, validate_marker
from infrastructure.persistence.json_repository import JsonRepository, StorageConflict
from infrastructure.persistence.storage_paths import StoragePaths


class ProfileRuntimeBlocked(StorageConflict):
    pass


class ProfileLifecycle:
    """Serialize profile changes with a running motor, including across processes."""

    def __init__(self, storage_root=None):
        root = StoragePaths(storage_root).root
        self._context_lease = JsonRepository(root / "profiles" / "execution-context-lease", root, validate_marker)
        self._lease = JsonRepository(root / "profiles" / "motor-lease", root, validate_marker)
        self._marker = RuntimeMarker(root / "profiles" / "motor-state.json", root, validate_marker)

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

            owner = get_ident()
            active = True

            def mark(*, release_pending):
                nonlocal revision
                if not active or get_ident() != owner or type(release_pending) is not bool:
                    raise ProfileRuntimeBlocked("Invalid or expired marker writer.")
                state = (armed_marker(self._marker.root) if release_pending else
                         {"schema_version": 1, "release_pending": False})
                revision = self._marker.save(state, expected=revision)

            try:
                yield mark
            finally:
                active = False

    def prepare_incident(self, revision):
        """Record a request only. Both pre- and post-states are blocked."""
        with self._context_lease.exclusive(wait=False, existing_only=True), \
                self._lease.exclusive(wait=False, existing_only=True):
            self._marker._prepare_blocked(revision)

    def _ensure_safe(self):
        # Reject a pending primary before even opening a marker lock.
        observed = self._marker.read_source()
        if observed is None and self._marker.backup.exists():
            raise ProfileRuntimeBlocked("The motor safety marker is missing.")
        if observed is not None and observed["release_pending"]:
            raise ProfileRuntimeBlocked("Physical release from the previous run is unconfirmed.")
        state, revision = self._marker.load()
        if state != observed or (state is not None and state["release_pending"]):
            raise ProfileRuntimeBlocked("Physical release from the previous run is unconfirmed.")
        return revision

    @staticmethod
    def require_certain_selection(registry):
        if registry.recovery_id is not None:
            raise ProfileRuntimeBlocked(
                "Catálogo recuperado de un respaldo. Confirme la selección de perfil o la ausencia "
                "de selección. Para una sola ejecución histórica use --unassigned."
            )
