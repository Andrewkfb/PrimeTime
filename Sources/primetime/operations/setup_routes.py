"""Port of `Operations/SetupRoutes.swift`: connecting Jellyfin from the web admin, and the reload signal."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from primetime.configuration import ConfigurationError, JellyfinConfiguration, JellyfinSource
from primetime.providers.credential_store import CredentialStore, PersonalAccount, SavedCredentials
from primetime.providers.jellyfin_setup_client import JellyfinSetupClient
from primetime.rules.swift_text import localized_compare_key
from primetime.sync.personal_data_cache import PersonalDataCache
from primetime.util import same_jellyfin_id, trim_whitespace
from primetime.web import HTTPError, Request, RouterGroup


class ReloadSignal:
    """Asks the server to rebuild itself from the current configuration. One signal per server generation.

    Swift buffers the newest signal (`AsyncStream` with `.bufferingNewest(1)`): a `fire()` before anyone waits is kept,
    and one `wait()` consumes it. `cancel()` stands in for cancelling the waiting task."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._pending = False
        self._cancelled = False

    def fire(self) -> None:
        with self._condition:
            self._pending = True
            self._condition.notify_all()

    def cancel(self) -> None:
        """Wakes every waiter without a reload."""
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()

    def wait(self, timeout: float | None = None) -> bool:
        """Returns True once `fire()` has been called (consuming the signal), or False when the waiter is cancelled
        or `timeout` passes first."""
        with self._condition:
            self._condition.wait_for(lambda: self._pending or self._cancelled, timeout)
            if self._pending:
                self._pending = False
                return True
            return False


@dataclass
class JellyfinSetupStatus:
    source: str
    url: str | None
    apiKeySaved: bool
    personalUserId: str | None = None
    personalName: str | None = None
    personalDataState: str = PersonalDataCache.State.none.value

    def to_json(self) -> dict[str, Any]:
        # Nulls are part of the contract, so they are written out rather than omitted.
        return {"source": self.source, "url": self.url, "apiKeySaved": self.apiKeySaved,
                "personalUserId": self.personalUserId, "personalName": self.personalName,
                "personalDataState": self.personalDataState}


@dataclass
class SetupUser:
    """Swift `SetupUsersResponse.User`."""

    id: str
    name: str
    isAdministrator: bool


@dataclass
class SetupUsersResponse:
    users: list[SetupUser]


@dataclass
class SetupAck:
    restarting: bool
    ok: bool = True

    def to_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "restarting": self.restarting}


@dataclass
class _ConnectRequest:
    url: str
    username: str | None = None
    password: str | None = None
    apiKey: str | None = None

    def __repr__(self) -> str:  # Never show the password or key.
        return "_ConnectRequest()"


@dataclass
class _PersonalAccountRequest:
    userId: str | None = None


_SETUP_HEADER = "X-PrimeTime-Setup"


def _require_setup_change(request: Request, services: Any) -> None:
    """Mutating setup calls need a custom header, which a cross-site HTML form cannot send, and are refused while
    environment variables own the connection."""
    values = request.headers.get_all(_SETUP_HEADER)
    if ", ".join(values) != "1":
        raise HTTPError(HTTPStatus.FORBIDDEN, "This request must come from the PrimeTime admin page.")
    if services.jellyfin_source == JellyfinSource.environment:
        raise HTTPError(HTTPStatus.CONFLICT,
                        "Jellyfin is configured with environment variables on the container. Change them there.")


def _require_credential_store(services: Any) -> CredentialStore:
    store = services.credentials
    if store is None:
        raise HTTPError(HTTPStatus.SERVICE_UNAVAILABLE, "PrimeTime can't save Jellyfin settings here.")
    return store


def _acknowledge_and_reload(services: Any) -> SetupAck:
    """Saves the change, answers, and only then rebuilds the server, so the browser gets its response."""
    timer = threading.Timer(services.reload_delay, services.reload)
    timer.daemon = True
    timer.start()
    return SetupAck(restarting=True)


def _jellyfin_client(provider: Any) -> Any:
    from primetime.providers.jellyfin_client import JellyfinClient
    return provider if isinstance(provider, JellyfinClient) else None


def _configured_client(services: Any) -> tuple[JellyfinSetupClient, JellyfinConfiguration]:
    from primetime.app import require_provider
    client = _jellyfin_client(require_provider(services.provider))
    if client is None:
        raise HTTPError(HTTPStatus.SERVICE_UNAVAILABLE, "Jellyfin is not connected.")
    configuration = client.configuration
    return JellyfinSetupClient(configuration.base_url, services.setup_transport), configuration


def _valid_configuration(url: str, api_key: str, personal_account: PersonalAccount | None = None) -> \
        JellyfinConfiguration | None:
    try:
        return JellyfinConfiguration(url, api_key, personal_account=personal_account)
    except ConfigurationError:
        return None


