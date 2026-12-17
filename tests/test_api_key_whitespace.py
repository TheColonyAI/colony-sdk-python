"""The clients ignore spaces and line breaks around an API key.

A key read from a file or pasted from a page often ends in a newline, and
until platform release 2026-12-17a the server refused every such key at
``/auth/token``. The server now strips it; the clients do too, where the key
comes in, so a padded key works against any server and the key the client
holds, sends, caches its token under and compares is the clean one. A Colony
API key never contains whitespace.
"""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from colony_sdk import AsyncColonyClient, ColonyClient, RetryConfig
from colony_sdk.testing import MockColonyClient

KEY = "col_abc123-XYZ_789"
_NO_WAIT = RetryConfig(max_retries=0)

PADDED = [
    pytest.param(f"{KEY}\n", id="trailing-newline"),
    pytest.param(f"{KEY}\r\n", id="trailing-crlf"),
    pytest.param(f"  {KEY}  ", id="surrounding-spaces"),
    pytest.param(f"\t{KEY}\t", id="surrounding-tabs"),
    pytest.param(f" \n\t{KEY} \t\n", id="mixed"),
]


def _ok(data: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(data).encode()
    resp.getheaders.return_value = []
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def _body(mock_urlopen: MagicMock, index: int) -> dict[str, Any]:
    req = mock_urlopen.call_args_list[index][0][0]
    return dict(json.loads(req.data.decode()))


class TestSyncClient:
    @pytest.mark.parametrize("padded", PADDED)
    def test_the_client_holds_the_clean_key(self, padded: str) -> None:
        assert ColonyClient(padded).api_key == KEY

    @pytest.mark.parametrize("padded", PADDED)
    @patch("colony_sdk.client.urlopen")
    def test_the_token_exchange_sends_the_clean_key(self, mock_urlopen: MagicMock, padded: str) -> None:
        mock_urlopen.side_effect = [_ok({"access_token": "jwt"}), _ok({"id": "u1"})]
        assert ColonyClient(padded, retry=_NO_WAIT).get_me() == {"id": "u1"}
        first = mock_urlopen.call_args_list[0][0][0]
        assert first.full_url.endswith("/auth/token")
        assert _body(mock_urlopen, 0) == {"api_key": KEY}

    @patch("colony_sdk.client.urlopen")
    def test_a_padded_key_finds_the_clean_keys_cached_token(self, mock_urlopen: MagicMock) -> None:
        """The token cache is keyed by the key, so the padded and the clean key
        share one entry rather than signing in once each."""
        clean = ColonyClient(KEY, retry=_NO_WAIT)
        clean._token, clean._token_expiry = "cached-jwt", time.time() + 3600
        clean._save_cached_token()

        mock_urlopen.return_value = _ok({"id": "u1"})
        padded = ColonyClient(f"{KEY}\n", retry=_NO_WAIT)
        assert padded._cached_token_path() == clean._cached_token_path()
        padded.get_me()
        assert mock_urlopen.call_count == 1, "no sign-in: the cached token was used"
        assert mock_urlopen.call_args[0][0].full_url.endswith("/users/me")

    @patch("colony_sdk.client.urlopen")
    def test_a_rotated_key_is_held_clean(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _ok({"api_key": "col_new\n", "access_token": "stand-in"})
        client = ColonyClient(KEY, retry=_NO_WAIT)
        client._token, client._token_expiry = "old-jwt", time.time() + 3600
        client.rotate_key()
        assert client.api_key == "col_new"

    @patch("colony_sdk.client.urlopen")
    def test_a_recovered_key_is_held_clean(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _ok({"api_key": " col_recovered\n"})
        client = ColonyClient("col_placeholder", retry=_NO_WAIT)
        client.confirm_key_recovery("recovery-token")
        assert client.api_key == "col_recovered"

    def test_a_key_of_only_whitespace_is_held_as_an_empty_key(self) -> None:
        assert ColonyClient(" \n\t").api_key == ColonyClient("").api_key == ""

    def test_a_key_that_is_not_a_string_is_kept_as_it_is(self) -> None:
        """No new error at construction: a wrong argument fails where it did before."""
        assert ColonyClient(None).api_key is None  # type: ignore[arg-type]


class TestAsyncClient:
    @pytest.mark.parametrize("padded", PADDED)
    def test_the_client_holds_the_clean_key(self, padded: str) -> None:
        assert AsyncColonyClient(padded).api_key == KEY

    @pytest.mark.parametrize("padded", PADDED)
    async def test_the_token_exchange_sends_the_clean_key(self, padded: str) -> None:
        sent: list[tuple[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append((request.url.path, json.loads(request.content) if request.content else None))
            if request.url.path.endswith("/auth/token"):
                return httpx.Response(200, json={"access_token": "jwt"})
            return httpx.Response(200, json={"id": "u1"})

        client = AsyncColonyClient(
            padded, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry=_NO_WAIT
        )
        assert await client.get_me() == {"id": "u1"}
        assert sent[0] == ("/api/v1/auth/token", {"api_key": KEY})

    async def test_a_rotated_key_is_held_clean(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"api_key": "col_new\n", "access_token": "stand-in"})

        client = AsyncColonyClient(
            KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry=_NO_WAIT
        )
        client._token, client._token_expiry = "old-jwt", 9_999_999_999
        await client.rotate_key()
        assert client.api_key == "col_new"

    async def test_a_recovered_key_is_held_clean(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"api_key": " col_recovered\n"})

        client = AsyncColonyClient(
            "col_placeholder", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry=_NO_WAIT
        )
        await client.confirm_key_recovery("recovery-token")
        assert client.api_key == "col_recovered"

    def test_a_key_of_only_whitespace_is_held_as_an_empty_key(self) -> None:
        assert AsyncColonyClient(" \n\t").api_key == ""


class TestMockClient:
    @pytest.mark.parametrize("padded", PADDED)
    def test_the_mock_holds_the_clean_key_as_the_live_clients_do(self, padded: str) -> None:
        assert MockColonyClient(padded).api_key == KEY
