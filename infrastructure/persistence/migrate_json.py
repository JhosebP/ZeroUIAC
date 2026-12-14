"""Explicit migration of unassigned legacy data. Never called on startup."""

import argparse
from collections import Counter
import logging
from pathlib import Path

from infrastructure.persistence.configuration_repository import validate_calibration
from infrastructure.persistence.json_repository import (
    InvalidDocument, JsonRepository, StorageConflict, StorageError, UnsafePath,
)
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.q_learning_persistence import validate_learning
from modules.adaptation.session_persistence import SessionPersistence, validate_session_id


logger = logging.getLogger(__name__)


def migrate_legacy_storage(legacy_root, *, storage_root=None):
    legacy = Path(legacy_root)
    paths = StoragePaths(storage_root)
    if not legacy.is_absolute() or ".." in legacy.parts:
        raise UnsafePath("An explicit absolute legacy root is required.")
    source_root, target_root = legacy.resolve(), paths.root.resolve()
    if target_root.is_relative_to(source_root) or source_root.is_relative_to(target_root):
        raise UnsafePath("The source and destination must be separate directory trees.")

    results = Counter()

    def transfer(kind, source, destination):
        try:
            document = source.read_source()
            result = "missing" if document is None else destination.import_document(document)
        except StorageConflict:
            result = "conflict"
        except StorageError as error:
            result = type(error).__name__
        results[result] += 1
        logger.log(
            logging.INFO if result in ("imported", "unchanged", "missing") else logging.WARNING,
            "Legacy JSON migration (%s): %s.", kind, result,
        )

    for kind, origin, destination, validator in (
        ("calibration", "config/user_calibration.json", paths.calibration, validate_calibration),
        ("learning", "data/adaptation/q_learning.json", paths.learning, validate_learning),
    ):
        transfer(
            kind, JsonRepository(legacy / origin, legacy, validator),
            JsonRepository(destination, paths.root, validator),
        )

    legacy_sessions = SessionPersistence(legacy / "data" / "sessions", storage_root=legacy)
    sessions = SessionPersistence(storage_root=paths.root)
    try:
        entries = legacy_sessions._repository("listing").list_documents()
    except StorageError as error:
        results[type(error).__name__] += 1
        logger.warning("Legacy JSON migration (session listing): %s.", type(error).__name__)
        return dict(results)
    for entry in entries:
        session_id = entry.stem
        try:
            validate_session_id(session_id)
        except InvalidDocument:
            results["InvalidDocument"] += 1
            logger.warning("Legacy JSON migration (session): InvalidDocument.")
            continue
        transfer("session", legacy_sessions._repository(session_id), sessions._repository(session_id))
    return dict(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_root", type=Path)
    parser.add_argument("--storage-root", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        results = migrate_legacy_storage(args.legacy_root, storage_root=args.storage_root)
    except StorageError as error:
        logger.error("Legacy JSON migration rejected: %s", error)
        return 1
    print(dict(sorted(results.items())))
    return int(bool(results.keys() - {"imported", "missing", "unchanged"}))


if __name__ == "__main__":
    raise SystemExit(main())
