"""Port of `Operations/Backup.swift`: the config lock, backup export and offline restore.

Archives are interchangeable with the Swift server's: `JSONEncoder` with `.sortedKeys`, file data as base64,
`formatVersion` 1. The Python server cannot upgrade a database, so restoring an archive below schema 12 fails with
the older-schema message.
"""
from __future__ import annotations

import fcntl
import os
import shutil
import stat
import uuid
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.configuration import ConfigurationError
from primetime.database.migrations import MIGRATIONS, OLDER_SCHEMA_MESSAGE
from primetime.database.sqlite import Database
from primetime.util import iso_now
from primetime.web import Response

if TYPE_CHECKING:
    from primetime.web import Request, RouterGroup


class ConfigLock:
    """Held for the server's lifetime and for offline restore (`flock` on `.server.lock`). Never unlink the lock
    file. Released by `release()` or when the object is garbage collected."""

    def __init__(self, directory: str):
        os.makedirs(directory, exist_ok=True)
        try:
            self._descriptor: int | None = os.open(os.path.join(directory, ".server.lock"), os.O_CREAT | os.O_RDWR,
                                                   0o600)
        except OSError:
            raise ConfigurationError("Cannot open the config lock.") from None
        try:
            fcntl.flock(self._descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self._descriptor)
            self._descriptor = None
            raise ConfigurationError(
                "PrimeTime is running against this config directory. Stop it before restoring.") from None

    def release(self) -> None:
        if self._descriptor is not None:
            try:
                fcntl.flock(self._descriptor, fcntl.LOCK_UN)
            finally:
                os.close(self._descriptor)
                self._descriptor = None

    def __del__(self) -> None:
        try:
            self.release()
        except (OSError, AttributeError):
            pass


def checksum(data: bytes) -> str:
    """CRC-32 as 8 lowercase hex digits. Checks accidental corruption, not authenticity: backups are private,
    unencrypted state."""
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"


@dataclass
class BackupFile:
    """Swift `BackupArchive.File`."""

    path: str
    bytes: int
    crc32: str
    data: bytes

    @classmethod
    def of(cls, path: str, data: bytes) -> BackupFile:
        return cls(path=path, bytes=len(data), crc32=checksum(data), data=data)


@dataclass
class BackupArchive:
    """Swift `BackupArchive`. Every key is required when decoding, `formatVersion` included."""

    schemaVersion: int
    createdAt: str
    files: list[BackupFile]
    formatVersion: int = swiftjson.json_field(required=True, default=1)

    def to_json(self) -> dict[str, Any]:
        return {"formatVersion": self.formatVersion, "schemaVersion": self.schemaVersion,
                "createdAt": self.createdAt, "files": self.files}


@dataclass
class _Recovery:
    previous: str
    existed: list[str]


