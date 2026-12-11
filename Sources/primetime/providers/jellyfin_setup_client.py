"""Port of `Providers/JellyfinSetupClient.swift`: the calls the web admin's "connect Jellyfin" flow makes.

Sign in, create an API key, list users. Failures become `HTTPError`s with fixed human messages; URLs, keys, tokens and
upstream bodies are never included. `sameJellyfinID` lives in `primetime.util.same_jellyfin_id`.
"""
from __future__ import annotations

import urllib.parse
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from primetime import swiftjson
from primetime.providers.jellyfin_client import HTTPResult, JellyfinClient, Transport
from primetime.util import same_jellyfin_id
from primetime.web import HTTPError

__all__ = ["JellyfinSetupClient", "SetupAccount", "SetupUser", "same_jellyfin_id"]


@dataclass
class SetupAccount:
    token: str
    is_administrator: bool

    def __repr__(self) -> str:  # Never show the token.
        return f"SetupAccount(is_administrator={self.is_administrator})"


@dataclass
class SetupUser:
    id: str
    name: str
    is_administrator: bool
    is_disabled: bool


@dataclass
class _AuthPolicy:
    IsAdministrator: bool | None = None


@dataclass
class _AuthUser:
    Policy: _AuthPolicy | None = None


@dataclass
class _AuthResponse:
    AccessToken: str
    User: _AuthUser


@dataclass
class _Key:
    AccessToken: str | None = None
    AppName: str | None = None


@dataclass
class _KeyList:
    Items: list[_Key]


@dataclass
class _UserPolicy:
    IsAdministrator: bool | None = None
    IsDisabled: bool | None = None


@dataclass
class _UserRecord:
    Id: str
    Name: str | None = None
    Policy: _UserPolicy | None = None


_NOT_ADMIN = "That account isn't a Jellyfin administrator."
_default_transport: Transport | None = None


def _shared_transport() -> Transport:
    global _default_transport
    if _default_transport is None:
        _default_transport = JellyfinClient.default_transport()
    return _default_transport


