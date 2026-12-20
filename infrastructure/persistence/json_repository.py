"""Atomic, version-aware JSON storage for cooperating local processes."""

import hashlib
import json
import logging
import os
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
import stat
import tempfile
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


logger = logging.getLogger(__name__)


class StorageError(ValueError):
    """A storage operation could not be completed safely."""


class InvalidDocument(StorageError):
    pass


class UnsupportedVersion(StorageError):
    pass


class StorageConflict(StorageError):
    pass


class StorageBusy(StorageConflict):
    pass


class StorageIOError(StorageError):
    pass


class UnsafePath(StorageError):
    pass


def _unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise InvalidDocument("Duplicate JSON object key.")
        result[name] = value
    return result


def encode(value):
    try:
        return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
                + "\n").encode("utf-8")
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise InvalidDocument("Document contains unsupported JSON data.") from None


def decode(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, ValueError, RecursionError):
        raise InvalidDocument("Invalid or ambiguous JSON.") from None
    encode(value)  # Also checks non-finite numbers nested in optional fields.
    return value


def _token(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


class JsonRepository:
    def __init__(self, path, root, validate):
        self.path = Path(path)
        self.root = Path(root)
        self.validate = validate
        if not self.root.is_absolute() or not self.path.is_absolute():
            raise UnsafePath("Storage paths must be absolute.")
        self._inside(self.path)

    def _inside(self, path):
        if not path.is_relative_to(self.root) or ".." in path.parts:
            raise UnsafePath("Storage path escapes its configured root.")
        for part in path.relative_to(self.root).parts:
            if ":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved():
                raise UnsafePath("Invalid file name in storage path.")

    def _check(self, path):
        self._inside(path)
        if self.root.resolve() != self.root:
            raise UnsafePath("Storage root must not traverse a link.")
        current = self.root
        self._check_node(current)
        for part in path.relative_to(self.root).parts:
            current = current / part
            self._check_node(current)

    @staticmethod
    def _check_node(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400
                or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)):
            raise UnsafePath("Storage does not follow links or reparse points.")

    @staticmethod
    def _check_regular(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode):
            raise UnsafePath("Storage reads require a regular file.")

    @property
    def backup(self):
        return self.path.with_name(self.path.name + ".bak")

    @contextmanager
    def exclusive(self, *, wait=True, existing_only=False):
        lock = self.path.with_name(self.path.name + ".lock")
        try:
            self._check(self.path)
            if not existing_only:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self._check(lock)
            if existing_only:
                self._check_regular(lock)
            # Keep the lock file: unlinking it would split the lock domain.
            with lock.open("rb" if existing_only else "a+b") as handle:
                if os.name == "nt":
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            handle.seek(0)
                            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError as error:
                            if not wait and error.errno in (13, 36):
                                raise StorageBusy("Another process holds the storage lease.") from None
                            if error.errno not in (13, 36) or time.monotonic() >= deadline:
                                raise
                            time.sleep(0.025)
                else:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise StorageBusy("Another process holds the storage lease.") from None
                # Closing releases the OS lock, including on exceptions.
                yield
        except OSError:
            raise StorageIOError("Could not access or lock the JSON storage.") from None

    def read_source(self):
        """Read a legacy source without creating directories, locks or backups."""
        try:
            raw = self._read(self.path)
            return None if raw is None else self.validate(decode(raw))
        except OSError:
            raise StorageIOError("Could not read a legacy JSON document.") from None

    def list_documents(self):
        """Enumerate primary JSON names in this repository's directory."""
        try:
            self._check(self.path.parent)
            try:
                directory = os.scandir(self.path.parent)
            except FileNotFoundError:
                return []
            # Once opened, an interrupted traversal or close is not an empty archive.
            with directory as entries:
                return sorted(self.path.parent / entry.name for entry in entries
                              if entry.name.lower().endswith(".json")
                              and entry.is_file(follow_symlinks=False))
        except OSError:
            raise StorageIOError("Could not list JSON storage.") from None

    def _read(self, path):
        self._check(path)
        self._check_regular(path)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def _replace(self, path, raw):
        self._check(path)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=path.parent, prefix=".zeroui-", suffix=".tmp", delete=False
            ) as file:
                temp = Path(file.name)
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            self._publish(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def _publish(self, temp, path):
        os.replace(temp, path)

    def _isolate(self, path, raw):
        archive = path.with_name(f"{path.name}.{_token(raw)}.corrupt")
        if self._read(archive) != raw:
            self._replace(archive, raw)

    def _prepare_recovery(self, value, raw):
        """Prepare the validated backup under the lock, before atomic publication."""
        return value, raw

    def _current(self):
        raw = self._read(self.path)
        if raw is not None:
            try:
                return self.validate(decode(raw)), raw
            except InvalidDocument:
                self._isolate(self.path, raw)

        previous = self._read(self.backup)
        if previous is not None:
            try:
                value = self.validate(decode(previous))
            except InvalidDocument:
                self._isolate(self.backup, previous)
                raise InvalidDocument("JSON backup is invalid; originals were preserved.") from None
            value, previous = self._prepare_recovery(value, previous)
            self._replace(self.path, previous)
            logger.warning("Recovered a JSON document from its validated backup.")
            return value, previous
        if raw is not None:
            raise InvalidDocument("Invalid JSON without a usable backup; original preserved.")
        return None, None

    def load(self):
        with self.exclusive():
            value, raw = self._current()
            return value, _token(raw)

    def import_document(self, value):
        value = self.validate(value)
        raw = encode(value)
        with self.exclusive():
            current, previous = self._current()
            if previous is not None:
                if current == value:
                    return "unchanged"
                raise StorageConflict("Destination already contains different data.")
            self._replace(self.path, raw)
            return "imported"

    def save(self, value, *, expected=None):
        value = self.validate(value)
        raw = encode(value)
        with self.exclusive():
            current, previous = self._current()
            if _token(previous) != expected:
                if current == value:
                    return _token(previous)
                raise StorageConflict("JSON changed since it was read; reload before saving.")
            if previous == raw:
                return expected
            if previous is not None:
                old_backup = self._read(self.backup)
                if old_backup is not None:
                    try:
                        self.validate(decode(old_backup))
                    except InvalidDocument:
                        self._isolate(self.backup, old_backup)
                self._replace(self.backup, previous)
            self._replace(self.path, raw)
            return _token(raw)
