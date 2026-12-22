"""Explicit, one-shot preparation of a prospective incident. No unlocking."""
import argparse
from pathlib import Path

from application.profiles.profile_lifecycle import ProfileLifecycle
from infrastructure.persistence.json_repository import StorageError


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--record-blocked-revision", required=True, metavar="SHA256")
    args = parser.parse_args(argv)
    try:
        ProfileLifecycle(args.root).prepare_incident(args.record_blocked_revision)
    except (StorageError, OSError, ValueError, RecursionError, KeyboardInterrupt):
        print("Preparación no confirmada. Conservar el bloqueo y volver a inspeccionar.")
        return 2
    print("Preparación registrada. La recuperación sigue deshabilitada. No iniciar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
