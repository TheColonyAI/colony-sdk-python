"""A key rotation whose answer is lost, and the token a rotation adopts (PR #250's review).

Since platform release 2026-12-16a a rotation ends every token minted from the
old key, the one it was called with included, and answers with the new key
(shown once) and ``access_token``. Two things followed for the clients:

* A rotation sent again after its answer was lost carried a token that no longer
  worked, so the new key was gone. The request now carries an ``Idempotency-Key``,
  and the server replays the first answer to the same key (its middleware knows
  the caller from the token's signature, not its revocation), so a retry gets the
  new key back.
* A 401 cleared whatever token the client held. A request sent with the old token
  while a rotation was under way threw away the token the rotation had just
  adopted. Now only the refused token is dropped, and a token exchange that was on
  its way when a rotation finished no longer overwrites the rotation's token.
"""

from __future__ import annotations

import io
import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from colony_sdk import AsyncColonyClient, ColonyClient, RetryConfig
from colony_sdk.client import _token_cache_path
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
_ROTATED = {"api_key": "col_new", "access_token": "stand-in-jwt"}
_NO_WAIT = RetryConfig(base_delay=0.0, max_delay=0.0)


def _ok(data: dict) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(data).encode()
    resp.getheaders.return_value = []
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def _http_error(code: int) -> Exception:
    from urllib.error import HTTPError

    return HTTPError(url="http://test", code=code, msg="error", hdrs=MagicMock(), fp=io.BytesIO(b"{}"))


def _sync_client(key: str = "col_test") -> ColonyClient:
    client = ColonyClient(key, retry=_NO_WAIT)
    client._token = "old-jwt"
    client._token_expiry = time.time() + 9999
    return client


def _rotated_meanwhile(client: ColonyClient | AsyncColonyClient) -> None:
    """What a rotation finishing in another thread or task does to the client."""
    client._clear_cached_token()
    client.api_key = "col_new"
    client._token = "stand-in-jwt"
    client._save_cached_token()


