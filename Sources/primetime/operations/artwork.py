"""Port of `Operations/Artwork.swift`.

Managed artwork mutations share the backup lock. Delete only a safe, unreferenced file, after its database reference
has changed successfully.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Callable

from primetime.database.sqlite import Database


class Artwork:
    @staticmethod
    def replace(data: bytes, prefix: str, ext: str, folder: str, directory: str, db: Database,
                current: Callable[[], str | None], save: Callable[[str], None]) -> None:
        """Caller holds `db.with_lock`, rechecks that the owner exists, and validates type/size."""
        base = os.path.join(directory, folder)
        os.makedirs(base, exist_ok=True)
        file = f"{prefix}-{str(uuid.uuid4()).lower()}.{ext}"
        previous = current()
        path = os.path.join(base, file)
        # Swift `Data.write(to:options: .atomic)`: a temporary file renamed into place.
        temporary = os.path.join(base, f".{file}.tmp-{uuid.uuid4().hex}")
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
            os.replace(temporary, path)
        except BaseException:
            _remove_quietly(temporary)
            raise
        try:
            save(file)
        except BaseException:
            _remove_quietly(path)
            raise
        Artwork.remove(previous, folder, directory, db)

    @staticmethod
    def remove(file: str | None, folder: str, directory: str, db: Database) -> None:
        from primetime.operations.backup import Backups
        if file is None or not Backups.valid_path(f"{folder}/{file}"):
            return
        if folder not in ("logos", "images"):
            return
        reference = "channels WHERE logo_file" if folder == "logos" else "collections WHERE image_file"
        if db.query(f"SELECT id FROM {reference} = ? LIMIT 1", file):
            return
        base = os.path.join(directory, folder)
        if os.path.islink(base):
            return
        # Cleanup is best effort; a filesystem failure must not turn a successful mutation into a failed API
        # response. An existing backup already holds its own copy of the bytes.
        _remove_quietly(os.path.join(base, file))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
