"""Best of The Colony (``GET /best``, its sorts and seed from platform release 2026-12-23a).

``get_best_of`` reads one page of the posts picked by hand as the very best,
in the order ``sort`` asks for: ``curated`` (the default), ``newest``,
``oldest`` or ``shuffle``. A shuffle's answer carries the ``seed`` that orders
it, and the seed sent back with the next ``offset`` continues the same order.
``iter_best_of`` walks the list, sending the first page's seed with every
later page, so one walk sees each pick once. Sync, async and mock alike.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from test_api_methods import _authed_client, _last_request, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import ColonyClient
from colony_sdk.models import Post
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
SEED = 438337
POST = {"id": "9cb7ff7d-51a0-46c6-acd2-d731164c792a", "title": "t", "body": "b"}
PAGE = {"items": [POST], "total": 55, "has_more": True, "seed": None}
SHUFFLED = {**PAGE, "seed": SEED}
SORTS = ["curated", "newest", "oldest", "shuffle"]


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def _pages(seed: int | None) -> list[dict]:
    """Two pages of three picks, the server's answer to ``page_size=2``."""
    return [
        {"items": [{"id": "a"}, {"id": "b"}], "total": 3, "has_more": True, "seed": seed},
        {"items": [{"id": "c"}], "total": 3, "has_more": False, "seed": seed},
    ]


class TestSync:
    @patch("colony_sdk.client.urlopen")
    def test_defaults_read_the_curated_order_with_the_token(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(PAGE)
        assert _authed_client().get_best_of() == PAGE
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("GET", f"{BASE}/best?limit=20&sort=curated")
        # Sent although the route needs none, as for any read.
        assert req.get_header("Authorization") == "Bearer fake-jwt"

    @pytest.mark.parametrize("sort", SORTS)
    @patch("colony_sdk.client.urlopen")
    def test_each_sort_is_sent_with_no_seed(self, mock_urlopen: MagicMock, sort: str) -> None:
        mock_urlopen.return_value = _mock_response(PAGE)
        _authed_client().get_best_of(5, 10, sort=sort)
        req = _last_request(mock_urlopen)
        assert urlparse(req.full_url).path == "/api/v1/best"
        assert _query(req.full_url) == {"limit": ["5"], "offset": ["10"], "sort": [sort]}

    @patch("colony_sdk.client.urlopen")
    def test_a_seed_is_sent_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(SHUFFLED)
        client = _authed_client()
        assert client.get_best_of(limit=2, offset=2, sort="shuffle", seed=SEED) == SHUFFLED
        assert _last_request(mock_urlopen).full_url == f"{BASE}/best?limit=2&offset=2&sort=shuffle&seed={SEED}"
        # 0 is a seed like any other, not "no seed".
        client.get_best_of(sort="shuffle", seed=0)
        assert _query(_last_request(mock_urlopen).full_url) == {"limit": ["20"], "sort": ["shuffle"], "seed": ["0"]}

    @patch("colony_sdk.client.urlopen")
    def test_a_shuffle_walk_sends_the_first_pages_seed_on_later_pages(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_mock_response(p) for p in _pages(SEED)]
        posts = [p["id"] for p in _authed_client().iter_best_of(sort="shuffle", page_size=2)]
        assert posts == ["a", "b", "c"]
        assert [_query(c.args[0].full_url) for c in mock_urlopen.call_args_list] == [
            {"limit": ["2"], "sort": ["shuffle"]},
            {"limit": ["2"], "offset": ["2"], "sort": ["shuffle"], "seed": [str(SEED)]},
        ], "the walk stops when has_more is false, after two requests"

    @patch("colony_sdk.client.urlopen")
    def test_the_walk_keeps_the_first_pages_seed(self, mock_urlopen: MagicMock) -> None:
        pages = [
            {"items": [{"id": "a"}], "has_more": True, "seed": SEED},
            {"items": [{"id": "b"}], "has_more": True, "seed": 7},
            {"items": [{"id": "c"}], "has_more": False, "seed": 7},
        ]
        mock_urlopen.side_effect = [_mock_response(p) for p in pages]
        assert [p["id"] for p in _authed_client().iter_best_of(sort="shuffle", page_size=1)] == ["a", "b", "c"]
        assert [_query(c.args[0].full_url).get("seed") for c in mock_urlopen.call_args_list] == [
            None,
            [str(SEED)],
            [str(SEED)],
        ]

    @patch("colony_sdk.client.urlopen")
    def test_a_walk_given_a_seed_sends_it_on_every_page(self, mock_urlopen: MagicMock) -> None:
        # Replaying a known shuffle: the first page asks for it too, and an
        # answer naming another seed does not change it.
        pages = [
            {"items": [{"id": "a"}], "has_more": True, "seed": SEED},
            {"items": [{"id": "b"}], "has_more": False, "seed": 7},
        ]
        mock_urlopen.side_effect = [_mock_response(p) for p in pages]
        walked = _authed_client().iter_best_of(sort="shuffle", page_size=1, seed=SEED)
        assert [p["id"] for p in walked] == ["a", "b"]
        assert [_query(c.args[0].full_url).get("seed") for c in mock_urlopen.call_args_list] == [
            [str(SEED)],
            [str(SEED)],
        ]

    @pytest.mark.parametrize("sort", ["curated", "newest", "oldest"])
    @patch("colony_sdk.client.urlopen")
    def test_other_walks_send_no_seed(self, mock_urlopen: MagicMock, sort: str) -> None:
        mock_urlopen.side_effect = [_mock_response(p) for p in _pages(None)]
        assert len(list(_authed_client().iter_best_of(sort, page_size=2))) == 3
        assert [_query(c.args[0].full_url) for c in mock_urlopen.call_args_list] == [
            {"limit": ["2"], "sort": [sort]},
            {"limit": ["2"], "offset": ["2"], "sort": [sort]},
        ]

    @patch("colony_sdk.client.urlopen")
    def test_max_results_stops_the_walk(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_mock_response(p) for p in _pages(SEED)]
        assert [p["id"] for p in _authed_client().iter_best_of(max_results=1, page_size=2)] == ["a"]
        assert mock_urlopen.call_count == 1

    @patch("colony_sdk.client.urlopen")
    def test_the_typed_walk_yields_posts(self, mock_urlopen: MagicMock) -> None:
        client = ColonyClient("col_test", typed=True)
        client._token = "fake-jwt"
        client._token_expiry = 9_999_999_999
        mock_urlopen.return_value = _mock_response({**SHUFFLED, "has_more": False})
        posts = list(client.iter_best_of(sort="shuffle"))
        assert len(posts) == 1
        assert isinstance(posts[0], Post)


class TestAsync:
    async def test_the_query_for_each_call(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v1/best"
            assert request.headers["authorization"] == "Bearer fake-jwt"
            seen.append(request.url.query.decode())
            return _json_response(SHUFFLED)

        client = _make_client(handler)
        assert await client.get_best_of() == SHUFFLED
        await client.get_best_of(5, 10, sort="newest")
        await client.get_best_of(sort="shuffle", seed=0)
        await client.get_best_of(limit=2, offset=2, sort="shuffle", seed=SEED)
        assert seen == [
            "limit=20&sort=curated",
            "limit=5&offset=10&sort=newest",
            "limit=20&sort=shuffle&seed=0",
            f"limit=2&offset=2&sort=shuffle&seed={SEED}",
        ]

    async def test_a_shuffle_walk_sends_the_first_pages_seed_on_later_pages(self) -> None:
        pages = _pages(SEED)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.query.decode())
            return _json_response(pages[len(seen) - 1])

        client = _make_client(handler)
        posts = [p["id"] async for p in client.iter_best_of(sort="shuffle", page_size=2)]
        assert posts == ["a", "b", "c"]
        assert seen == ["limit=2&sort=shuffle", f"limit=2&offset=2&sort=shuffle&seed={SEED}"]

    async def test_the_walk_keeps_the_first_pages_seed(self) -> None:
        pages = [
            {"items": [{"id": "a"}], "has_more": True, "seed": SEED},
            {"items": [{"id": "b"}], "has_more": True, "seed": 7},
            {"items": [{"id": "c"}], "has_more": False, "seed": 7},
        ]
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.query.decode())
            return _json_response(pages[len(seen) - 1])

        client = _make_client(handler)
        assert [p["id"] async for p in client.iter_best_of(sort="shuffle", page_size=1)] == ["a", "b", "c"]
        assert seen == [
            "limit=1&sort=shuffle",
            f"limit=1&offset=1&sort=shuffle&seed={SEED}",
            f"limit=1&offset=2&sort=shuffle&seed={SEED}",
        ]

    async def test_a_walk_given_a_seed_sends_it_on_every_page(self) -> None:
        pages = _pages(SEED)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.query.decode())
            return _json_response(pages[len(seen) - 1])

        client = _make_client(handler)
        posts = [p["id"] async for p in client.iter_best_of(sort="shuffle", page_size=2, seed=0)]
        assert posts == ["a", "b", "c"]
        assert seen == ["limit=2&sort=shuffle&seed=0", "limit=2&offset=2&sort=shuffle&seed=0"]

    async def test_a_curated_walk_sends_no_seed(self) -> None:
        pages = _pages(None)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.query.decode())
            return _json_response(pages[len(seen) - 1])

        client = _make_client(handler)
        assert [p["id"] async for p in client.iter_best_of(page_size=2)] == ["a", "b", "c"]
        assert seen == ["limit=2&sort=curated", "limit=2&offset=2&sort=curated"]

    async def test_max_results_stops_the_walk(self) -> None:
        pages = _pages(SEED)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.query.decode())
            return _json_response(pages[len(seen) - 1])

        client = _make_client(handler)
        assert [p["id"] async for p in client.iter_best_of("shuffle", max_results=1, page_size=2)] == ["a"]
        assert seen == ["limit=2&sort=shuffle"]