class JellyfinSetupClient:
    unreachable = "Couldn't reach Jellyfin at that address."
    unexpected = "Jellyfin sent a response PrimeTime didn't understand. Check the address."
    _client_header = ('MediaBrowser Client="PrimeTime", Device="PrimeTime Server", DeviceId="primetime-server", '
                      'Version="0.5"')

    def __init__(self, base_url: str, transport: Transport | None = None):
        self.base_url = base_url
        self.transport: Transport = transport or _shared_transport()

    def __repr__(self) -> str:
        return "JellyfinSetupClient()"

    def _url(self, path: str, query: list[tuple[str, str]] | None = None) -> str:
        base = self.base_url if self.base_url.endswith("/") else self.base_url + "/"
        url = base + urllib.parse.quote(path, safe="/!$&'()*+,;=:@-._~")
        if not query:
            return url
        return url + "?" + "&".join(urllib.parse.quote(name, safe="!$'()*+,;:@/?-._~") + "="
                                    + urllib.parse.quote(value, safe="!$'()*+,;:@/?-._~") for name, value in query)

    def _send(self, method: str, path: str, authorization: str, query: list[tuple[str, str]] | None = None,
              body: dict[str, str] | None = None) -> HTTPResult:
        data = swiftjson.encode_bytes(body) if body is not None else None
        request = urllib.request.Request(self._url(path, query), data=data, method=method)
        request.add_header("Authorization", authorization)
        request.add_header("Accept", "application/json")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            return self.transport(request)
        except Exception:  # noqa: BLE001 - the error may carry the address
            raise HTTPError(HTTPStatus.BAD_REQUEST, self.unreachable) from None

    @staticmethod
    def _token_header(token: str) -> str:
        return f'MediaBrowser Token="{token}"'

    def _decode(self, cls: Any, result: HTTPResult) -> Any:
        try:
            return swiftjson.decode(cls, swiftjson.loads(result.data))
        except swiftjson.DecodeError:
            raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected) from None

    # MARK: Sign in

    def authenticate(self, username: str, password: str, rejected: str) -> SetupAccount:
        """Signs in as `username`. The password is only sent to Jellyfin."""
        result = self._send("POST", "Users/AuthenticateByName", self._client_header,
                            body={"Username": username, "Pw": password})
        if result.status == 200:
            response: _AuthResponse = self._decode(_AuthResponse, result)
            if not response.AccessToken:
                raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)
            policy = response.User.Policy
            return SetupAccount(token=response.AccessToken,
                                is_administrator=bool(policy is not None and policy.IsAdministrator))
        if result.status in (400, 401, 403):
            raise HTTPError(HTTPStatus.UNAUTHORIZED, rejected)
        raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)

    def logout(self, token: str) -> None:
        """Ends the sign-in session. Best effort: the account's password is already gone either way."""
        try:
            self._send("POST", "Sessions/Logout", self._client_header + f', Token="{token}"')
        except Exception:  # noqa: BLE001 - Swift `try?`
            pass

    # MARK: API keys

    def _keys(self, admin_token: str) -> list[_Key]:
        result = self._send("GET", "Auth/Keys", self._token_header(admin_token))
        if result.status == 200:
            return self._decode(_KeyList, result).Items
        if result.status in (401, 403):
            raise HTTPError(HTTPStatus.FORBIDDEN, _NOT_ADMIN)
        raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)

    def create_api_key(self, admin_token: str) -> str:
        """Creates an API key for PrimeTime and returns it: the key that wasn't in the list before."""
        existing = {key.AccessToken for key in self._keys(admin_token) if key.AccessToken is not None}
        created = self._send("POST", "Auth/Keys", self._token_header(admin_token), query=[("app", "PrimeTime")])
        if not 200 <= created.status <= 299:
            if created.status in (401, 403):
                raise HTTPError(HTTPStatus.FORBIDDEN, _NOT_ADMIN)
            raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)
        added = [key for key in self._keys(admin_token) if key.AccessToken is not None
                 and key.AccessToken not in existing]
        chosen = next((key for key in added if key.AppName == "PrimeTime"), added[0] if added else None)
        if chosen is None or chosen.AccessToken is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Jellyfin didn't create an API key. Try again or paste one instead.")
        return chosen.AccessToken

    def validate(self, api_key: str) -> None:
        """Cheap authenticated, administrator-only call: succeeds only for a working admin API key."""
        result = self._send("GET", "System/Info", self._token_header(api_key))
        if 200 <= result.status <= 299:
            return
        if result.status in (401, 403):
            raise HTTPError(HTTPStatus.UNAUTHORIZED, "Jellyfin rejected that API key.")
        raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)

    # MARK: Users

    def users(self, api_key: str) -> list[SetupUser]:
        result = self._send("GET", "Users", self._token_header(api_key))
        if result.status == 200:
            return [SetupUser(id=record.Id, name=record.Name if record.Name is not None else "",
                              is_administrator=bool(record.Policy is not None and record.Policy.IsAdministrator),
                              is_disabled=bool(record.Policy is not None and record.Policy.IsDisabled))
                    for record in self._decode(list[_UserRecord], result)]
        if result.status in (401, 403):
            raise HTTPError(HTTPStatus.UNAUTHORIZED, "Jellyfin rejected the saved API key. Connect Jellyfin again.")
        raise HTTPError(HTTPStatus.BAD_REQUEST, self.unexpected)

    def user_name(self, id: str, api_key: str) -> str | None:  # noqa: A002 - Swift name
        """Display name for one user id, or None if anything goes wrong."""
        try:
            result = self._send("GET", f"Users/{id}", self._token_header(api_key))
        except HTTPError:
            return None
        if result.status != 200:
            return None
        try:
            return swiftjson.decode(_UserRecord, swiftjson.loads(result.data)).Name
        except swiftjson.DecodeError:
            return None