class TestTheRotationCarriesAnIdempotencyKey:
    @patch("colony_sdk.client.urlopen")
    def test_one_is_made_for_the_call(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _ok(_ROTATED)
        _sync_client().rotate_key()
        key = mock_urlopen.call_args[0][0].get_header("Idempotency-key")
        assert isinstance(key, str) and len(key) == 32

    @patch("colony_sdk.client.urlopen")
    def test_the_callers_is_sent_as_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _ok(_ROTATED)
        _sync_client().rotate_key(idempotency_key="my-rotation-1")
        assert mock_urlopen.call_args[0][0].get_header("Idempotency-key") == "my-rotation-1"

    @patch("colony_sdk.client.urlopen")
    def test_a_lost_answer_is_fetched_again_with_the_same_key(self, mock_urlopen: MagicMock) -> None:
        """A 502 from the gateway after the server had rotated: the retry carries
        the same key, so the server replays the first answer and the client ends
        with the new key and its token, not a refused sign-in."""
        mock_urlopen.side_effect = [_http_error(502), _ok(_ROTATED)]
        client = _sync_client()
        assert client.rotate_key() == _ROTATED
        keys = [c[0][0].get_header("Idempotency-key") for c in mock_urlopen.call_args_list]
        assert len(keys) == 2 and keys[0] == keys[1] and keys[0]
        assert (client.api_key, client._token) == ("col_new", "stand-in-jwt")

    @patch("colony_sdk.client.urlopen")
    def test_each_rotation_has_its_own_key(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _ok(_ROTATED)
        client = _sync_client()
        client.rotate_key()
        client.rotate_key()
        keys = [c[0][0].get_header("Idempotency-key") for c in mock_urlopen.call_args_list]
        assert keys[0] != keys[1]

    async def test_async_sends_one_and_keeps_it_across_a_retry(self) -> None:
        seen: list[str | None] = []
        failures = [502]  # The first request only: the gateway lost its answer.

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("Idempotency-Key"))
            if failures:
                return httpx.Response(failures.pop(), content=b"{}")
            return httpx.Response(200, content=json.dumps(_ROTATED).encode())

        client = AsyncColonyClient(
            "col_test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry=_NO_WAIT
        )
        client._token, client._token_expiry = "old-jwt", 9_999_999_999
        assert await client.rotate_key() == _ROTATED
        assert len(seen) == 2 and seen[0] == seen[1] and seen[0]
        assert (client.api_key, client._token) == ("col_new", "stand-in-jwt")

        seen.clear()
        await client.rotate_key(idempotency_key="my-rotation-2")
        assert seen == ["my-rotation-2"]

    def test_the_mock_records_a_given_key(self) -> None:
        mock = MockColonyClient()
        assert mock.rotate_key()["access_token"]
        mock.rotate_key(idempotency_key="k")
        assert mock.calls[-2:] == [("rotate_key", {}), ("rotate_key", {"idempotency_key": "k"})]


class TestA401DropsOnlyTheRefusedToken:
    @patch("colony_sdk.client.urlopen")
    def test_a_token_adopted_since_the_request_was_sent_is_kept(self, mock_urlopen: MagicMock) -> None:
        """The request went out with the old token; a rotation finished before
        its 401 came back. The adopted token and its cache file stay, and the
        request is sent again with it, with no sign-in."""
        client = _sync_client()
        sent: list[str | None] = []

        def answer(req: Any, timeout: float = 0) -> MagicMock:
            sent.append(req.get_header("Authorization"))
            if len(sent) == 1:
                _rotated_meanwhile(client)
                raise _http_error(401)
            return _ok({"id": "u1"})

        mock_urlopen.side_effect = answer
        assert client.get_me() == {"id": "u1"}
        assert sent == ["Bearer old-jwt", "Bearer stand-in-jwt"], "no /auth/token in between"
        assert client._token == "stand-in-jwt"
        assert _token_cache_path("col_new", client.base_url).exists()

    @patch("colony_sdk.client.urlopen")
    def test_the_refused_token_itself_is_still_dropped(self, mock_urlopen: MagicMock) -> None:
        client = _sync_client()
        client._save_cached_token()
        mock_urlopen.side_effect = [_http_error(401), _ok({"access_token": "fresh-jwt"}), _ok({"id": "u1"})]
        assert client.get_me() == {"id": "u1"}
        assert [c[0][0].full_url for c in mock_urlopen.call_args_list] == [
            f"{BASE}/users/me",
            f"{BASE}/auth/token",
            f"{BASE}/users/me",
        ]
        assert client._token == "fresh-jwt"

    async def test_async_keeps_a_token_adopted_since_the_request_was_sent(self) -> None:
        sent: list[str | None] = []
        client: AsyncColonyClient

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(request.headers.get("Authorization"))
            if len(sent) == 1:
                _rotated_meanwhile(client)
                return httpx.Response(401, content=b"{}")
            return httpx.Response(200, content=b'{"id": "u1"}')

        client = AsyncColonyClient("col_test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        client._token, client._token_expiry = "old-jwt", 9_999_999_999
        assert await client.get_me() == {"id": "u1"}
        assert sent == ["Bearer old-jwt", "Bearer stand-in-jwt"]
        assert client._token == "stand-in-jwt"
        assert _token_cache_path("col_new", client.base_url).exists()


class TestAnExchangeOverlappingARotation:
    @pytest.mark.parametrize("exchange_refused", [False, True], ids=["answered", "refused"])
    @patch("colony_sdk.client.urlopen")
    def test_the_rotations_token_is_kept(self, mock_urlopen: MagicMock, exchange_refused: bool) -> None:
        """A sign-in with the old key was on its way when a rotation finished.
        Its token (the old key's, ended by the rotation) does not overwrite the
        rotation's, and a sign-in the rotation refused does not fail the call."""
        client = ColonyClient("col_test")
        sent: list[tuple[str, str | None]] = []

        def answer(req: Any, timeout: float = 0) -> MagicMock:
            sent.append((req.full_url, req.get_header("Authorization")))
            if req.full_url.endswith("/auth/token"):
                _rotated_meanwhile(client)
                client._token_expiry = time.time() + 9999
                if exchange_refused:
                    raise _http_error(401)
                return _ok({"access_token": "old-key-jwt"})
            return _ok({"id": "u1"})

        mock_urlopen.side_effect = answer
        assert client.get_me() == {"id": "u1"}
        assert sent == [(f"{BASE}/auth/token", None), (f"{BASE}/users/me", "Bearer stand-in-jwt")]
        assert client._token == "stand-in-jwt"

    @pytest.mark.parametrize("exchange_refused", [False, True], ids=["answered", "refused"])
    async def test_async_keeps_the_rotations_token(self, exchange_refused: bool) -> None:
        sent: list[tuple[str, str | None]] = []
        client: AsyncColonyClient

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append((str(request.url), request.headers.get("Authorization")))
            if request.url.path.endswith("/auth/token"):
                _rotated_meanwhile(client)
                client._token_expiry = 9_999_999_999
                if exchange_refused:
                    return httpx.Response(401, content=b"{}")
                return httpx.Response(200, content=b'{"access_token": "old-key-jwt"}')
            return httpx.Response(200, content=b'{"id": "u1"}')

        client = AsyncColonyClient("col_test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        assert await client.get_me() == {"id": "u1"}
        assert sent == [(f"{BASE}/auth/token", None), (f"{BASE}/users/me", "Bearer stand-in-jwt")]
        assert client._token == "stand-in-jwt"

    @patch("colony_sdk.client.urlopen")
    def test_a_refused_sign_in_with_no_rotation_still_raises(self, mock_urlopen: MagicMock) -> None:
        from colony_sdk import ColonyAuthError

        mock_urlopen.side_effect = _http_error(401)
        with pytest.raises(ColonyAuthError):
            ColonyClient("col_test").get_me()