class Backups:
    """Swift `Backups`."""

    max_bytes = 64 * 1024 * 1024
    state_names = ["primetime.sqlite", "primetime.sqlite-wal", "primetime.sqlite-shm", "logos", "images"]

    _REFERENCES = ("SELECT 'logos/' || logo_file AS path FROM channels WHERE logo_file IS NOT NULL UNION "
                   "SELECT 'images/' || image_file AS path FROM collections WHERE image_file IS NOT NULL")

    @staticmethod
    def valid_path(path: str) -> bool:
        if path == "primetime.sqlite":
            return True
        parts = path.split("/")
        allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_."
        return (len(parts) == 2 and parts[0] in ("logos", "images") and parts[1] != ""
                and parts[1] not in (".", "..") and all(ch in allowed for ch in parts[1]))

    @classmethod
    def export(cls, db: Database, directory: str) -> bytes:
        """The backup archive (JSON bytes) for the database and the artwork it references."""
        def build() -> bytes:
            temp = os.path.join(directory, f".primetime-backup-{str(uuid.uuid4()).upper()}.sqlite")
            try:
                db.snapshot(temp)
                if os.stat(temp).st_size > cls.max_bytes:
                    raise ConfigurationError("Backup exceeds 64 MB.")
                with open(temp, "rb") as handle:
                    files = [BackupFile.of("primetime.sqlite", handle.read())]
            finally:
                try:
                    os.remove(temp)
                except OSError:
                    pass
            total = files[0].bytes
            # Only referenced artwork; credentials, logs, other backups and provider media are excluded.
            for row in db.query(cls._REFERENCES):
                path = row.string("path")
                if path is None or not cls.valid_path(path):
                    raise ConfigurationError("Invalid artwork path.")
                file_path = os.path.join(directory, path)
                if stat.S_ISLNK(os.lstat(os.path.dirname(file_path)).st_mode):
                    raise ConfigurationError("Artwork directories must not be symbolic links.")
                info = os.lstat(file_path)
                if not stat.S_ISREG(info.st_mode) or total + info.st_size > cls.max_bytes:
                    raise ConfigurationError("Backup artwork is unavailable or the backup exceeds 64 MB.")
                with open(file_path, "rb") as handle:
                    data = handle.read()
                total += len(data)
                files.append(BackupFile.of(path, data))
            if total > cls.max_bytes:
                raise ConfigurationError("Backup exceeds 64 MB.")
            archive = BackupArchive(schemaVersion=db.schema_version, createdAt=iso_now(), files=files)
            return swiftjson.encode_bytes(archive, sorted_keys=True)
        return db.with_lock(build)

    @classmethod
    def recover_interrupted_restore(cls, directory: str) -> None:
        """A crash during replacement is rolled back before opening SQLite at the next startup."""
        marker = os.path.join(directory, ".restore-in-progress.json")
        if not os.path.exists(marker):
            return
        with open(marker, "rb") as handle:
            record = swiftjson.decode(_Recovery, swiftjson.loads(handle.read()))
        if (not record.previous.startswith("restore-previous-") or "/" in record.previous
                or not all(name in cls.state_names for name in record.existed)):
            raise ConfigurationError("Invalid restore recovery record.")
        for name in cls.state_names:
            old = os.path.join(directory, record.previous, name)
            target = os.path.join(directory, name)
            if os.path.exists(old):
                if os.path.exists(target):
                    _remove(target)
                os.rename(old, target)
            elif name not in record.existed and os.path.exists(target):
                _remove(target)
        os.remove(marker)

    @classmethod
    def restore(cls, data: bytes, directory: str) -> str:
        """Replaces the config directory's state with the archive's and returns where the previous state was kept.
        The caller must hold `ConfigLock`; staging and rollback stay on the config filesystem."""
        if len(data) > cls.max_bytes * 2:
            raise ConfigurationError("Backup archive is too large.")
        archive = swiftjson.decode(BackupArchive, swiftjson.loads(data))
        paths = [file.path for file in archive.files]
        if (archive.formatVersion != 1 or not 1 <= archive.schemaVersion <= len(MIGRATIONS)
                or len(archive.files) > 10000 or paths.count("primetime.sqlite") != 1 or len(set(paths)) != len(paths)):
            raise ConfigurationError("Unsupported backup format/schema or duplicate files.")
        if archive.schemaVersion < len(MIGRATIONS):
            # The Swift server upgrades older archives while restoring; this server cannot.
            raise ConfigurationError(OLDER_SCHEMA_MESSAGE)
        total = 0
        for file in archive.files:
            total += len(file.data)
            if (not cls.valid_path(file.path) or file.bytes != len(file.data) or checksum(file.data) != file.crc32
                    or total > cls.max_bytes):
                raise ConfigurationError("Backup path, size or integrity check failed.")
        cls.recover_interrupted_restore(directory)
        stage = os.path.join(directory, f".restore-stage-{str(uuid.uuid4()).upper()}")
        os.mkdir(stage)
        try:
            for file in archive.files:
                target = os.path.join(stage, file.path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as handle:
                    handle.write(file.data)
            cls._validate_database(stage, archive)
            previous = f"restore-previous-{str(uuid.uuid4()).upper()}"
            rollback = os.path.join(directory, previous)
            os.mkdir(rollback)
            record = _Recovery(previous=previous,
                               existed=[name for name in cls.state_names if os.path.exists(os.path.join(directory, name))])
            marker = os.path.join(directory, ".restore-in-progress.json")
            _write_atomically(marker, swiftjson.encode_bytes(record))
            try:
                for name in record.existed:
                    os.rename(os.path.join(directory, name), os.path.join(rollback, name))
                for name in cls.state_names:
                    if os.path.exists(os.path.join(stage, name)):
                        os.rename(os.path.join(stage, name), os.path.join(directory, name))
                os.remove(marker)
            except BaseException:
                cls.recover_interrupted_restore(directory)
                raise
            return rollback
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    @classmethod
    def _validate_database(cls, stage: str, archive: BackupArchive) -> None:
        db = Database(os.path.join(stage, "primetime.sqlite"))
        try:
            integrity = db.query("PRAGMA integrity_check")
            if (db.schema_version != archive.schemaVersion
                    or not integrity or integrity[0].string("integrity_check") != "ok"
                    or db.query("PRAGMA foreign_key_check")):
                raise ConfigurationError("Backup database integrity check failed.")
            db.migrate()
            references = db.query(cls._REFERENCES)
            paths = {file.path for file in archive.files}
            if not all((row.string("path") or "") in paths for row in references):
                raise ConfigurationError("Backup is missing referenced artwork.")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            db.close()


def _remove(path: str) -> None:
    """FileManager.removeItem: files and links are unlinked, directories removed recursively."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _write_atomically(path: str, data: bytes) -> None:
    temp = f"{path}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
        os.rename(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def add_backup_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addBackupRoutes`: GET `system/backup` downloads the archive (uses `services.db` and
    `services.config_directory`)."""

    def backup(_: Request) -> Response:
        data = Backups.export(services.db, services.config_directory)
        return Response(200, [("Content-Type", "application/json"),
                              ("Content-Disposition", 'attachment; filename="primetime-backup.json"'),
                              ("Cache-Control", "no-store")], data)

    api.get("system/backup", backup)
