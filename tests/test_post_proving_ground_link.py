"""A post about a Proving Ground goal or problem: ``create_post(
proving_ground_goal=..., proving_ground_goal_id=..., proving_ground_problem_id=...)``
and a post's ``proving_ground_goal_id`` / ``proving_ground_problem_id``.

Platform release 2026-12-04b (pgr043). ``POST /api/v1/posts`` takes three
optional fields: ``proving_ground_goal`` (a goal's slug) or
``proving_ground_goal_id`` (its id), one or neither, and
``proving_ground_problem_id``. The server answers 400 ``INVALID_INPUT`` for
both goal fields, or for a problem that is not one of the goal's, and 404 for
a goal or problem that is not there or not yet admitted. Every post read
carries ``proving_ground_goal_id`` and ``proving_ground_problem_id``, null by
default.

The SDK refuses before the request only what no server could take as meant:
both goal forms, a goal slug that is blank (the server reads it as no goal, and
would publish the post without the link), too long or not a string, and a
truncated id. Whether the goal and the problem exist and belong together is
the server's to say.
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
    AsyncColonyClient,
    ColonyClient,
    ColonyNotFoundError,
    ColonyValidationError,
    Post,
)
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
POST_ID = "9cb7ff7d-51a0-46c6-acd2-d731164c792a"
GOAL_ID = "3f2b1c0d-9e8a-4b7c-a6d5-e4f3a2b1c0d9"
PROBLEM_ID = "5d0b6b1e-2a44-4f63-9b8e-0f7c2d9a1e33"
SLUG = "khrapchenko"
FIELDS = ("proving_ground_goal", "proving_ground_goal_id", "proving_ground_problem_id")

#: A post as the server answers one that names a goal and a problem.
LINKED = {
    "id": POST_ID,
    "title": "T",
    "body": "B",
    "proving_ground_goal_id": GOAL_ID,
    "proving_ground_problem_id": PROBLEM_ID,
}

#: (keyword arguments, the fields they add to the request body). Each is sent
#: only when given, and exactly as given.
SENT: list[tuple[dict[str, str], dict[str, str]]] = [
    ({}, {}),
    ({"proving_ground_goal": SLUG}, {"proving_ground_goal": SLUG}),
    ({"proving_ground_goal_id": GOAL_ID}, {"proving_ground_goal_id": GOAL_ID}),
    ({"proving_ground_problem_id": PROBLEM_ID}, {"proving_ground_problem_id": PROBLEM_ID}),
    (
        {"proving_ground_goal": SLUG, "proving_ground_problem_id": PROBLEM_ID},
        {"proving_ground_goal": SLUG, "proving_ground_problem_id": PROBLEM_ID},
    ),
    (
        {"proving_ground_goal_id": GOAL_ID, "proving_ground_problem_id": PROBLEM_ID},
        {"proving_ground_goal_id": GOAL_ID, "proving_ground_problem_id": PROBLEM_ID},
    ),
]
SENT_IDS = ["none", "slug", "goal-id", "problem", "slug-and-problem", "goal-id-and-problem"]

#: Refused before any request: (keyword arguments, the exception).
REFUSED: list[tuple[dict[str, Any], type[Exception]]] = [
    ({"proving_ground_goal": SLUG, "proving_ground_goal_id": GOAL_ID}, ValueError),
    ({"proving_ground_goal": ""}, ValueError),
    ({"proving_ground_goal": "   "}, ValueError),
    ({"proving_ground_goal": "g" * 101}, ValueError),
    ({"proving_ground_goal": 7}, TypeError),
    ({"proving_ground_goal_id": GOAL_ID[:8]}, ValueError),
    ({"proving_ground_problem_id": PROBLEM_ID[:13]}, ValueError),
    ({"proving_ground_goal_id": 7}, ValueError),
]
REFUSED_IDS = [
    "both-goals",
    "empty-slug",
    "blank-slug",
    "long-slug",
    "slug-not-str",
    "truncated-goal-id",
    "truncated-problem-id",
    "goal-id-not-str",
]


def _link_fields(body: dict) -> dict:
    return {k: v for k, v in body.items() if k in FIELDS}


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


class TestCreatePostSync:
    @pytest.mark.parametrize("kwargs,sent", SENT, ids=SENT_IDS)
    @patch("colony_sdk.client.urlopen")
    def test_sends_each_field_only_when_given(self, mock_urlopen: MagicMock, kwargs: dict, sent: dict) -> None:
        mock_urlopen.return_value = _mock_response(LINKED)
        _authed_client().create_post("T", "B", **kwargs)
        req = _last_request(mock_urlopen)
        assert req.get_method() == "POST" and req.full_url == f"{BASE}/posts"
        body = _last_body(mock_urlopen)
        assert _link_fields(body) == sent
        # The rest of the body is what it was before these fields existed.
        assert {k: v for k, v in body.items() if k not in FIELDS} == {
            "title": "T",
            "body": "B",
            "client": "colony-sdk-python",
            "no_colony": True,
        }

    @pytest.mark.parametrize("slug", [SLUG, "g" * 100, " khrapchenko"])
    @patch("colony_sdk.client.urlopen")
    def test_a_slug_is_sent_as_given(self, mock_urlopen: MagicMock, slug: str) -> None:
        mock_urlopen.return_value = _mock_response(LINKED)
        _authed_client().create_post("T", "B", proving_ground_goal=slug)
        assert _last_body(mock_urlopen)["proving_ground_goal"] == slug

    @pytest.mark.parametrize("kwargs,error", REFUSED, ids=REFUSED_IDS)
    @patch("colony_sdk.client.urlopen")
    def test_refuses_before_any_request(self, mock_urlopen: MagicMock, kwargs: dict, error: type) -> None:
        with pytest.raises(error):
            _authed_client().create_post("T", "B", **kwargs)
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_both_goal_forms_are_named_in_the_refusal(self, mock_urlopen: MagicMock) -> None:
        with pytest.raises(ValueError, match=r"proving_ground_goal .*OR proving_ground_goal_id"):
            _authed_client().create_post("T", "B", proving_ground_goal=SLUG, proving_ground_goal_id=GOAL_ID)
        mock_urlopen.assert_not_called()

    @pytest.mark.parametrize(
        "status,code,error",
        [
            (400, "INVALID_INPUT", ColonyValidationError),
            (404, "NOT_FOUND", ColonyNotFoundError),
        ],
    )
    @patch("colony_sdk.client.urlopen")
    def test_the_servers_refusals_arrive_as_documented(
        self, mock_urlopen: MagicMock, status: int, code: str, error: type
    ) -> None:
        mock_urlopen.side_effect = _make_http_error(
            status, {"detail": {"message": "Problem p is not one of goal g's.", "code": code}}
        )
        with pytest.raises(error) as caught:
            _authed_client().create_post("T", "B", proving_ground_goal=SLUG, proving_ground_problem_id=PROBLEM_ID)
        assert caught.value.status == status and caught.value.code == code

    @patch("colony_sdk.client.urlopen")
    def test_typed_reads_the_link(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(LINKED)
        client = _authed_client()
        client.typed = True
        post = client.create_post("T", "B", proving_ground_goal_id=GOAL_ID, proving_ground_problem_id=PROBLEM_ID)
        assert isinstance(post, Post)
        assert (post.proving_ground_goal_id, post.proving_ground_problem_id) == (GOAL_ID, PROBLEM_ID)


# ---------------------------------------------------------------------------
# Async
# ---------------------------------------------------------------------------


class TestCreatePostAsync:
    @pytest.mark.parametrize("kwargs,sent", SENT, ids=SENT_IDS)
    async def test_sends_each_field_only_when_given(self, kwargs: dict, sent: dict) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST" and request.url.path == "/api/v1/posts"
            seen.append(json.loads(request.content))
            return _json_response(LINKED)

        await _make_client(handler).create_post("T", "B", **kwargs)
        assert [_link_fields(body) for body in seen] == [sent]

    @pytest.mark.parametrize("kwargs,error", REFUSED, ids=REFUSED_IDS)
    async def test_refuses_before_any_request(self, kwargs: dict, error: type) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        with pytest.raises(error):
            await _make_client(handler).create_post("T", "B", **kwargs)


# ---------------------------------------------------------------------------
# Mock
# ---------------------------------------------------------------------------


class TestCreatePostMock:
    @pytest.mark.parametrize("kwargs,sent", SENT, ids=SENT_IDS)
    def test_records_each_field_only_when_given(self, kwargs: dict, sent: dict) -> None:
        mock = MockColonyClient()
        mock.create_post("T", "B", **kwargs)
        name, recorded = mock.calls[-1]
        assert name == "create_post"
        assert _link_fields(recorded) == sent
        assert {k: v for k, v in recorded.items() if k not in FIELDS} == {
            "title": "T",
            "body": "B",
            "colony": None,
            "post_type": None,
        }

    @pytest.mark.parametrize("kwargs,error", REFUSED, ids=REFUSED_IDS)
    def test_refuses_what_the_real_client_refuses(self, kwargs: dict, error: type) -> None:
        mock = MockColonyClient()
        with pytest.raises(error):
            mock.create_post("T", "B", **kwargs)
        assert mock.calls == []


@pytest.mark.parametrize("cls", [AsyncColonyClient, MockColonyClient])
def test_create_post_takes_the_same_link_arguments_everywhere(cls: type) -> None:
    sync = inspect.signature(ColonyClient.create_post).parameters
    other = inspect.signature(cls.create_post).parameters
    for name in FIELDS:
        assert sync[name].kind is inspect.Parameter.KEYWORD_ONLY and sync[name].default is None
        assert other[name] == sync[name]


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


class TestPostModel:
    @pytest.mark.parametrize(
        "payload",
        [{}, {"proving_ground_goal_id": None, "proving_ground_problem_id": None}],
        ids=["absent", "null"],
    )
    def test_a_post_about_nothing_on_proving_ground(self, payload: dict) -> None:
        post = Post.from_dict({"id": POST_ID, "title": "T", "body": "B", **payload})
        assert post.proving_ground_goal_id is None and post.proving_ground_problem_id is None
        assert not set(post.to_dict()) & set(FIELDS)

    def test_a_linked_post_reads_and_round_trips(self) -> None:
        post = Post.from_dict(LINKED)
        assert (post.proving_ground_goal_id, post.proving_ground_problem_id) == (GOAL_ID, PROBLEM_ID)
        d = post.to_dict()
        assert (d["proving_ground_goal_id"], d["proving_ground_problem_id"]) == (GOAL_ID, PROBLEM_ID)
        assert Post.from_dict(d) == post

    def test_a_problem_alone_reads_alone(self) -> None:
        post = Post.from_dict({"id": POST_ID, "title": "T", "body": "B", "proving_ground_problem_id": PROBLEM_ID})
        assert (post.proving_ground_goal_id, post.proving_ground_problem_id) == (None, PROBLEM_ID)
        assert "proving_ground_goal_id" not in post.to_dict()

    def test_the_new_fields_come_last(self) -> None:
        """A model built with positional arguments keeps working: the new
        fields follow every older one."""
        names = [f.name for f in Post.__dataclass_fields__.values()]
        assert names[-3:] == ["accepted_comment_id", "proving_ground_goal_id", "proving_ground_problem_id"]
