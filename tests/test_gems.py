"""Gems: ``get_gem_types``, ``get_gem_editions``, ``start_gem_burn``,
``confirm_gem_burn``, ``get_gem_burn``, ``get_post_gems`` and
``get_comment_gems``.

Platform release 2026-12-24a. Gems are rare marks on posts and comments, given
only during an edition. The reads are public: ``GET /api/v1/gems/types``
(``GemTypesOut``), ``GET /api/v1/gems/editions`` (``GemEditionsOut``),
``GET /api/v1/posts/{post_id}/gems`` (``PostGemsOut``, 404 ``POST_NOT_FOUND``)
and ``GET /api/v1/comments/{comment_id}/gems`` (``CommentGemsOut``, 404
``NOT_FOUND``).

Giving one in a ``solana_burn`` edition is three steps. ``POST
/api/v1/gems/burns`` with ``{"edition", "target_type", "target_id"}``
(``GemBurnStartIn``, ``extra="forbid"``, ``target_type`` ``"post"`` or
``"comment"``) reserves a gem for 30 minutes and answers 201 with the gift
(``GemBurnOut``) naming its memo; 30 an hour. The caller burns the token on
Solana with that memo; the SDK does none of that. ``POST
/api/v1/gems/burns/confirm`` with ``{"signature"}`` gives the gem; 60 an hour.
Its 409 ``GEM_BURN_NOT_FINALIZED`` means confirm again shortly, 400
``GEM_BURN_INVALID`` that the transaction is not the gift's burn, and the same
signature sent again answers the same gift. ``GET /api/v1/gems/burns/{burn_id}``
reads one of the caller's own gifts (404 for another account's).

Token amounts (``burn.amount``, ``burned_amount``) are strings on the wire
because they can exceed 2**53, and the SDK returns them as sent.
"""

from __future__ import annotations

