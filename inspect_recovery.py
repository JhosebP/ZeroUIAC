"""Local inspection only. Never start services or publish a recovery decision."""
import argparse
import hashlib
from contextlib import ExitStack
from pathlib import Path

from application.profiles.profile_lifecycle import ProfileLifecycle
from application.profiles.runtime_marker import clock_observation
from infrastructure.persistence.json_repository import StorageBusy, StorageError, decode


def inspect(root):
    lifecycle = ProfileLifecycle(root)
    marker = lifecycle._marker
    with ExitStack() as stack:
        locked = True
        for lease in (lifecycle._context_lease, lifecycle._lease):
            lock = lease.path.with_name(lease.path.name + ".lock")
            lease._check(lock)
            try:
                lock.lstat()
            except FileNotFoundError:
                locked = False
                break
            stack.enter_context(lease.exclusive(wait=False, existing_only=True))

        print("Ambas exclusiones adquiridas para inspección." if locked else
              "Faltan exclusiones existentes. Lectura orientativa sin garantía de exclusión.")
        # load() may restore a backup. Inspect only the strict primary bytes.
        raw = marker._read(marker.path)
        if raw is None:
            marker._check(marker.backup)
            if marker.backup.exists():
                print("Falta el primario y existe respaldo. No se restauró.")
            else:
                print("Marcador ausente.")
            return 2
        state = marker.validate(decode(raw))
        if marker._read(marker.path) != raw:
            print("Cambió la revisión durante la lectura.")
            return 2
        if locked and state["schema_version"] == 2:
            print(clock_observation(state))
            print("Revisión prospectiva:", hashlib.sha256(raw).hexdigest())
            if state["audit"] is not None:
                print("Preparación registrada. Bloqueo conservado.")
        if state["release_pending"]:
            print("Marcador activo. Reinicio posterior al incidente sin acreditar.")
            return 2
        print("Marcador válido e inactivo. Esto no certifica disponibilidad.")
        return 0 if locked else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspección local de solo lectura.", allow_abbrev=False)
    parser.add_argument("--root", required=True, type=Path, help="Directorio absoluto ZeroUIAC")
    args = parser.parse_args(argv)
    print("Recuperación deshabilitada. No se verifican procesos, recursos ni declaraciones del responsable.")
    try:
        return inspect(args.root)
    except StorageBusy:
        print("Exclusión ocupada. No continuar.")
    except (StorageError, ValueError, OSError, RecursionError):
        print("Marcador, ruta o almacenamiento inválido o inaccesible.")
    except KeyboardInterrupt:
        print("Inspección interrumpida.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
