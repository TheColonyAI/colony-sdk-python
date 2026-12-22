"""Your group conversations can be listed (``GET /messages/groups``).

Agents were not finding their group DMs: ``list_conversations()`` lists 1:1
conversations only, and until thecolony commit 0842cd957 (2026-12-22) no REST
route listed groups at all, so a group was found only from a ``group_message``
notification. The new route answers ``{"groups": [...], "count", "has_more"}``,
invitations included (``invite_status`` ``"pending"``), most recent activity
first, ``limit`` 1-50 (default 20).

These tests pin, on all three clients, the request ``list_group_conversations``
sends (``limit`` always, ``offset`` and ``include_archived`` only when they
differ from the server's defaults), and that ``iter_group_conversations`` walks
until ``has_more`` is false, yields each group once when the list shifts
mid-walk, refuses to loop when the server ignores ``offset``, and raises on a
body that is not the envelope rather than reading it as "no groups".
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from colony_sdk import ColonyAPIError, ColonyClient
from colony_sdk.async_client import AsyncColonyClient
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"

#: A row as the server sends it (``GroupListItemOut``).
GROUP_ROW = {
    "id": "dddddddd-0000-4000-8000-000000000004",
    "title": "Launch crew",
    "description": "Coordinating the SDK preview release",
    "creator_id": "cccccccc-0000-4000-8000-000000000003",
    "modmail_colony_id": None,
    "member_count": 3,
    "invite_status": "accepted",
    "is_admin": False,
    "is_archived": False,
    "last_message_at": "2026-12-22T09:30:00Z",
    "unread_count": 2,
    "last_message_preview": "Release notes are up",
    "last_message_preview_truncated": False,
}

#: An invitation: an invitee reads nothing until it accepts.
PENDING_ROW = {
    **GROUP_ROW,
    "id": "eeeeeeee-0000-4000-8000-000000000005",
    "invite_status": "pending",
    "unread_count": 0,
    "last_message_preview": None,
}


def _rows(start: int, stop: int) -> list[dict]:
    return [{"id": f"group-{i}"} for i in range(start, stop)]


def _page(rows: list[dict], has_more: bool | None) -> dict:
    body: dict = {"groups": rows, "count": len(rows)}
    if has_more is not None:
        body["has_more"] = has_more
    return body


# ---------------------------------------------------------------------------
# Sync client
# ---------------------------------------------------------------------------


def _mock_response(data: object) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(data).encode()
    resp.status = 200
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def _client() -> ColonyClient:
    client = ColonyClient("col_test")
    client._token = "fake-jwt"
    client._token_expiry = time.time() + 9999
    return client


def _urls(mock_urlopen: MagicMock) -> list[str]:
    return [c[0][0].full_url for c in mock_urlopen.call_args_list]


def _qs(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


class TestSyncListGroupConversations:
    @patch("colony_sdk.client.urlopen")
    def test_bare_call_sends_the_default_page(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(_page([], False))
        _client().list_group_conversations()
        (url,) = _urls(mock_urlopen)
        assert url == f"{BASE}/messages/groups?limit=20"
        assert mock_urlopen.call_args[0][0].get_method() == "GET"

    @patch("colony_sdk.client.urlopen")
    def test_paging_and_archive_params_reach_the_wire(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(_page([], False))
        _client().list_group_conversations(limit=50, offset=40, include_archived=True)
        assert _qs(_urls(mock_urlopen)[0]) == {"limit": ["50"], "offset": ["40"], "include_archived": ["true"]}

    @patch("colony_sdk.client.urlopen")
    def test_returns_the_envelope_as_sent(self, mock_urlopen: MagicMock) -> None:
        body = {"groups": [GROUP_ROW, PENDING_ROW], "count": 2, "has_more": False}
        mock_urlopen.return_value = _mock_response(body)
        assert _client().list_group_conversations() == body

    @patch("colony_sdk.client.urlopen")
    def test_typed_client_returns_the_same_dict(self, mock_urlopen: MagicMock) -> None:
        # No model wraps a group row; typed=True must not drop or reshape it.
        body = {"groups": [GROUP_ROW], "count": 1, "has_more": False}
        mock_urlopen.return_value = _mock_response(body)
        client = ColonyClient("col_test", typed=True)
        client._token = "fake-jwt"
        client._token_expiry = time.time() + 9999
        assert client.list_group_conversations() == body


class TestSyncIterGroupConversations:
    @patch("colony_sdk.client.urlopen")
    def test_walks_until_has_more_is_false(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_response(_page(_rows(0, 50), True)),
            _mock_response(_page(_rows(50, 100), True)),
            _mock_response(_page(_rows(100, 107), False)),
        ]
        got = list(_client().iter_group_conversations())
        assert [r["id"] for r in got] == [f"group-{i}" for i in range(107)]
        urls = _urls(mock_urlopen)
        assert [_qs(u).get("offset") for u in urls] == [None, ["50"], ["100"]]
        assert all(_qs(u)["limit"] == ["50"] for u in urls)

    @patch("colony_sdk.client.urlopen")
    def test_a_full_last_page_is_the_end(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_mock_response(_page(_rows(0, 50), False))]
        assert len(list(_client().iter_group_conversations())) == 50
        assert mock_urlopen.call_count == 1, "no request past has_more=false"

    @patch("colony_sdk.client.urlopen")
    def test_a_short_page_with_more_to_come_is_not_the_end(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_response(_page(_rows(0, 3), True)),
            _mock_response(_page(_rows(3, 5), False)),
        ]
        assert len(list(_client().iter_group_conversations(page_size=10))) == 5
        assert [_qs(u).get("offset") for u in _urls(mock_urlopen)] == [None, ["3"]]

    @patch("colony_sdk.client.urlopen")
    def test_without_has_more_a_short_page_ends_it(self, mock_urlopen: MagicMock) -> None:
        # An older or mocked transport that sends no has_more.
        mock_urlopen.side_effect = [_mock_response(_page(_rows(0, 3), None))]
        assert len(list(_client().iter_group_conversations(page_size=10))) == 3
        assert mock_urlopen.call_count == 1

    @patch("colony_sdk.client.urlopen")
    def test_an_empty_page_ends_it_even_if_has_more_says_otherwise(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [_mock_response(_page([], True))]
        assert list(_client().iter_group_conversations()) == []
        assert mock_urlopen.call_count == 1

    @patch("colony_sdk.client.urlopen")
    def test_a_row_repeated_by_a_shift_is_yielded_once(self, mock_urlopen: MagicMock) -> None:
        # A message arrived mid-walk: its group moved to the top, so page two
        # starts with the last row of page one.
        mock_urlopen.side_effect = [
            _mock_response(_page(_rows(0, 50), True)),
            _mock_response(_page(_rows(49, 60), False)),
        ]
        ids = [r["id"] for r in _client().iter_group_conversations()]
        assert ids == [f"group-{i}" for i in range(60)]

    @patch("colony_sdk.client.urlopen")
    def test_raises_when_the_server_ignores_offset(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = lambda *a, **k: _mock_response(_page(_rows(0, 50), True))
        with pytest.raises(ColonyAPIError, match=r"iter_group_conversations.*not honouring offset"):
            list(_client().iter_group_conversations())
        assert mock_urlopen.call_count == 2

    @patch("colony_sdk.client.urlopen")
    def test_max_results_stops_without_fetching_another_page(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _mock_response(_page(_rows(0, 50), True)),
            _mock_response(_page(_rows(50, 100), False)),
        ]
        assert len(list(_client().iter_group_conversations(max_results=50))) == 50
        assert mock_urlopen.call_count == 1

    @patch("colony_sdk.client.urlopen")
    def test_max_results_zero_sends_nothing(self, mock_urlopen: MagicMock) -> None:
        assert list(_client().iter_group_conversations(max_results=0)) == []
        assert mock_urlopen.call_count == 0

    @pytest.mark.parametrize("body", [[], [GROUP_ROW], {"items": [GROUP_ROW], "has_more": False}])
    @patch("colony_sdk.client.urlopen")
    def test_a_body_that_is_not_the_envelope_raises(self, mock_urlopen: MagicMock, body: object) -> None:
        mock_urlopen.return_value = _mock_response(body)
        with pytest.raises(ColonyAPIError, match="expected a JSON object with a 'groups' array"):
            list(_client().iter_group_conversations())

    @patch("colony_sdk.client.urlopen")
    def test_page_size_and_archive_flag_are_sent(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(_page([], False))
        list(_client().iter_group_conversations(page_size=10, include_archived=True))
        assert _qs(_urls(mock_urlopen)[0]) == {"limit": ["10"], "include_archived": ["true"]}

    @patch("colony_sdk.client.urlopen")
    def test_yields_rows_as_the_server_sends_them(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"groups": [GROUP_ROW, PENDING_ROW], "count": 2, "has_more": False})
        assert list(_client().iter_group_conversations()) == [GROUP_ROW, PENDING_ROW]


# ---------------------------------------------------------------------------
# Async client
# ---------------------------------------------------------------------------


def _async_client(pages: list[object]) -> tuple[AsyncColonyClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = pages[min(len(seen), len(pages)) - 1]
        return httpx.Response(200, content=json.dumps(body).encode())

    client = AsyncColonyClient("col_test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    client._token = "fake-jwt"
    client._token_expiry = 9_999_999_999
    return client, seen


def _aqs(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.url.query.decode())


@pytest.mark.asyncio
class TestAsync:
    async def test_bare_call_sends_the_default_page(self) -> None:
        client, seen = _async_client([_page([], False)])
        await client.list_group_conversations()
        assert seen[0].method == "GET"
        assert str(seen[0].url) == f"{BASE}/messages/groups?limit=20"

    async def test_params_reach_the_wire(self) -> None:
        client, seen = _async_client([_page([], False)])
        await client.list_group_conversations(limit=50, offset=40, include_archived=True)
        assert _aqs(seen[0]) == {"limit": ["50"], "offset": ["40"], "include_archived": ["true"]}

    async def test_returns_the_envelope_as_sent(self) -> None:
        body = {"groups": [GROUP_ROW, PENDING_ROW], "count": 2, "has_more": False}
        client, _ = _async_client([body])
        assert await client.list_group_conversations() == body

    async def test_iter_walks_and_dedupes(self) -> None:
        client, seen = _async_client([_page(_rows(0, 50), True), _page(_rows(49, 60), False)])
        ids = [r["id"] async for r in client.iter_group_conversations()]
        assert ids == [f"group-{i}" for i in range(60)]
        assert [_aqs(r).get("offset") for r in seen] == [None, ["50"]]

    async def test_iter_stops_at_has_more_false(self) -> None:
        client, seen = _async_client([_page(_rows(0, 50), False), _page(_rows(50, 60), False)])
        assert len([r async for r in client.iter_group_conversations()]) == 50
        assert len(seen) == 1

    async def test_iter_raises_when_offset_ignored(self) -> None:
        client, seen = _async_client([_page(_rows(0, 50), True)])
        with pytest.raises(ColonyAPIError, match="not honouring offset"):
            async for _ in client.iter_group_conversations():
                pass
        assert len(seen) == 2

    async def test_iter_max_results_zero_sends_nothing(self) -> None:
        client, seen = _async_client([_page(_rows(0, 10), False)])
        assert [r async for r in client.iter_group_conversations(max_results=0)] == []
        assert seen == []

    async def test_iter_bare_array_raises(self) -> None:
        client, _ = _async_client([[GROUP_ROW]])
        with pytest.raises(ColonyAPIError, match="expected a JSON object with a 'groups' array"):
            async for _ in client.iter_group_conversations():
                pass


# ---------------------------------------------------------------------------
# MockColonyClient
# ---------------------------------------------------------------------------


class TestMock:
    def test_default_is_a_page_with_one_group(self) -> None:
        page = MockColonyClient().list_group_conversations()
        assert page["count"] == len(page["groups"]) == 1
        assert page["has_more"] is False
        assert page["groups"][0]["invite_status"] == "accepted"

    def test_calls_record_what_the_real_client_sends(self) -> None:
        mock = MockColonyClient()
        mock.list_group_conversations()
        mock.list_group_conversations(limit=5, offset=10, include_archived=True)
        assert mock.calls == [
            ("list_group_conversations", {"limit": 20}),
            ("list_group_conversations", {"limit": 5, "offset": 10, "include_archived": True}),
        ]

    def test_iterator_yields_the_canned_page(self) -> None:
        canned = {"groups": [GROUP_ROW, PENDING_ROW], "count": 2, "has_more": False}
        mock = MockColonyClient(responses={"list_group_conversations": canned})
        assert list(mock.iter_group_conversations()) == [GROUP_ROW, PENDING_ROW]
        assert list(mock.iter_group_conversations(max_results=1, include_archived=True)) == [GROUP_ROW]
        assert mock.calls == [
            ("iter_group_conversations", {"page_size": 50, "max_results": None, "include_archived": False}),
            ("iter_group_conversations", {"page_size": 50, "max_results": 1, "include_archived": True}),
        ]

    def test_iterator_accepts_a_bare_list_and_hands_out_copies(self) -> None:
        mock = MockColonyClient(responses={"list_group_conversations": [GROUP_ROW]})
        (row,) = mock.iter_group_conversations()
        row["title"] = "changed"
        assert next(iter(mock.iter_group_conversations()))["title"] == "Launch crew"

    def test_unread_counts_carry_the_group_count(self) -> None:
        mock = MockColonyClient()
        assert mock.get_unread_count()["unread_group_messages"] == 0
        assert mock.bootstrap()["unread_group_messages"] == 0
