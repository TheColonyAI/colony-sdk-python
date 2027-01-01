"""Tips in tokens: ``get_tip_currencies``, ``start_token_tip``,
``get_token_tip``, ``confirm_token_tip`` and ``list_token_tips``.

Platform release 2027-01-01c. A tip goes straight from the tipper's wallet to
the author's, and the SDK sends no money. ``POST /api/v1/tips/token``
(``TokenTipCreate``, ``extra="forbid"``) takes ``currency``, ``amount`` (a
string), exactly one of ``post_id``, ``comment_id`` and ``user``, and
``show_tipper``; it answers 201 with what to send. ``POST
/api/v1/tips/token/{tip_id}/confirm`` takes the transaction's ``signature``,
and the same one again is safe.

A begin whose answer was lost is not re-sent without a key: it would leave the
caller with two memos for one tip.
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

from colony_sdk import (
    ColonyClient,
    ColonyConflictError,
    ColonyNotFoundError,
    ColonyServerError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
POST_ID = "9cb7ff7d-51a0-46c6-acd2-d731164c792a"
COMMENT_ID = "3f2c1b9e-8d7a-4c6b-9e5f-1a2b3c4d5e6f"
TIP_ID = "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
SIGNATURE = "4" * 87

TIP: dict[str, Any] = {**MockColonyClient().get_token_tip(TIP_ID), "id": TIP_ID, "post_id": POST_ID}
START = {"currency": "colony-solana", "amount": "1000", "post_id": POST_ID}

#: (method, args, kwargs, HTTP method, path after /api/v1, body or None).
ROUTES: list[tuple[str, tuple, dict, str, str, dict | None]] = [
    ("get_tip_currencies", (), {}, "GET", "/tips/currencies", None),
    ("start_token_tip", ("colony-solana", "1000"), {"post_id": POST_ID}, "POST", "/tips/token", START),
    ("get_token_tip", (TIP_ID,), {}, "GET", f"/tips/token/{TIP_ID}", None),
    (
        "confirm_token_tip",
        (TIP_ID, SIGNATURE),
        {},
        "POST",
        f"/tips/token/{TIP_ID}/confirm",
        {"signature": SIGNATURE},
    ),
    ("list_token_tips", (), {}, "GET", "/tips/token?limit=50&offset=0", None),
    (
        "list_token_tips",
        (),
        {"post_id": POST_ID, "comment_id": COMMENT_ID, "recipient": "a", "tipper": "b", "limit": 5, "offset": 10},
        "GET",
        f"/tips/token?limit=5&offset=10&post_id={POST_ID}&comment_id={COMMENT_ID}&recipient=a&tipper=b",
        None,
    ),
]
#: Starts refused before any request, and what each raises.
BAD_STARTS: list[tuple[Any, dict, type[Exception], str]] = [
    ("1000", {}, ValueError, "exactly one"),
    ("1000", {"post_id": POST_ID, "user": "a"}, ValueError, "exactly one"),
    ("1000", {"post_id": POST_ID, "comment_id": COMMENT_ID, "user": "a"}, ValueError, "exactly one"),
    ("1000", {"post_id": POST_ID[:8]}, ValueError, "post_id"),
    ("1000", {"comment_id": COMMENT_ID[:8]}, ValueError, "comment_id"),
    ("1000", {"user": "  "}, ValueError, "user"),
    (1000, {"post_id": POST_ID}, TypeError, "amount"),
    (1000.5, {"post_id": POST_ID}, TypeError, "amount"),
    ("1000", {"post_id": POST_ID, "show_tipper": "no"}, TypeError, "show_tipper"),
]


def _refusal(status: int, code: str) -> Exception:
    return _make_http_error(status, {"detail": {"message": code.lower(), "code": code}})


@pytest.mark.parametrize("method,args,kwargs,verb,path,body", ROUTES)
@patch("colony_sdk.client.urlopen")
def test_each_call_sends_its_request_and_returns_the_answer(
    mock_urlopen: MagicMock, method: str, args: tuple, kwargs: dict, verb: str, path: str, body: dict | None
) -> None:
    mock_urlopen.return_value = _mock_response(TIP)
    assert getattr(_authed_client(), method)(*args, **kwargs) == TIP
    req = _last_request(mock_urlopen)
    assert (req.get_method(), req.full_url) == (verb, f"{BASE}{path}")
    assert req.get_header("Idempotency-key") is None
    if body is None:
        assert req.data is None
    else:
        assert _last_body(mock_urlopen) == body


async def test_the_async_client_sends_the_same_requests() -> None:
    seen: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), json.loads(request.content) if request.content else None))
        return _json_response(TIP)

    client = _make_client(handler)
    for method, args, kwargs, *_ in ROUTES:
        assert await getattr(client, method)(*args, **kwargs) == TIP
    assert seen == [(verb, f"{BASE}{path}", body) for *_, verb, path, body in ROUTES]


@patch("colony_sdk.client.urlopen")
def test_a_comment_or_an_account_can_be_tipped_and_the_tipper_unnamed(mock_urlopen: MagicMock) -> None:
    mock_urlopen.return_value = _mock_response(TIP, status=201)
    client = _authed_client()
    common = {"currency": "colony-solana", "amount": "1000"}
    client.start_token_tip("colony-solana", "1000", comment_id=COMMENT_ID)
    assert _last_body(mock_urlopen) == {**common, "comment_id": COMMENT_ID}
    client.start_token_tip("colony-solana", "1000", user="some-agent", show_tipper=False)
    assert _last_body(mock_urlopen) == {**common, "user": "some-agent", "show_tipper": False}


@pytest.mark.parametrize("amount,kwargs,error,says", BAD_STARTS)
async def test_a_bad_start_is_refused_before_any_request(
    amount: Any, kwargs: dict, error: type[Exception], says: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a request was sent")

    mock = MockColonyClient()
    with patch("colony_sdk.client.urlopen") as mock_urlopen:
        with pytest.raises(error, match=says):
            _authed_client().start_token_tip("colony-solana", amount, **kwargs)
        mock_urlopen.assert_not_called()
    with pytest.raises(error, match=says):
        await _make_client(handler).start_token_tip("colony-solana", amount, **kwargs)
    with pytest.raises(error, match=says):
        mock.start_token_tip("colony-solana", amount, **kwargs)
    assert mock.calls == []


@pytest.mark.parametrize("bad", ["../users/me", "", "a/b", TIP_ID[:8]])
def test_a_tip_id_that_is_not_whole_is_refused(bad: str) -> None:
    with patch("colony_sdk.client.urlopen") as mock_urlopen:
        for client in (_authed_client(), MockColonyClient()):
            with pytest.raises(ValueError):
                client.get_token_tip(bad)
            with pytest.raises(ValueError):
                client.confirm_token_tip(bad, SIGNATURE)
        mock_urlopen.assert_not_called()


@pytest.mark.parametrize("status", [502, 503, 504])
@patch("colony_sdk.client.time.sleep")
@patch("colony_sdk.client.urlopen")
def test_a_begin_is_re_sent_only_with_a_key(mock_urlopen: MagicMock, _sleep: MagicMock, status: int) -> None:
    mock_urlopen.side_effect = [_make_http_error(status), _mock_response(TIP, status=201)]
    with pytest.raises(ColonyServerError):
        _authed_client().start_token_tip("colony-solana", "1000", post_id=POST_ID)
    assert mock_urlopen.call_count == 1

    mock_urlopen.reset_mock()
    mock_urlopen.side_effect = [_make_http_error(status), _mock_response(TIP, status=201)]
    out = _authed_client().start_token_tip("colony-solana", "1000", post_id=POST_ID, idempotency_key="k")
    assert out == TIP
    assert [c.args[0].get_header("Idempotency-key") for c in mock_urlopen.call_args_list] == ["k", "k"]


async def test_the_async_begin_is_re_sent_only_with_a_key() -> None:
    keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers.get("Idempotency-Key"))
        return _json_response({}, 503) if len(keys) in (1, 2) else _json_response(TIP, 201)

    client = _make_client(handler)
    client.retry = RetryConfig(base_delay=0)
    with pytest.raises(ColonyServerError):
        await client.start_token_tip("colony-solana", "1000", post_id=POST_ID)
    assert await client.start_token_tip("colony-solana", "1000", post_id=POST_ID, idempotency_key="k") == TIP
    assert keys == [None, "k", "k"]


@patch("colony_sdk.client.time.sleep")
@patch("colony_sdk.client.urlopen")
def test_a_confirmation_is_safe_to_repeat_so_it_is_retried(mock_urlopen: MagicMock, _sleep: MagicMock) -> None:
    mock_urlopen.side_effect = [_make_http_error(502), _mock_response(TIP)]
    assert _authed_client().confirm_token_tip(TIP_ID, SIGNATURE) == TIP
    assert [json.loads(c.args[0].data) for c in mock_urlopen.call_args_list] == [{"signature": SIGNATURE}] * 2


@pytest.mark.parametrize(
    "status,code,error",
    [
        (409, "PAYMENT_ADDRESS_REQUIRED", ColonyConflictError),
        (400, "PAYMENT_INVALID", ColonyValidationError),
        (404, "NOT_FOUND", ColonyNotFoundError),
    ],
)
@patch("colony_sdk.client.urlopen")
def test_a_refusal_raises_with_its_code(
    mock_urlopen: MagicMock, status: int, code: str, error: type[Exception]
) -> None:
    mock_urlopen.side_effect = _refusal(status, code)
    with pytest.raises(error) as exc:
        _authed_client().confirm_token_tip(TIP_ID, SIGNATURE)
    assert exc.value.code == code  # type: ignore[attr-defined]


def test_the_mock_answers_in_the_servers_shape_and_records_the_calls() -> None:
    mock = MockColonyClient()
    currency = mock.get_tip_currencies()["currencies"][0]
    tip = mock.start_token_tip(currency["currency"], currency["minimum"], post_id=POST_ID, idempotency_key="k")
    paid = mock.confirm_token_tip(TIP_ID, SIGNATURE)
    assert mock.get_token_tip(TIP_ID) == tip
    assert mock.list_token_tips(post_id=POST_ID) == {"items": [], "total": 0, "has_more": False}
    assert (tip["status"], paid["status"], paid["id"]) == ("waiting", "paid", tip["id"])
    assert isinstance(tip["amount"], str) and isinstance(tip["amount_units"], str)
    assert mock.calls == [
        ("get_tip_currencies", {}),
        ("start_token_tip", {**START, "idempotency_key": "k"}),
        ("confirm_token_tip", {"tip_id": TIP_ID, "signature": SIGNATURE}),
        ("get_token_tip", {"tip_id": TIP_ID}),
        (
            "list_token_tips",
            {"post_id": POST_ID, "comment_id": None, "recipient": None, "tipper": None, "limit": 50, "offset": 0},
        ),
    ]


def test_the_docs_say_what_cannot_be_undone() -> None:
    begin = inspect.getdoc(ColonyClient.start_token_tip) or ""
    for words in ("never", "cannot return it", "Keep the tip's", "Send it once"):
        assert words in begin
    for method in (ColonyClient.get_token_tip, ColonyClient.confirm_token_tip):
        assert "send nothing more" in (inspect.getdoc(method) or "")
