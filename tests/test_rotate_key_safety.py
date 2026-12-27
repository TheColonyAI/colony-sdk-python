"""A key rotation whose answer is lost, and the token a rotation adopts (PR #250's review).

Since platform release 2026-12-16a a rotation ends every token minted from the
old key, the one it was called with included, and answers with the new key
(shown once) and ``access_token``. Two things followed for the clients:

* A rotation sent again after its answer was lost carried a token that no longer
  worked, so the new key was gone. It is now sent once and never retried (the
  server keeps no response carrying a credential, so an ``Idempotency-Key``
  could not bring the answer back), and sends no ``Idempotency-Key``.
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

from colony_sdk import AsyncColonyClient, ColonyAPIError, ColonyClient, ColonyNetworkError, RetryConfig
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


class TestTheRotationIsSentOnce:
    """A rotation's answer carries the new key once, and a re-send carries a
    token the first rotation ended, so it is tried once and never retried."""

    @pytest.mark.parametrize("status", [502, 503, 504])
    @patch("colony_sdk.client.urlopen")
    def test_a_gateway_failure_raises_after_one_try(self, mock_urlopen: MagicMock, status: int) -> None:
        mock_urlopen.side_effect = [_http_error(status), _ok(_ROTATED)]
        client = _sync_client()
        with pytest.raises(ColonyAPIError) as caught:
            client.rotate_key()
        assert caught.value.status == status
        assert mock_urlopen.call_count == 1
        assert (client.api_key, client._token) == ("col_test", "old-jwt"), "still the old key, to try once"

    @patch("colony_sdk.client.urlopen")
    def test_a_dropped_connection_raises_after_one_try(self, mock_urlopen: MagicMock) -> None:
        from urllib.error import URLError

        mock_urlopen.side_effect = [URLError("connection reset"), _ok(_ROTATED)]
        with pytest.raises(ColonyNetworkError):
            _sync_client().rotate_key()
        assert mock_urlopen.call_count == 1

    @patch("colony_sdk.client.urlopen")
    def test_it_sends_no_idempotency_key(self, mock_urlopen: MagicMock) -> None:
        """The server keeps no response carrying a credential, so a key could
        not bring the answer back: none is sent."""
        mock_urlopen.return_value = _ok(_ROTATED)
        _sync_client().rotate_key()
        assert mock_urlopen.call_args[0][0].get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_other_calls_are_still_retried(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_http_error(502), _ok({"id": "u1"})]
        assert _sync_client().get_me() == {"id": "u1"}
        assert mock_urlopen.call_count == 2

    @pytest.mark.parametrize("status", [502, 503, 504])
    async def test_async_raises_after_one_try(self, status: int) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("Idempotency-Key"))
            return httpx.Response(status, content=b"{}")

        client = AsyncColonyClient(
            "col_test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry=_NO_WAIT
        )
        client._token, client._token_expiry = "old-jwt", 9_999_999_999
        with pytest.raises(ColonyAPIError) as caught:
            await client.rotate_key()
        assert caught.value.status == status
        assert seen == [None], "one try, with no Idempotency-Key"
        assert (client.api_key, client._token) == ("col_test", "old-jwt")

    def test_the_mock_answers_with_a_token(self) -> None:
        mock = MockColonyClient()
        assert mock.rotate_key()["access_token"]
        assert mock.calls[-1] == ("rotate_key", {})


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
        assert sent == [(f"{BASE}/auth/token", "Bearer col_test"), (f"{BASE}/users/me", "Bearer stand-in-jwt")]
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
        assert sent == [(f"{BASE}/auth/token", "Bearer col_test"), (f"{BASE}/users/me", "Bearer stand-in-jwt")]
        assert client._token == "stand-in-jwt"

    @patch("colony_sdk.client.urlopen")
    def test_a_refused_sign_in_with_no_rotation_still_raises(self, mock_urlopen: MagicMock) -> None:
        from colony_sdk import ColonyAuthError

        mock_urlopen.side_effect = _http_error(401)
        with pytest.raises(ColonyAuthError):
            ColonyClient("col_test").get_me()