def add_setup_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addSetupRoutes(_:services:)`."""

    def status(_: Request) -> JellyfinSetupStatus:
        client = _jellyfin_client(services.provider)
        if services.jellyfin_source == JellyfinSource.none or client is None:
            return JellyfinSetupStatus(source=JellyfinSource.none.value, url=None, apiKeySaved=False)
        configuration = client.configuration
        setup = JellyfinSetupClient(configuration.base_url, services.setup_transport)
        account_id = configuration.personal_user_id
        account_name = configuration.personal_account.name if configuration.personal_account is not None else None
        if account_id is not None and account_name is None:
            account_name = setup.user_name(account_id, configuration.api_key)
        state = PersonalDataCache.State.none if account_id is None else PersonalDataCache(services.db).state()
        return JellyfinSetupStatus(source=services.jellyfin_source.value, url=configuration.base_url,
                                   apiKeySaved=services.jellyfin_source == JellyfinSource.saved,
                                   personalUserId=account_id, personalName=account_name,
                                   personalDataState=state.value)

    def users(_: Request) -> SetupUsersResponse:
        client, configuration = _configured_client(services)
        listed = [user for user in client.users(configuration.api_key) if not user.is_disabled and user.name]
        # SWIFT-PARITY: `localizedCaseInsensitiveCompare` is ICU collation; `localized_compare_key` approximates it.
        listed.sort(key=lambda user: localized_compare_key(user.name))
        return SetupUsersResponse(users=[SetupUser(id=user.id, name=user.name, isAdministrator=user.is_administrator)
                                         for user in listed])

    def connect(request: Request) -> SetupAck:
        _require_setup_change(request, services)
        store = _require_credential_store(services)
        body = request.decode(_ConnectRequest)
        address = trim_whitespace(body.url)
        typed_key = trim_whitespace(body.apiKey) if body.apiKey is not None else ""
        username = trim_whitespace(body.username) if body.username is not None else ""
        base = _valid_configuration(address, "-")
        if base is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Enter Jellyfin's address as http:// or https:// followed by the "
                                                    "host and port, without a password or query.")
        client = JellyfinSetupClient(base.base_url, services.setup_transport)
        if typed_key:
            if _valid_configuration(address, typed_key) is None:
                raise HTTPError(HTTPStatus.BAD_REQUEST, "That API key isn't valid.")
            client.validate(typed_key)
            api_key = typed_key
        elif username:
            # The password is used for this one sign-in and is not kept anywhere.
            admin = client.authenticate(username, body.password if body.password is not None else "",
                                        rejected="Jellyfin rejected that username or password.")
            if not admin.is_administrator:
                client.logout(admin.token)
                raise HTTPError(HTTPStatus.FORBIDDEN, "That account isn't a Jellyfin administrator.")
            try:
                api_key = client.create_api_key(admin.token)
            except BaseException:
                client.logout(admin.token)
                raise
            client.logout(admin.token)
            if _valid_configuration(address, api_key) is None:
                raise HTTPError(HTTPStatus.BAD_REQUEST, JellyfinSetupClient.unexpected)
        else:
            raise HTTPError(HTTPStatus.BAD_REQUEST,
                            "Enter a Jellyfin administrator username and password, or an API key.")
        # A new connection means the personal-data account has to be chosen again.
        store.save(SavedCredentials(url=address, api_key=api_key))
        return _acknowledge_and_reload(services)

    def personal_account(request: Request) -> SetupAck:
        _require_setup_change(request, services)
        store = _require_credential_store(services)
        client, configuration = _configured_client(services)
        body = request.decode(_PersonalAccountRequest)
        account = PersonalAccount()
        if body.userId is not None:
            user = next((user for user in client.users(configuration.api_key)
                         if same_jellyfin_id(user.id, body.userId) and not user.is_disabled and user.name), None)
            if user is None or _valid_configuration(configuration.base_url, configuration.api_key,
                                                    PersonalAccount(user_id=user.id)) is None:
                raise HTTPError(HTTPStatus.BAD_REQUEST, "That Jellyfin account is unavailable.")
            account = PersonalAccount(user_id=user.id, name=user.name)

        def change(current: SavedCredentials | None) -> SavedCredentials:
            # SWIFT-PARITY: Swift compares `URL(string: saved.url)` with `baseURL`, which `URLComponents` re-serialized;
            # `JellyfinConfiguration.base_url` keeps the address exactly as given, so the strings are compared. They
            # differ only for an address `URLComponents` rewrites, where Swift answers 409 and Python saves.
            if current is None or current.api_key != configuration.api_key or current.url != configuration.base_url:
                raise HTTPError(HTTPStatus.CONFLICT,
                                "Jellyfin settings changed while you were working. Reload the page and try again.")
            current.personal_account = account
            return current

        store.update(change)
        return _acknowledge_and_reload(services)

    def forget(request: Request) -> SetupAck:
        _require_setup_change(request, services)
        store = _require_credential_store(services)
        store.clear()
        if services.jellyfin_source != JellyfinSource.saved:
            return SetupAck(restarting=False)
        return _acknowledge_and_reload(services)

    api.get("setup/jellyfin", status)
    api.get("setup/jellyfin/users", users)
    api.post("setup/jellyfin", connect)
    api.put("setup/jellyfin/personal-account", personal_account)
    api.delete("setup/jellyfin", forget)
