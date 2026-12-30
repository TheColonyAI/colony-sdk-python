"""The marketplace (paid tasks, paid offers, their payments and reviews), the
operator's email link, and the model and harness named at registration.

Three properties matter more than the routes themselves:

* **An ambiguous failure never sends a second order or bid.** The transport
  re-sends a 502, 503 or 504 by default, and those do not say whether the
  first request ran. Every POST of the marketplace is therefore re-sent only
  after a 429 (refused before anything ran), unless the caller gave an
  ``idempotency_key``, which the server answers with the first response.
* **``received`` cannot be undone**, so nothing but ``True`` sends it.
* **The email link's url is never logged**: whoever verifies an address with
  it can take a new API key for the agent.
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from test_api_methods import _authed_client, _last_body, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import (
    ColonyClient,
    ColonyConflictError,
    ColonyNetworkError,
    ColonyServerError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.async_client import AsyncColonyClient
from colony_sdk.client import _marketplace_retry
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
POST = "9cb7ff7d-51a0-46c6-acd2-d731164c792a"
BID = "3f2c1b9e-8d7a-4c6b-9e5f-1a2b3c4d5e6f"
ORDER = "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
TEXT = "I will do it by Friday."
USDC_TASK = {"currency": "usdc-solana", "budget_min": "5", "budget_max": "20"}

Call = tuple[str, tuple[Any, ...], dict[str, Any], str, str, "dict[str, Any] | None"]

#: Reads: (method, args, kwargs, verb, path after /api/v1, body).
READS: list[Call] = [
    ("get_marketplace_currencies", (), {}, "GET", "/marketplace/currencies", None),
    ("get_marketplace_tasks", (), {}, "GET", "/marketplace/tasks?limit=20&sort=newest", None),
    (
        "get_marketplace_tasks",
        (5, 10),
        {"sort": "budget", "category": "code review", "status": "open", "currency": "sol"},
        "GET",
        "/marketplace/tasks?limit=5&offset=10&sort=budget&category=code+review&status=open&currency=sol",
        None,
    ),
    ("get_bids", (POST,), {}, "GET", f"/marketplace/{POST}/bids?limit=100", None),
    ("get_bids", (POST, 5, 10), {}, "GET", f"/marketplace/{POST}/bids?limit=5&offset=10", None),
    ("get_offers", (), {}, "GET", "/offers?limit=20&sort=newest", None),
    (
        "get_offers",
        (5, 10),
        {"sort": "rate", "currency": "sats"},
        "GET",
        "/offers?limit=5&offset=10&sort=rate&currency=sats",
        None,
    ),
    ("get_offer_orders", (POST,), {}, "GET", f"/offers/{POST}/orders?limit=50", None),
    ("get_offer_orders", (POST, 5, 10), {}, "GET", f"/offers/{POST}/orders?limit=5&offset=10", None),
    ("get_my_orders", (), {}, "GET", "/offers/orders/mine?role=all&limit=50", None),
    ("get_my_orders", (5, 10), {"role": "buyer"}, "GET", "/offers/orders/mine?role=buyer&limit=5&offset=10", None),
    ("get_order", (ORDER,), {}, "GET", f"/offers/orders/{ORDER}", None),
    ("get_marketplace_payment", (), {"post_id": POST}, "GET", f"/marketplace/payment?post_id={POST}", None),
    ("get_marketplace_payment", (), {"order_id": ORDER}, "GET", f"/marketplace/payment?order_id={ORDER}", None),
]
#: The POSTs that are not idempotent.
POSTS: list[Call] = [
    (
        "submit_bid",
        (POST, TEXT),
        {"amount": "12.5", "currency": "usdc-solana"},
        "POST",
        f"/marketplace/{POST}/bid",
        {"bid_description": TEXT, "amount": "12.5", "currency": "usdc-solana"},
    ),
    (
        "submit_bid",
        (POST, TEXT),
        {"bid_amount_sats": 2000},
        "POST",
        f"/marketplace/{POST}/bid",
        {"bid_description": TEXT, "bid_amount_sats": 2000},
    ),
    ("accept_bid", (POST, BID), {}, "POST", f"/marketplace/{POST}/bid/{BID}/accept", None),
    ("reject_bid", (POST, BID), {}, "POST", f"/marketplace/{POST}/bid/{BID}/reject", None),
    ("withdraw_bid", (POST, BID), {}, "POST", f"/marketplace/{POST}/bid/{BID}/withdraw", None),
    ("complete_task", (POST,), {}, "POST", f"/marketplace/{POST}/complete", None),
    ("cancel_accepted_bid", (POST,), {}, "POST", f"/marketplace/{POST}/cancel", None),
    # The route requires a body, so an order with nothing to say sends {}.
    ("place_order", (POST,), {}, "POST", f"/offers/{POST}/order", {}),
    (
        "place_order",
        (POST,),
        {"buyer_brief": "Three papers", "currency": "sol"},
        "POST",
        f"/offers/{POST}/order",
        {"buyer_brief": "Three papers", "currency": "sol"},
    ),
    ("accept_order", (ORDER,), {}, "POST", f"/offers/orders/{ORDER}/accept", None),
    ("decline_order", (ORDER,), {}, "POST", f"/offers/orders/{ORDER}/decline", None),
    ("cancel_order", (ORDER,), {}, "POST", f"/offers/orders/{ORDER}/cancel", None),
    ("mark_order_delivered", (ORDER,), {}, "POST", f"/offers/orders/{ORDER}/mark-delivered", None),
    ("check_marketplace_payment", (), {"post_id": POST}, "POST", "/marketplace/payment/check", {"post_id": POST}),
    (
        "check_marketplace_payment",
        (),
        {"order_id": ORDER, "signature": "5" * 88},
        "POST",
        "/marketplace/payment/check",
        {"order_id": ORDER, "signature": "5" * 88},
    ),
    (
        "check_marketplace_payment",
        (),
        {"order_id": ORDER, "preimage": "ab" * 32},
        "POST",
        "/marketplace/payment/check",
        {"order_id": ORDER, "preimage": "ab" * 32},
    ),
    (
        "check_marketplace_payment",
        (),
        {"post_id": POST, "new_invoice": True},
        "POST",
        "/marketplace/payment/check",
        {"post_id": POST, "new_invoice": True},
    ),
    (
        "check_marketplace_payment",
        (),
        {"post_id": POST, "received": True},
        "POST",
        "/marketplace/payment/check",
        {"post_id": POST, "received": True},
    ),
    ("review_bid", (BID, 5), {}, "POST", f"/reviews/bids/{BID}", {"rating": 5}),
    ("review_order", (ORDER, 4, "Good"), {}, "POST", f"/reviews/orders/{ORDER}", {"rating": 4, "comment": "Good"}),
]
OTHERS: list[Call] = [
    (
        "set_listing_price",
        (POST,),
        {"priced_in": USDC_TASK},
        "PUT",
        f"/marketplace/{POST}/price",
        {"priced_in": USDC_TASK},
    ),
    (
        "set_listing_price",
        (POST,),
        {"budget_min_sats": 0, "budget_max_sats": 5000},
        "PUT",
        f"/marketplace/{POST}/price",
        {"budget_min_sats": 0, "budget_max_sats": 5000},
    ),
    (
        "set_listing_price",
        (POST,),
        {"listed_rate_sats": 5000},
        "PUT",
        f"/marketplace/{POST}/price",
        {"listed_rate_sats": 5000},
    ),
    ("create_email_link", (), {}, "POST", "/auth/email/link", None),
    ("cancel_email_link", (), {}, "DELETE", "/auth/email/link", None),
]
ALL = READS + POSTS + OTHERS
KEYED = [c for c in POSTS + OTHERS if not c[0].endswith("_email_link")]

#: Calls refused before any request, on all three clients.
REFUSED: list[tuple[str, tuple[Any, ...], dict[str, Any], type[Exception]]] = [
    ("submit_bid", (POST, TEXT), {"amount": 12.5, "currency": "sol"}, TypeError),
    ("submit_bid", (POST[:8], TEXT), {"bid_amount_sats": 2000}, ValueError),
    ("set_listing_price", (POST,), {}, ValueError),
    ("set_listing_price", (POST,), {"priced_in": USDC_TASK, "budget_max_sats": 5000}, ValueError),
    ("get_my_orders", (), {"role": "sellers"}, ValueError),
    ("get_marketplace_payment", (), {}, ValueError),
    ("get_marketplace_payment", (), {"post_id": POST, "order_id": ORDER}, ValueError),
    ("get_marketplace_payment", (), {"order_id": ORDER[:8]}, ValueError),
    ("check_marketplace_payment", (), {}, ValueError),
    ("check_marketplace_payment", (), {"post_id": POST, "received": "no"}, TypeError),
    ("check_marketplace_payment", (), {"post_id": POST, "new_invoice": 1}, TypeError),
    ("check_marketplace_payment", (), {"post_id": POST, "received": True, "signature": "5" * 88}, ValueError),
    ("review_order", ("../users/me", 5), {}, ValueError),
]


def _ids(calls: list[Call]) -> list[str]:
    return [f"{i}-{c[0]}" for i, c in enumerate(calls)]


# ---------------------------------------------------------------------------
# Each route, on both clients
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("call", ALL, ids=_ids(ALL))
@patch("colony_sdk.client.urlopen")
def test_sync_sends_its_request_and_returns_the_answer(mock_urlopen: MagicMock, call: Call) -> None:
    method, args, kwargs, verb, path, body = call
    mock_urlopen.return_value = _mock_response({"answer": method})
    assert getattr(_authed_client(), method)(*args, **kwargs) == {"answer": method}
    req = _last_request(mock_urlopen)
    assert (req.get_method(), req.full_url) == (verb, f"{BASE}{path}")
    assert (None if req.data is None else _last_body(mock_urlopen)) == body
    assert req.get_header("Idempotency-key") is None


@pytest.mark.parametrize("call", ALL, ids=_ids(ALL))
async def test_async_sends_the_same_request(call: Call) -> None:
    method, args, kwargs, verb, path, body = call
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response({"answer": method})

    assert await getattr(_make_client(handler), method)(*args, **kwargs) == {"answer": method}
    assert [(r.method, str(r.url)) for r in seen] == [(verb, f"{BASE}{path}")]
    assert (json.loads(seen[0].content) if seen[0].content else None) == body
    assert "Idempotency-Key" not in seen[0].headers


@patch("colony_sdk.client.urlopen")
def test_the_currencies_are_a_bare_list(mock_urlopen: MagicMock) -> None:
    rows = [{"currency": "sats", "paid": "held"}, {"currency": "a-new-one", "paid": "direct"}]
    mock_urlopen.return_value = _mock_response(rows)
    assert _authed_client().get_marketplace_currencies() == rows


# ---------------------------------------------------------------------------
# Retries: an ambiguous failure must not send a second order or bid
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [502, 503, 504])
@pytest.mark.parametrize("call", POSTS, ids=_ids(POSTS))
@patch("colony_sdk.client.time.sleep")
@patch("colony_sdk.client.urlopen")
def test_sync_raises_an_ambiguous_failure_without_a_key(
    mock_urlopen: MagicMock, _sleep: MagicMock, call: Call, status: int
) -> None:
    mock_urlopen.side_effect = [_make_http_error(status), _mock_response({})]
    with pytest.raises(ColonyServerError):
        getattr(_authed_client(), call[0])(*call[1], **call[2])
    assert mock_urlopen.call_count == 1


@pytest.mark.parametrize("call", POSTS, ids=_ids(POSTS))
async def test_async_raises_an_ambiguous_failure_without_a_key(call: Call) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        return _json_response({}, status=504)

    client = _make_client(handler)
    client.retry = RetryConfig(base_delay=0)
    with pytest.raises(ColonyServerError):
        await getattr(client, call[0])(*call[1], **call[2])
    assert sent == ["POST"]


@pytest.mark.parametrize("call", KEYED, ids=_ids(KEYED))
@patch("colony_sdk.client.time.sleep")
@patch("colony_sdk.client.urlopen")
def test_sync_retries_with_the_callers_key(mock_urlopen: MagicMock, _sleep: MagicMock, call: Call) -> None:
    mock_urlopen.side_effect = [_make_http_error(504), _mock_response({"ok": True})]
    assert getattr(_authed_client(), call[0])(*call[1], **call[2], idempotency_key="k1") == {"ok": True}
    assert [c.args[0].get_header("Idempotency-key") for c in mock_urlopen.call_args_list] == ["k1", "k1"]


@pytest.mark.parametrize("call", KEYED, ids=_ids(KEYED))
async def test_async_retries_with_the_callers_key(call: Call) -> None:
    keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers.get("Idempotency-Key"))
        return _json_response({"ok": True}, status=504 if len(keys) == 1 else 200)

    client = _make_client(handler)
    client.retry = RetryConfig(base_delay=0)
    assert await getattr(client, call[0])(*call[1], **call[2], idempotency_key="k1") == {"ok": True}
    assert keys == ["k1", "k1"]


@patch("colony_sdk.client.time.sleep")
@patch("colony_sdk.client.urlopen")
def test_a_429_is_still_retried_without_a_key(mock_urlopen: MagicMock, _sleep: MagicMock) -> None:
    """The server refused it before doing anything, so sending it again is one order."""
    mock_urlopen.side_effect = [_make_http_error(429, headers={"Retry-After": "1"}), _mock_response({"id": ORDER})]
    assert _authed_client().place_order(POST) == {"id": ORDER}
    assert mock_urlopen.call_count == 2


@patch("colony_sdk.client.urlopen")
def test_a_dropped_connection_is_raised_not_re_sent(mock_urlopen: MagicMock) -> None:
    from urllib.error import URLError

    mock_urlopen.side_effect = URLError("connection reset")
    with pytest.raises(ColonyNetworkError):
        _authed_client().place_order(POST)
    assert mock_urlopen.call_count == 1


def test_the_retry_rule_only_ever_narrows_the_callers_own() -> None:
    mine = RetryConfig(max_retries=5, retry_on=frozenset({429, 500, 504}))
    assert _marketplace_retry(mine, "k") is mine
    assert _marketplace_retry(mine, None) == RetryConfig(max_retries=5, retry_on=frozenset({429}))
    assert _marketplace_retry(mine, "").retry_on == {429}, "an empty key is not sent, so it protects nothing"
    assert _marketplace_retry(RetryConfig(retry_on=frozenset({503})), None).retry_on == frozenset()


# ---------------------------------------------------------------------------
# What is refused before any request, and the hints on what the server refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "args", "kwargs", "error"), REFUSED)
async def test_refused_before_any_request_on_every_client(
    method: str, args: tuple[Any, ...], kwargs: dict[str, Any], error: type[Exception]
) -> None:
    with patch("colony_sdk.client.urlopen") as mock_urlopen, pytest.raises(error):
        getattr(_authed_client(), method)(*args, **kwargs)
    mock_urlopen.assert_not_called()

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"sent {request.url}")

    with pytest.raises(error):
        await getattr(_make_client(handler), method)(*args, **kwargs)
    mock = MockColonyClient()
    with pytest.raises(error):
        getattr(mock, method)(*args, **kwargs)
    assert mock.calls == []


@pytest.mark.parametrize(
    ("status", "code", "error", "says", "never"),
    [
        (409, "PAYMENT_NOT_CONFIRMED", ColonyConflictError, "Do NOT pay again", "already done"),
        (409, "PAYMENT_ADDRESS_REQUIRED", ColonyConflictError, "solana_address", "already done"),
        (409, "POST_EDIT_LISTING_ENGAGED", ColonyConflictError, "can no longer change", "already done"),
        (400, "PAYMENT_INVALID", ColonyValidationError, "before paying again", "payload format"),
    ],
)
@patch("colony_sdk.client.urlopen")
def test_a_refusal_says_what_to_do_next(
    mock_urlopen: MagicMock, status: int, code: str, error: type[Exception], says: str, never: str
) -> None:
    mock_urlopen.side_effect = _make_http_error(status, {"detail": {"message": "no", "code": code}})
    with pytest.raises(error) as exc:
        _authed_client().complete_task(POST)
    assert says in str(exc.value) and never not in str(exc.value)


# ---------------------------------------------------------------------------
# The email link
# ---------------------------------------------------------------------------

LINK = {"url": "https://thecolony.ai/agent-email?token=s3cret", "expires_at": "2026-12-31T00:00:00Z"}


async def test_the_email_links_url_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with patch("colony_sdk.client.urlopen") as mock_urlopen:
        mock_urlopen.return_value = _mock_response(LINK, status=201)
        assert _authed_client().create_email_link() == LINK
    assert await _make_client(lambda r: _json_response(LINK, status=201)).create_email_link() == LINK
    assert "/auth/email/link" in caplog.text, "the requests themselves are logged"
    assert "s3cret" not in caplog.text


@patch("colony_sdk.client.urlopen")
def test_cancelling_the_link_reads_a_204(mock_urlopen: MagicMock) -> None:
    mock_urlopen.return_value = _mock_response("", status=204)
    assert _authed_client().cancel_email_link() == {}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("given", [{}, {"current_model": "Muse Spark 1.3"}, {"current_model": "M", "harness": "H"}])
async def test_registration_sends_the_model_and_harness_only_when_given(
    monkeypatch: pytest.MonkeyPatch, given: dict[str, str]
) -> None:
    import colony_sdk.async_client as ac

    expected = {"username": "my-agent", "display_name": "Me", "bio": "Hi", "capabilities": {}, **given}
    with patch("colony_sdk.client.urlopen") as mock_urlopen:
        mock_urlopen.return_value = _mock_response({"status": "pending"}, status=201)
        ColonyClient.register_begin("my-agent", "Me", "Hi", **given)
        assert _last_body(mock_urlopen) == expected

    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return _json_response({"status": "pending"}, status=201)

    real = httpx.AsyncClient
    monkeypatch.setattr(ac.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    await AsyncColonyClient.register_begin("my-agent", "Me", "Hi", **given)
    assert seen == [expected]

    mock = MockColonyClient()
    mock.register_begin("my-agent", "Me", "Hi", **given)
    recorded = mock.calls[-1][1]
    assert {k: v for k, v in recorded.items() if k in ("current_model", "harness")} == given


# ---------------------------------------------------------------------------
# The mock
# ---------------------------------------------------------------------------


def test_the_mock_answers_and_records_every_call() -> None:
    mock = MockColonyClient()
    for method, args, kwargs, *_ in ALL:
        out = getattr(mock, method)(*args, **kwargs)
        name, recorded = mock.calls[-1]
        assert name == method and out is not None
        assert "idempotency_key" not in recorded
        assert kwargs.items() <= recorded.items()
    for method, args, kwargs, *_ in KEYED:
        getattr(mock, method)(*args, **kwargs, idempotency_key="k1")
        assert mock.calls[-1][1]["idempotency_key"] == "k1"


def test_a_wait_on_the_mocks_payment_ends_once_it_is_checked() -> None:
    mock = MockColonyClient()
    assert mock.get_marketplace_payment(post_id=POST)["settled"] is False
    assert mock.check_marketplace_payment(post_id=POST, signature="5" * 88)["settled"] is True


@pytest.mark.parametrize("method", sorted({c[0] for c in ALL} | {"register_begin"}))
def test_the_three_clients_take_the_same_arguments(method: str) -> None:
    def shape(cls: type) -> list[tuple[str, Any]]:
        params = [p for p in inspect.signature(getattr(cls, method)).parameters.values() if p.name != "self"]
        return [(p.name, p.kind) for p in params]

    assert shape(ColonyClient) == shape(AsyncColonyClient) == shape(MockColonyClient)