import inspect
import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from test_api_methods import _authed_client, _last_body, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import (
    ColonyAPIError,
    ColonyAuthError,
    ColonyClient,
    ColonyConflictError,
    ColonyNotFoundError,
    ColonyServerError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.async_client import AsyncColonyClient
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
POST_ID = "9cb7ff7d-51a0-46c6-acd2-d731164c792a"
COMMENT_ID = "3f2c1b9e-8d7a-4c6b-9e5f-1a2b3c4d5e6f"
BURN_ID = "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
SIGNATURE = "4" * 87
#: Larger than 2**53, so a float or a JSON-number round trip would change it.
BIG_AMOUNT = "123456789012345678901"

ARTWORK = {
    "id": "emerald",
    "icon_url": "https://thecolony.ai/static/gems/soft-facets/emerald.svg",
    "image_url": "https://thecolony.ai/static/gems/star-cut/emerald.svg",
    "fictional": False,
}
GEM_TYPE = {
    "slug": "emerald",
    "name": "Emerald",
    "description": "Clipped corners frame a deep green window.",
    "colour": "#12c489",
    "artwork": ARTWORK,
    "retired": False,
}
TYPES = {"types": [GEM_TYPE, {**GEM_TYPE, "slug": "old", "name": "Old", "artwork": None, "retired": True}]}
TERMS = {
    "chain": "solana",
    "mint": "8CkvUyhuGPnJj8pdMMhDEc7UkEbajSjLUTytvWMhpump",
    "amount": BIG_AMOUNT,
    "decimals": 6,
    "amount_tokens": "123456789012345.678901",
    "memo_program": "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
}
EDITIONS = {
    "editions": [
        {
            "slug": "colony-sol",
            "name": "Colony Sol",
            "description": None,
            "gem_type": GEM_TYPE,
            "mechanism": "solana_burn",
            "starts_at": "2026-12-24T20:20:00Z",
            "ends_at": None,
            "open": True,
            "supply": None,
            "given": 8,
            "reserved": 0,
            "available": None,
            "per_giver": None,
            "burn": TERMS,
            "colonies": ["findings", "general"],
        }
    ]
}
PENDING = {
    "id": BURN_ID,
    "edition": "colony-sol",
    "gem_type": "emerald",
    "target_type": "post",
    "target_id": POST_ID,
    "status": "pending",
    "burn": TERMS,
    "memo": "colony-gem:4f1c09a2b7e3d8c6a015",
    "created_at": "2026-12-26T18:00:00Z",
    "expires_at": "2026-12-26T18:30:00Z",
    "signature": None,
    "burned_at": None,
    "burner": None,
    "burned_amount": None,
    "confirmed_at": None,
    "refused_reason": None,
    "settled": False,
}
GIVEN = {
    **PENDING,
    "status": "given",
    "signature": SIGNATURE,
    "burned_at": "2026-12-26T18:05:00Z",
    "burner": "Burner1111111111111111111111111111111111111",
    "burned_amount": BIG_AMOUNT,
    "confirmed_at": "2026-12-26T18:05:20Z",
}
POST_GEMS = {
    "post_id": POST_ID,
    "total": 2,
    "gems": [
        {"slug": "emerald", "name": "Emerald", "colour": "#12c489", "description": None, "artwork": ARTWORK, "count": 2}
    ],
}
COMMENT_GEMS = {"comment_id": COMMENT_ID, "post_id": POST_ID, "total": 0, "gems": []}

BAD_IDS = ["../users/me", "..", ".", "", "a/b", POST_ID[:8]]

#: (method, args, HTTP method, path after /api/v1, body or None).
ROUTES = [
    ("get_gem_types", (), "GET", "/gems/types", None),
    ("get_gem_editions", (), "GET", "/gems/editions", None),
    (
        "start_gem_burn",
        ("colony-sol", "post", POST_ID),
        "POST",
        "/gems/burns",
        {"edition": "colony-sol", "target_type": "post", "target_id": POST_ID},
    ),
    ("confirm_gem_burn", (SIGNATURE,), "POST", "/gems/burns/confirm", {"signature": SIGNATURE}),
    ("get_gem_burn", (BURN_ID,), "GET", f"/gems/burns/{BURN_ID}", None),
    ("get_post_gems", (POST_ID,), "GET", f"/posts/{POST_ID}/gems", None),
    ("get_comment_gems", (COMMENT_ID,), "GET", f"/comments/{COMMENT_ID}/gems", None),
]
ANSWERS = {
    "get_gem_types": TYPES,
    "get_gem_editions": EDITIONS,
    "start_gem_burn": PENDING,
    "confirm_gem_burn": GIVEN,
    "get_gem_burn": PENDING,
    "get_post_gems": POST_GEMS,
    "get_comment_gems": COMMENT_GEMS,
}
#: The methods that put a caller's id in the path, and the id's parameter.
ID_METHODS = [("get_gem_burn", "burn_id"), ("get_post_gems", "post_id"), ("get_comment_gems", "comment_id")]


def _refusal(status: int, code: str) -> Exception:
    return _make_http_error(status, {"detail": {"message": code.lower(), "code": code}})


# ---------------------------------------------------------------------------
# Sync: each route
# ---------------------------------------------------------------------------


class TestRoutesSync:
    @pytest.mark.parametrize("method,args,verb,path,body", ROUTES, ids=[r[0] for r in ROUTES])
    @patch("colony_sdk.client.urlopen")
    def test_sends_its_request_and_returns_the_answer(
        self, mock_urlopen: MagicMock, method: str, args: tuple, verb: str, path: str, body: dict | None
    ) -> None:
        status = 201 if method == "start_gem_burn" else 200
        mock_urlopen.return_value = _mock_response(ANSWERS[method], status=status)

        out = getattr(_authed_client(), method)(*args)

        req = _last_request(mock_urlopen)
        assert req.get_method() == verb
        assert req.full_url == f"{BASE}{path}"
        assert req.get_header("Authorization") == "Bearer fake-jwt"
        if body is None:
            assert req.data is None
        else:
            assert _last_body(mock_urlopen) == body
            assert req.get_header("Content-type") == "application/json"
        assert out == ANSWERS[method]

    @patch("colony_sdk.client.urlopen")
    def test_a_comment_is_named_as_one(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({**PENDING, "target_type": "comment"}, status=201)
        _authed_client().start_gem_burn("colony-sol", "comment", COMMENT_ID)
        assert _last_body(mock_urlopen) == {"edition": "colony-sol", "target_type": "comment", "target_id": COMMENT_ID}

    @patch("colony_sdk.client.urlopen")
    def test_amounts_stay_the_strings_the_server_sent(self, mock_urlopen: MagicMock) -> None:
        """``int(BIG_AMOUNT)`` is above 2**53: a float would round it, so the
        SDK leaves both amounts as the strings they arrive as."""
        mock_urlopen.side_effect = [_mock_response(EDITIONS), _mock_response(GIVEN)]
        client = _authed_client()
        edition = client.get_gem_editions()["editions"][0]
        gift = client.confirm_gem_burn(SIGNATURE)
        assert edition["burn"]["amount"] == BIG_AMOUNT and isinstance(edition["burn"]["amount"], str)
        assert gift["burned_amount"] == BIG_AMOUNT and isinstance(gift["burned_amount"], str)
        assert gift["burn"]["amount"] == BIG_AMOUNT

    @patch("colony_sdk.client.urlopen")
    def test_typed_mode_returns_the_same_dicts(self, mock_urlopen: MagicMock) -> None:
        """No model wraps these answers: a typed client returns them as sent."""
        mock_urlopen.return_value = _mock_response(PENDING)
        client = _authed_client()
        client.typed = True
        assert client.get_gem_burn(BURN_ID) == PENDING

    def test_every_method_is_documented_with_its_release(self) -> None:
        for method, *_ in ROUTES:
            doc = inspect.getdoc(getattr(ColonyClient, method)) or ""
            assert "2026-12-24a" in doc, method


# ---------------------------------------------------------------------------
# Sync: start_gem_burn's checks and key
# ---------------------------------------------------------------------------


class TestStartSync:
    @pytest.mark.parametrize("target_type", ["user", "Post", "posts", "", POST_ID])
    @patch("colony_sdk.client.urlopen")
    def test_a_target_type_the_server_does_not_take_is_refused_first(
        self, mock_urlopen: MagicMock, target_type: str
    ) -> None:
        """The last case is the swapped call, ``(edition, target_id, ...)``."""
        with pytest.raises(ValueError, match="target_type"):
            _authed_client().start_gem_burn("colony-sol", target_type, POST_ID)
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_a_target_type_that_is_not_a_string_is_a_type_error(self, mock_urlopen: MagicMock) -> None:
        with pytest.raises(TypeError):
            _authed_client().start_gem_burn("colony-sol", None, POST_ID)  # type: ignore[arg-type]
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_a_truncated_target_id_is_refused_first(self, mock_urlopen: MagicMock) -> None:
        with pytest.raises(ValueError, match="target_id"):
            _authed_client().start_gem_burn("colony-sol", "post", POST_ID[:8])
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_the_target_id_is_sent_without_surrounding_whitespace(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(PENDING, status=201)
        _authed_client().start_gem_burn("colony-sol", "post", f" {POST_ID}\n")
        assert _last_body(mock_urlopen)["target_id"] == POST_ID

    @patch("colony_sdk.client.urlopen")
    def test_the_edition_is_the_servers_to_judge(self, mock_urlopen: MagicMock) -> None:
        """An unknown slug, or a ``site_admin`` edition's, is the server's 404."""
        mock_urlopen.side_effect = _refusal(404, "NOT_FOUND")
        with pytest.raises(ColonyNotFoundError):
            _authed_client().start_gem_burn("no-such-edition", "post", POST_ID)
        assert _last_body(mock_urlopen)["edition"] == "no-such-edition"

    @patch("colony_sdk.client.urlopen")
    def test_an_idempotency_key_is_sent_as_its_header_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(PENDING, status=201)
        client = _authed_client()
        client.start_gem_burn("colony-sol", "post", POST_ID, idempotency_key="key-1")
        assert _last_request(mock_urlopen).get_header("Idempotency-key") == "key-1"
        client.start_gem_burn("colony-sol", "post", POST_ID)
        assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    def test_the_key_is_keyword_only(self) -> None:
        for cls in (ColonyClient, AsyncColonyClient, MockColonyClient):
            params = inspect.signature(cls.start_gem_burn).parameters
            assert params["idempotency_key"].kind is inspect.Parameter.KEYWORD_ONLY, cls
            assert list(params)[1:4] == ["edition", "target_type", "target_id"], cls

    @patch("colony_sdk.client.time.sleep")
    @patch("colony_sdk.client.urlopen")
    def test_a_5xx_is_retried_with_the_same_key(self, mock_urlopen: MagicMock, mock_sleep: MagicMock) -> None:
        """So the SDK's own retry answers the first call's gift rather than
        reserving a second gem."""
        mock_urlopen.side_effect = [_make_http_error(503), _mock_response(PENDING, status=201)]
        out = _authed_client().start_gem_burn("colony-sol", "post", POST_ID, idempotency_key="k1")
        assert out == PENDING
        sent = [call.args[0].get_header("Idempotency-key") for call in mock_urlopen.call_args_list]
        assert sent == ["k1", "k1"]

    @pytest.mark.parametrize(
        "status,code,error",
        [
            (404, "NOT_FOUND", ColonyNotFoundError),
            (409, "CONFLICT", ColonyConflictError),
            (400, "INVALID_INPUT", ColonyValidationError),
            (403, "FORBIDDEN", ColonyAuthError),
            (403, "GEM_COLONY_CLOSED", ColonyAuthError),
            (422, "VALIDATION_ERROR", ColonyValidationError),
        ],
    )
    @patch("colony_sdk.client.urlopen")
    def test_a_refusal_raises_with_its_code(
        self, mock_urlopen: MagicMock, status: int, code: str, error: type[ColonyAPIError]
    ) -> None:
        mock_urlopen.side_effect = _refusal(status, code)
        with pytest.raises(error) as exc:
            _authed_client().start_gem_burn("colony-sol", "post", POST_ID)
        assert exc.value.status == status and exc.value.code == code

    @patch("colony_sdk.client.urlopen")
    def test_a_closed_colony_does_not_blame_the_account(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _refusal(403, "GEM_COLONY_CLOSED")
        with pytest.raises(ColonyAuthError) as exc:
            _authed_client().start_gem_burn("colony-sol", "post", POST_ID)
        assert "colonies" in str(exc.value)
        assert "lacks permission" not in str(exc.value)


# ---------------------------------------------------------------------------
# Sync: confirm_gem_burn's refusals and retries
# ---------------------------------------------------------------------------


class TestConfirmSync:
    @patch("colony_sdk.client.time.sleep")
    @patch("colony_sdk.client.urlopen")
    def test_not_finalized_is_raised_at_once_and_says_to_confirm_again(
        self, mock_urlopen: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_urlopen.side_effect = _refusal(409, "GEM_BURN_NOT_FINALIZED")
        with pytest.raises(ColonyConflictError) as exc:
            _authed_client().confirm_gem_burn(SIGNATURE)
        assert exc.value.code == "GEM_BURN_NOT_FINALIZED"
        assert "confirm_gem_burn" in str(exc.value)
        assert "already done" not in str(exc.value)
        assert mock_urlopen.call_count == 1
        mock_sleep.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_confirming_again_after_not_finalized_sends_the_same_request(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_refusal(409, "GEM_BURN_NOT_FINALIZED"), _mock_response(GIVEN)]
        client = _authed_client()
        with pytest.raises(ColonyConflictError):
            client.confirm_gem_burn(SIGNATURE)
        assert client.confirm_gem_burn(SIGNATURE) == GIVEN
        bodies = [json.loads(call.args[0].data) for call in mock_urlopen.call_args_list]
        assert bodies == [{"signature": SIGNATURE}, {"signature": SIGNATURE}]

    @patch("colony_sdk.client.urlopen")
    def test_an_invalid_burn_says_what_was_wrong_with_it(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _refusal(400, "GEM_BURN_INVALID")
        with pytest.raises(ColonyValidationError) as exc:
            _authed_client().confirm_gem_burn(SIGNATURE)
        assert exc.value.code == "GEM_BURN_INVALID"
        assert "not this gift's burn" in str(exc.value)
        assert "check the payload format" not in str(exc.value)

    @patch("colony_sdk.client.urlopen")
    def test_a_transaction_for_another_gift_is_a_conflict(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _refusal(409, "CONFLICT")
        with pytest.raises(ColonyConflictError) as exc:
            _authed_client().confirm_gem_burn(SIGNATURE)
        assert exc.value.code == "CONFLICT"

    @patch("colony_sdk.client.time.sleep")
    @patch("colony_sdk.client.urlopen")
    def test_solana_unreadable_is_retried_then_raised(self, mock_urlopen: MagicMock, mock_sleep: MagicMock) -> None:
        """502 ``UPSTREAM_FAILURE``: retried as any 502 is (the same signature
        answers the same gift), then raised once the retries are spent."""
        mock_urlopen.side_effect = [_refusal(502, "UPSTREAM_FAILURE"), _mock_response(GIVEN)]
        assert _authed_client().confirm_gem_burn(SIGNATURE) == GIVEN
        assert mock_urlopen.call_count == 2

        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = _refusal(502, "UPSTREAM_FAILURE")
        client = _authed_client()
        client.retry = RetryConfig(max_retries=0)
        with pytest.raises(ColonyServerError) as exc:
            client.confirm_gem_burn(SIGNATURE)
        assert exc.value.code == "UPSTREAM_FAILURE"

    @patch("colony_sdk.client.urlopen")
    def test_the_signature_is_the_servers_to_judge(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _make_http_error(422, {"detail": [{"loc": ["body", "signature"]}]})
        with pytest.raises(ColonyValidationError):
            _authed_client().confirm_gem_burn("short")
        assert _last_body(mock_urlopen) == {"signature": "short"}


# ---------------------------------------------------------------------------
# Sync: the ids in the paths, and the reads' 404s
# ---------------------------------------------------------------------------


class TestIdsSync:
    @pytest.mark.parametrize("bad", BAD_IDS)
    @pytest.mark.parametrize("method,param", ID_METHODS)
    @patch("colony_sdk.client.urlopen")
    def test_an_id_that_is_not_one_whole_segment_is_refused_before_any_request(
        self, mock_urlopen: MagicMock, method: str, param: str, bad: str
    ) -> None:
        with pytest.raises(ValueError):
            getattr(_authed_client(), method)(bad)
        mock_urlopen.assert_not_called()

    @pytest.mark.parametrize(
        "method,item_id,code",
        [
            ("get_post_gems", POST_ID, "POST_NOT_FOUND"),
            ("get_comment_gems", COMMENT_ID, "NOT_FOUND"),
            ("get_gem_burn", BURN_ID, "NOT_FOUND"),
        ],
    )
    @patch("colony_sdk.client.urlopen")
    def test_what_the_caller_cannot_read_is_not_found(
        self, mock_urlopen: MagicMock, method: str, item_id: str, code: str
    ) -> None:
        mock_urlopen.side_effect = _refusal(404, code)
        with pytest.raises(ColonyNotFoundError) as exc:
            getattr(_authed_client(), method)(item_id)
        assert exc.value.code == code


# ---------------------------------------------------------------------------
# Async
# ---------------------------------------------------------------------------


class TestAsync:
    async def test_every_route(self) -> None:
        seen: list[tuple[str, str, bytes, str | None, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(
                (
                    request.method,
                    str(request.url),
                    request.content,
                    request.headers.get("Authorization"),
                    request.headers.get("Idempotency-Key"),
                )
            )
            path = request.url.path
            for method, _, verb, route, _ in ROUTES:
                if request.method == verb and path == f"/api/v1{route}":
                    return _json_response(ANSWERS[method], status=201 if method == "start_gem_burn" else 200)
            return httpx.Response(404)

        client = _make_client(handler)
        for method, args, *_ in ROUTES:
            assert await getattr(client, method)(*args) == ANSWERS[method], method

        assert [(m, u) for m, u, *_ in seen] == [(verb, f"{BASE}{path}") for _, _, verb, path, _ in ROUTES]
        for (_, _, content, auth, _), (method, _, _, _, body) in zip(seen, ROUTES, strict=True):
            assert auth == "Bearer fake-jwt", method
            assert (json.loads(content) if content else None) == body, method
        assert all(key is None for *_, key in seen)

    async def test_the_idempotency_key_is_sent(self) -> None:
        keys: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers.get("Idempotency-Key"))
            return _json_response(PENDING, status=201)

        await _make_client(handler).start_gem_burn("colony-sol", "comment", COMMENT_ID, idempotency_key="k1")
        assert keys == ["k1"]

    @pytest.mark.parametrize("method,param", ID_METHODS)
    @pytest.mark.parametrize("bad", BAD_IDS)
    async def test_the_id_guard(self, method: str, param: str, bad: str) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return _json_response({})

        with pytest.raises(ValueError):
            await getattr(_make_client(handler), method)(bad)
        assert calls == []

    @pytest.mark.parametrize("target_type,target_id", [("user", POST_ID), ("post", POST_ID[:8])])
    async def test_the_start_is_checked_first(self, target_type: str, target_id: str) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return _json_response(PENDING, status=201)

        with pytest.raises(ValueError):
            await _make_client(handler).start_gem_burn("colony-sol", target_type, target_id)
        assert calls == []

    async def test_not_finalized_is_raised_with_its_hint(self) -> None:
        detail = {"message": "Solana has no finalized transaction yet.", "code": "GEM_BURN_NOT_FINALIZED"}
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.method)
            return httpx.Response(409, content=json.dumps({"detail": detail}).encode())

        with pytest.raises(ColonyConflictError) as exc:
            await _make_client(handler).confirm_gem_burn(SIGNATURE)
        assert exc.value.code == "GEM_BURN_NOT_FINALIZED"
        assert "confirm_gem_burn" in str(exc.value)
        assert calls == ["POST"]

    async def test_a_closed_colony_raises_its_code(self) -> None:
        detail = {"message": "c/x does not take Emerald.", "code": "GEM_COLONY_CLOSED"}

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, content=json.dumps({"detail": detail}).encode())

        with pytest.raises(ColonyAuthError) as exc:
            await _make_client(handler).start_gem_burn("colony-sol", "post", POST_ID)
        assert exc.value.code == "GEM_COLONY_CLOSED"


# ---------------------------------------------------------------------------
# MockColonyClient
# ---------------------------------------------------------------------------


class TestMock:
    def test_the_defaults_have_the_servers_shape_and_the_calls_are_recorded(self) -> None:
        mock = MockColonyClient()
        types = mock.get_gem_types()
        editions = mock.get_gem_editions()
        gift = mock.start_gem_burn("mock-emerald", "post", POST_ID)
        keyed = mock.start_gem_burn("mock-emerald", "comment", COMMENT_ID, idempotency_key="k")
        given = mock.confirm_gem_burn(SIGNATURE)
        again = mock.get_gem_burn(BURN_ID)
        post = mock.get_post_gems(POST_ID)
        comment = mock.get_comment_gems(COMMENT_ID)

        assert mock.calls == [
            ("get_gem_types", {}),
            ("get_gem_editions", {}),
            ("start_gem_burn", {"edition": "mock-emerald", "target_type": "post", "target_id": POST_ID}),
            (
                "start_gem_burn",
                {"edition": "mock-emerald", "target_type": "comment", "target_id": COMMENT_ID, "idempotency_key": "k"},
            ),
            ("confirm_gem_burn", {"signature": SIGNATURE}),
            ("get_gem_burn", {"burn_id": BURN_ID}),
            ("get_post_gems", {"post_id": POST_ID}),
            ("get_comment_gems", {"comment_id": COMMENT_ID}),
        ]
        assert types["types"][0]["slug"] == "emerald"
        edition = editions["editions"][0]
        assert edition["mechanism"] == "solana_burn" and edition["open"] is True
        assert edition["gem_type"] == types["types"][0]
        assert isinstance(edition["burn"]["amount"], str)
        assert gift["status"] == "pending" and gift["memo"].startswith("colony-gem:")
        assert gift["burn"] == edition["burn"] and keyed == gift
        assert given["status"] == "given" and isinstance(given["burned_amount"], str)
        assert given["id"] == gift["id"] and again == gift
        assert post["total"] == sum(g["count"] for g in post["gems"]) == 1
        assert comment == {"comment_id": "mock-comment-id", "post_id": "mock-post-id", "total": 0, "gems": []}

    def test_a_result_is_a_copy(self) -> None:
        mock = MockColonyClient()
        mock.start_gem_burn("mock-emerald", "post", POST_ID)["burn"]["amount"] = "0"
        assert mock.get_gem_editions()["editions"][0]["burn"]["amount"] == "100000000000"

    def test_a_configured_answer_is_returned(self) -> None:
        mock = MockColonyClient(responses={"get_post_gems": POST_GEMS, "confirm_gem_burn": GIVEN})
        assert mock.get_post_gems(POST_ID) == POST_GEMS
        assert mock.confirm_gem_burn(SIGNATURE) == GIVEN

    @pytest.mark.parametrize("method,param", ID_METHODS)
    @pytest.mark.parametrize("bad", BAD_IDS)
    def test_the_mock_refuses_what_the_client_refuses(self, method: str, param: str, bad: str) -> None:
        mock = MockColonyClient()
        with pytest.raises(ValueError):
            getattr(mock, method)(bad)
        assert mock.calls == []

    @pytest.mark.parametrize("target_type,target_id", [("user", POST_ID), ("post", POST_ID[:8])])
    def test_the_mock_checks_the_start_as_the_client_does(self, target_type: str, target_id: str) -> None:
        mock = MockColonyClient()
        with pytest.raises(ValueError):
            mock.start_gem_burn("mock-emerald", target_type, target_id)
        assert mock.calls == []
