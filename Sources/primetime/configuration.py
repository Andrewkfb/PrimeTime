"""Port of `Configuration.swift`: server settings from the environment and saved Jellyfin credentials."""
from __future__ import annotations

import os
import unicodedata
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING

from primetime.operations.live_tv_adapter import LiveTVAdapter
from primetime.util import URLComponents, same_jellyfin_id, swift_int, trim_whitespace

if TYPE_CHECKING:
    from primetime.providers.credential_store import PersonalAccount


class ConfigurationError(Exception):
    """Swift `ConfigurationError`: a fixed, user-facing description that never contains secrets."""

    def __init__(self, description: str):
        super().__init__(description)
        self.description = description

    def __str__(self) -> str:
        return self.description


class JellyfinSource(StrEnum):
    """Where the Jellyfin connection came from. Environment variables always win over saved credentials."""

    environment = "environment"
    saved = "saved"
    none = "none"


class ServerConfiguration:
    """Swift `ServerConfiguration`.

    `load_saved_credentials` also reads `credentials.json` from the config directory when the environment has no
    Jellyfin settings. The server passes True; it is opt-in so tests never read a real config directory.
    """

    def __init__(self, environment: Mapping[str, str] | None = None, load_saved_credentials: bool = False):
        env = os.environ if environment is None else environment
        self.host: str = env.get("PRIMETIME_HOST", "127.0.0.1")
        port = swift_int(env.get("PRIMETIME_PORT", "8090"))
        if port is None or not 1 <= port <= 65535:
            raise ConfigurationError("PRIMETIME_PORT must be between 1 and 65535.")
        self.port: int = port
        socket_path = env.get("PRIMETIME_TUNER_SOCKET", "/run/primetime-tuner/source.sock")
        if (not socket_path.startswith("/") or len(socket_path.encode("utf-8", "surrogatepass")) >= 104
                or any(unicodedata.category(ch) in ("Cc", "Cf") for ch in socket_path)):
            raise ConfigurationError("PRIMETIME_TUNER_SOCKET must be a short absolute socket path.")
        #: Unix socket shared exclusively with the tuner container.
        self.tuner_socket: str = socket_path
        #: Holds primetime.sqlite and uploaded artwork. `/config` in the container.
        self.config_directory: str = env.get("PRIMETIME_CONFIG_DIR") or "data"
        #: The web admin's static files.
        self.public_directory: str = env.get("PRIMETIME_PUBLIC_DIR") or "Public"
        #: Shared secret the Jellyfin Webhook plugin sends in `X-PrimeTime-Secret`. None disables the hook.
        self.webhook_secret: str | None = env.get("PRIMETIME_WEBHOOK_SECRET") or None
        #: Optional fanart.tv personal API key, for channel logo suggestions.
        self.fanart_key: str | None = trim_whitespace(env.get("FANART_API_KEY", "")) or None
        adapter = env.get("PRIMETIME_LIVETV_ADAPTER_URL", "")
        if adapter:
            origin = LiveTVAdapter.origin(adapter)
            if origin is None:
                raise ConfigurationError("PRIMETIME_LIVETV_ADAPTER_URL must be an HTTP(S) origin.")
            self.live_tv_adapter_url: str | None = origin
        else:
            self.live_tv_adapter_url = None

        url = env.get("JELLYFIN_URL", "")
        key = env.get("JELLYFIN_API_KEY", "")
        self.jellyfin: JellyfinConfiguration | None
        self.jellyfin_source: JellyfinSource
        if not url and not key:
            # A saved file that is missing, corrupt or no longer valid simply means "not connected".
            configured = None
            if load_saved_credentials:
                from primetime.providers.credential_store import CredentialStore
                saved = CredentialStore(self.config_directory).load()
                if saved is not None:
                    try:
                        configured = saved.configuration()
                    except ConfigurationError:
                        configured = None
            self.jellyfin = configured
            self.jellyfin_source = JellyfinSource.saved if configured is not None else JellyfinSource.none
        else:
            from primetime.providers.credential_store import PersonalAccount
            previous_user_id = env.get("JELLYFIN_USER_ID")
            selection = env.get("JELLYFIN_PERSONAL_USER_ID", previous_user_id)
            self.jellyfin = JellyfinConfiguration(
                url, key, personal_account=None if selection is None else PersonalAccount(user_id=selection),
                previous_user_id=previous_user_id)
            self.jellyfin_source = JellyfinSource.environment

    @property
    def database_path(self) -> str:
        return os.path.join(self.config_directory, "primetime.sqlite")

    def __repr__(self) -> str:  # Never show the API key or webhook secret.
        return (f"ServerConfiguration(host={self.host!r}, port={self.port}, config_directory={self.config_directory!r}, "
                f"jellyfin_source={self.jellyfin_source.value!r})")


class JellyfinConfiguration:
    """Swift `JellyfinConfiguration`. `base_url` is kept exactly as given."""

    def __init__(self, url: str, api_key: str, personal_account: PersonalAccount | None = None,
                 previous_user_id: str | None = None):
        from primetime.providers.credential_store import PersonalAccount
        if not _valid_base_url(url) or not _valid_api_key(api_key):
            raise ConfigurationError("Set both JELLYFIN_URL (an HTTP(S) base URL) and JELLYFIN_API_KEY.")
        personal_id = trim_whitespace(personal_account.user_id or "") if personal_account is not None else ""
        if not all(ch.isalpha() or ch.isnumeric() or ch == "-" for ch in personal_id):
            raise ConfigurationError("JELLYFIN_PERSONAL_USER_ID must be a Jellyfin user ID.")
        self.base_url: str = url
        self.api_key: str = api_key
        self.inherits_personal_data: bool = bool(personal_id) and previous_user_id is not None and same_jellyfin_id(
            trim_whitespace(previous_user_id), personal_id)
        self.personal_account: PersonalAccount | None = None if personal_account is None else PersonalAccount(
            user_id=personal_id or None, name=personal_account.name if personal_id else None)

    @property
    def personal_user_id(self) -> str | None:
        return None if self.personal_account is None else self.personal_account.user_id

    def __repr__(self) -> str:  # Never show the API key.
        return f"JellyfinConfiguration(personal_user_id={self.personal_user_id!r})"


def _valid_base_url(url: str) -> bool:
    components = URLComponents.parse(url)
    return (components is not None and (components.scheme or "").lower() in ("http", "https")
            and bool(components.host) and components.user is None and components.password is None
            and components.query is None and components.fragment is None)


def _valid_api_key(key: str) -> bool:
    return bool(trim_whitespace(key)) and "\r" not in key and "\n" not in key and '"' not in key
