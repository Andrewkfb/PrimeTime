"""Port of `Providers/CredentialStore.swift`: Jellyfin credentials entered in the web admin.

They live in `credentials.json` in the config directory (mode 0600, replaced atomically), never in SQLite and never
in backups. The file format is Swift's `JSONEncoder()` output, so files written by either server load in the other.
"""
from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.configuration import ConfigurationError

if TYPE_CHECKING:
    from primetime.configuration import JellyfinConfiguration

_SAVE_FAILED = "Cannot save the Jellyfin credentials."


@dataclass
class PersonalAccount:
    """Swift `SavedCredentials.PersonalAccount`. A None `user_id` explicitly disables personal data; an absent
    selection in files from earlier versions inherits the old user ID."""

    user_id: str | None = swiftjson.json_field("userID", default=None)
    name: str | None = None

    @classmethod
    def from_json(cls, value: Any) -> PersonalAccount:
        if type(value) is not dict:
            raise swiftjson.DecodeError.type_mismatch("Dictionary<String, Any>")
        return cls(user_id=_optional_string(value, "userID"), name=_optional_string(value, "name"))


@dataclass
class SavedCredentials:
    """Swift `SavedCredentials`. Encodes `url`, `apiKey` and `personalAccount`; decoding also reads the legacy
    `userID`/`viewerName` keys, which become the personal account when none is saved and are remembered (not
    written back) as the previous user ID."""

    url: str
    api_key: str
    personal_account: PersonalAccount | None = None
    previous_user_id: str | None = field(default=None, repr=False)

    def to_json(self) -> dict[str, Any]:
        result: dict[str, Any] = {"url": self.url, "apiKey": self.api_key}
        if self.personal_account is not None:
            result["personalAccount"] = self.personal_account
        return result

    @classmethod
    def from_json(cls, value: Any) -> SavedCredentials:
        if type(value) is not dict:
            raise swiftjson.DecodeError.type_mismatch("Dictionary<String, Any>")
        url = _required_string(value, "url")
        api_key = _required_string(value, "apiKey")
        account_value = value.get("personalAccount")
        personal_account = None if account_value is None else PersonalAccount.from_json(account_value)
        previous_user_id = _optional_string(value, "userID")
        if personal_account is None and previous_user_id is not None:
            personal_account = PersonalAccount(user_id=previous_user_id, name=_optional_string(value, "viewerName"))
        return cls(url=url, api_key=api_key, personal_account=personal_account, previous_user_id=previous_user_id)

    def configuration(self) -> JellyfinConfiguration:
        from primetime.configuration import JellyfinConfiguration
        return JellyfinConfiguration(self.url, self.api_key, personal_account=self.personal_account,
                                     previous_user_id=self.previous_user_id)

    def __repr__(self) -> str:  # Never show the API key.
        return f"SavedCredentials(personal_account={self.personal_account!r})"


def _required_string(value: dict[str, Any], key: str) -> str:
    if key not in value:
        raise swiftjson.DecodeError.key_not_found(key)
    return _string(value[key], key)


def _optional_string(value: dict[str, Any], key: str) -> str | None:
    item = value.get(key)
    return None if item is None else _string(item, key)


def _string(item: Any, key: str) -> str:
    try:
        return swiftjson.decode(str, item)
    except swiftjson.DecodeError as error:
        error.path.insert(0, key)
        raise


class CredentialStore:
    """Reads and writes `credentials.json`. All access is serialized, so a read-modify-write through `update`
    cannot interleave with another one in this process."""

    file_name = "credentials.json"
    max_bytes = 64 * 1024

    def __init__(self, directory: str):
        self.directory = directory
        self.path = os.path.join(directory, self.file_name)
        self._lock = threading.Lock()

    def load(self) -> SavedCredentials | None:
        """The saved credentials, or None when the file is missing, unreadable or not valid. Never raises and
        never reports file contents."""
        with self._lock:
            return self._read()

    def save(self, credentials: SavedCredentials) -> None:
        with self._lock:
            self._persist(credentials)

    def clear(self) -> None:
        """Removes the file. A missing file is fine."""
        with self._lock:
            self._remove()

    def update(self, change: Callable[[SavedCredentials | None], SavedCredentials | None]) -> None:
        """Reads the current value, lets `change` produce the new one (None removes the file) and stores it."""
        with self._lock:
            following = change(self._read())
            if following is not None:
                self._persist(following)
            else:
                self._remove()

    # Private (lock held)

    def _remove(self) -> None:
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    def _read(self) -> SavedCredentials | None:
        try:
            with open(self.path, "rb") as handle:
                data = handle.read(self.max_bytes + 1)
        except OSError:
            return None
        if len(data) > self.max_bytes:
            return None
        try:
            credentials = SavedCredentials.from_json(swiftjson.loads(data))
        except swiftjson.DecodeError:
            return None
        if not credentials.url or not credentials.api_key:
            return None
        return credentials

    def _persist(self, credentials: SavedCredentials) -> None:
        os.makedirs(self.directory, exist_ok=True)
        data = swiftjson.encode_bytes(credentials)
        temp = os.path.join(self.directory, f".credentials-{str(uuid.uuid4()).upper()}.tmp")
        # Exclusive create with the final mode, so the secret is never readable by anyone else.
        try:
            descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            raise ConfigurationError(_SAVE_FAILED) from None
        try:
            os.fchmod(descriptor, 0o600)
            view = memoryview(data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
            os.fsync(descriptor)
        except OSError:
            os.close(descriptor)
            _unlink(temp)
            raise ConfigurationError(_SAVE_FAILED) from None
        os.close(descriptor)
        try:
            os.rename(temp, self.path)
        except OSError:
            _unlink(temp)
            raise ConfigurationError(_SAVE_FAILED) from None


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