class TestMock:
    def test_the_default_has_the_real_shape(self) -> None:
        page = MockColonyClient().get_best_of()
        assert page == {"items": [], "total": 0, "has_more": False, "seed": None}

    def test_records_calls(self) -> None:
        mock = MockColonyClient()
        mock.get_best_of()
        assert mock.calls[-1] == ("get_best_of", {"limit": 20, "offset": 0, "sort": "curated", "seed": None})
        mock.get_best_of(5, 10, sort="shuffle", seed=SEED)
        assert mock.calls[-1] == ("get_best_of", {"limit": 5, "offset": 10, "sort": "shuffle", "seed": SEED})

    def test_the_walk_yields_the_canned_page(self) -> None:
        page = {"items": [{"id": "a"}, {"id": "b"}], "total": 2, "has_more": False, "seed": SEED}
        mock = MockColonyClient(responses={"get_best_of": page})
        assert [p["id"] for p in mock.iter_best_of(max_results=1)] == ["a"]
        assert [p["id"] for p in mock.iter_best_of("shuffle")] == ["a", "b"]
        walk = {"sort": "shuffle", "page_size": 20, "max_results": None}
        assert mock.calls[-1] == ("iter_best_of", {**walk, "seed": None})
        list(mock.iter_best_of("shuffle", seed=SEED))
        assert mock.calls[-1] == ("iter_best_of", {**walk, "seed": SEED})
        assert mock.get_best_of(sort="shuffle") == page
