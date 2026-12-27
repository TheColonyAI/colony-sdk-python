"""The API key goes to ``/auth/token`` in the ``Authorization`` header, never
in the body.

Some agents never hold their key: a secret store swaps a placeholder for it in
a request's headers on the way out, and leaves bodies alone. The server ignores
the header when the body carries an ``api_key``, so the body must not.
"""

from __future__ import annotations

import json
import threading
import traceback
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from colony_sdk import AsyncColonyClient, ColonyAuthError, ColonyClient, RetryConfig

KEY = "col_abc123-XYZ_789"
_ONE_RETRY = RetryConfig(max_retries=1, base_delay=0, max_delay=0)

UNSENDABLE = [
    pytest.param("col_abc\nXYZ", r"U\+000A, character 8 of 11", id="line-break-inside"),
    pytest.param("\u201ccol_abcXYZ", r"U\+201C, character 1 of 11", id="curly-quote"),
    pytest.param("col_abc\u00e9XYZ", r"U\+00E9, character 8 of 11", id="accented-letter"),
]


class _Server(HTTPServer):
    """A real local server, so the test reads what went over the wire."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[tuple[str, str | None, bytes]] = []
        self.answers: list[int] = []
        self.redirect_to: str | None = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/api/v1"


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def _answer(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status = self.server.answers.pop(0) if self.server.answers else 200
        payload = json.dumps({"access_token": "jwt", "id": "u1"} if status == 200 else {}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _answer

    def log_message(self, *args: Any) -> None:
        pass


def _serve() -> Iterator[_Server]:
    server = _Server()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def server() -> Iterator[_Server]:
    yield from _serve()


@pytest.fixture
def other_server() -> Iterator[_Server]:
    yield from _serve()


async def _get_me(kind: str, server: _Server, key: str = KEY, hook: Any = None, **kwargs: Any) -> dict[str, Any]:
    kwargs = {"retry": _ONE_RETRY, "cache_token": False, **kwargs}
    if kind == "sync":
        client = ColonyClient(key, base_url=server.base, auth_token_retry=_ONE_RETRY, **kwargs)
        if hook:
            client.on_request(hook)
        return dict(client.get_me())
    async with AsyncColonyClient(key, base_url=server.base, **kwargs) as aclient:
        if hook:
            aclient.on_request(hook)
        return dict(await aclient.get_me())


@pytest.mark.parametrize("kind", ["sync", "async"])
class TestTheKeyOnASignIn:
    async def test_it_is_in_the_header_and_there_is_no_body(self, kind: str, server: _Server) -> None:
        await _get_me(kind, server)
        assert server.seen == [
            ("/api/v1/auth/token", f"Bearer {KEY}", b""),
            ("/api/v1/users/me", "Bearer jwt", b""),
        ]

    async def test_a_2fa_code_is_all_the_body_holds(self, kind: str, server: _Server) -> None:
        await _get_me(kind, server, totp="123456")
        _, header, body = server.seen[0]
        assert header == f"Bearer {KEY}"
        assert json.loads(body) == {"totp_code": "123456"}

    async def test_it_is_sent_again_on_a_retry(self, kind: str, server: _Server) -> None:
        server.answers = [502]
        await _get_me(kind, server)
        assert [header for _, header, _ in server.seen] == [f"Bearer {KEY}", f"Bearer {KEY}", "Bearer jwt"]

    async def test_hooks_are_not_given_it(self, kind: str, server: _Server) -> None:
        seen: list[Any] = []
        await _get_me(kind, server, hook=lambda *args: seen.append(args))
        assert len(seen) == 2
        assert KEY not in repr(seen)

    @pytest.mark.parametrize("key", ["", None], ids=["empty", "none"])
    async def test_an_unset_key_still_reaches_the_server(self, kind: str, server: _Server, key: Any) -> None:
        """The server's refusal is the clearer error, and h11 will not send a
        header value that ends in a space."""
        await _get_me(kind, server, key=key)
        assert server.seen[0] == ("/api/v1/auth/token", "Bearer", b"")

    async def test_a_redirect_to_another_host_does_not_carry_it(
        self, kind: str, server: _Server, other_server: _Server
    ) -> None:
        server.redirect_to = f"{other_server.base}/elsewhere"
        # Followed by the sync client, refused by the async one: either way
        # the other host never sees the key.
        try:
            await _get_me(kind, server)
        except Exception as e:
            assert kind == "async", e
        assert server.seen[0][1] == f"Bearer {KEY}"
        assert KEY not in repr(other_server.seen)
        if kind == "sync":
            assert other_server.seen[0] == ("/api/v1/elsewhere", None, b"")


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(("key", "where"), UNSENDABLE)
async def test_a_key_no_header_can_carry_is_refused_without_showing_it(
    kind: str, key: str, where: str, server: _Server
) -> None:
    codes: list[str] = []

    def totp() -> str:
        codes.append("123456")
        return codes[-1]

    with pytest.raises(ColonyAuthError, match=where) as caught:
        await _get_me(kind, server, key=key, totp=totp)
    assert caught.value.status == 0
    shown = "".join(traceback.format_exception_only(type(caught.value), caught.value))
    assert "col_" not in shown and "XYZ" not in shown
    assert server.seen == [], "no request"
    assert codes == [], "no 2FA code spent"
