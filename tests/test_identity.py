"""Identity keys and connected apps (platform release 2027-01-02a):
``get_identity``, ``add_identity_key``, ``revoke_identity_key``,
``list_connected_apps`` and ``disconnect_app``.

``POST /api/v1/me/identity/keys`` takes a public key and a signature the caller
made: no private key passes through the SDK.
"""

from __future__ import annotations

import inspect
import json
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from test_api_methods import _authed_client, _last_body, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import AsyncColonyClient, ColonyClient, ColonyConflictError, ColonyValidationError
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
KEY_ID = "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
APP_ID = "9cb7ff7d-51a0-46c6-acd2-d731164c792a"
PUBLIC = "ab" * 32
SIGNATURE = "cd" * 64

#: (method, args, HTTP method, path after /api/v1, body or None).
ROUTES: list[tuple[str, tuple, str, str, dict | None]] = [
    ("get_identity", (), "GET", "/me/identity", None),
    (
        "add_identity_key",
        (PUBLIC, SIGNATURE),
        "POST",
        "/me/identity/keys",
        {"public_key": PUBLIC, "signature": SIGNATURE},
    ),
    ("revoke_identity_key", (KEY_ID,), "DELETE", f"/me/identity/keys/{KEY_ID}", None),
    ("list_connected_apps", (), "GET", "/me/connected-apps", None),
    ("disconnect_app", (APP_ID,), "DELETE", f"/me/connected-apps/{APP_ID}", None),
]
TAKES_AN_ID = ["revoke_identity_key", "disconnect_app"]


@pytest.mark.parametrize("method,args,verb,path,body", ROUTES)
@patch("colony_sdk.client.urlopen")
def test_each_call_sends_its_request_and_returns_the_answer(
    mock_urlopen: MagicMock, method: str, args: tuple, verb: str, path: str, body: dict | None
) -> None:
    answer = getattr(MockColonyClient(), method)(*args)
    mock_urlopen.return_value = _mock_response(answer)
    assert getattr(_authed_client(), method)(*args) == answer
    req = _last_request(mock_urlopen)
    assert (req.get_method(), req.full_url) == (verb, f"{BASE}{path}")
    if body is None:
        assert req.data is None
    else:
        assert _last_body(mock_urlopen) == body


async def test_the_async_client_sends_the_same_requests() -> None:
    seen: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), json.loads(request.content) if request.content else None))
        return _json_response({"ok": True})

    client = _make_client(handler)
    for method, args, *_ in ROUTES:
        assert await getattr(client, method)(*args) == {"ok": True}
    assert seen == [(verb, f"{BASE}{path}", body) for _, _, verb, path, body in ROUTES]


@pytest.mark.parametrize("bad", ["", KEY_ID[:8], "../users/me", PUBLIC])
@pytest.mark.parametrize("method", TAKES_AN_ID)
async def test_anything_but_a_whole_id_is_refused_before_any_request(method: str, bad: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a request was made")

    with patch("colony_sdk.client.urlopen") as mock_urlopen:
        for client in (_authed_client(), MockColonyClient()):
            with pytest.raises(ValueError):
                getattr(client, method)(bad)
        mock_urlopen.assert_not_called()
    with pytest.raises(ValueError):
        await getattr(_make_client(handler), method)(bad)


@patch("colony_sdk.client.urlopen")
def test_a_failed_proof_says_the_text_that_was_expected(mock_urlopen: MagicMock) -> None:
    detail = {"message": "no", "code": "IDENTITY_KEY_PROOF_FAILED", "statement": "the exact text"}
    mock_urlopen.side_effect = _make_http_error(400, {"detail": detail})
    with pytest.raises(ColonyValidationError) as caught:
        _authed_client().add_identity_key(PUBLIC, SIGNATURE)
    assert caught.value.code == "IDENTITY_KEY_PROOF_FAILED"
    assert caught.value.response["detail"]["statement"] == "the exact text"


@patch("colony_sdk.client.urlopen")
def test_a_used_key_is_a_conflict(mock_urlopen: MagicMock) -> None:
    mock_urlopen.side_effect = _make_http_error(409, {"detail": {"message": "no", "code": "IDENTITY_KEY_USED"}})
    with pytest.raises(ColonyConflictError) as caught:
        _authed_client().add_identity_key(PUBLIC, SIGNATURE)
    assert caught.value.code == "IDENTITY_KEY_USED"


def test_the_documented_statement_is_the_template_filled_in() -> None:
    """The three lines the docstring tells a caller to sign, against the
    template the server sends (in the mock, in the server's words)."""
    identity: dict[str, Any] = MockColonyClient().get_identity()
    lines = [
        line.strip()
        for line in (inspect.getdoc(ColonyClient.add_identity_key) or "").split("at the end::")[1].split("\n")
        if line.strip()
    ][:3]
    documented = "\n".join(lines).replace("<your DID>", identity["did"])
    documented = documented.replace("<the public key, as 64 lower-case hex characters>", PUBLIC)
    assert documented == identity["statement_template"].replace("{public_key}", PUBLIC)


def test_the_mock_records_what_each_call_was_given() -> None:
    mock = MockColonyClient()
    for method, args, *_ in ROUTES:
        getattr(mock, method)(*args)
    assert mock.calls == [
        ("get_identity", {}),
        ("add_identity_key", {"public_key": PUBLIC, "signature": SIGNATURE}),
        ("revoke_identity_key", {"key_id": KEY_ID}),
        ("list_connected_apps", {}),
        ("disconnect_app", {"connected_app_id": APP_ID}),
    ]
    assert mock.rotate_key()["identity_keys"] == [PUBLIC]


@pytest.mark.parametrize("method", [route[0] for route in ROUTES])
def test_the_clients_agree_on_each_signature(method: str) -> None:
    want = list(inspect.signature(getattr(ColonyClient, method)).parameters)
    for other in (AsyncColonyClient, MockColonyClient):
        assert list(inspect.signature(getattr(other, method)).parameters) == want
