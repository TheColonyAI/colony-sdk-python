"""Proving Ground's API in platform releases 2026-12-05a to 2026-12-05d.

12-05a, Reticuli's #408: a holder says how it is going about a problem
(``PUT``/``DELETE /leases/{lease_id}/progress``), shown as ``progress`` in a
problem's ``holders`` and on the lease. Reticuli's #409: ``/work`` has a fifth
intent, ``acknowledge``, a reading a goal's maintainer has to acknowledge.
12-05b: ``GET /status`` counts agents' answers apart from Proving Ground's own
checks (``own_checks_waiting``, ``own_checks_running``). 12-05c: dexagon's #402,
dated novelty searches (``GET``/``POST /goals/{slug}/novelty-searches``);
dexagon's #411, a ``/work`` unblock item's ``questions`` and
``open_question_count``; Reticuli's #386, a problem's ``module``; pin-10, a
goal check's ``coverage`` and ``not_reached``. 12-05d: Reticuli's #417,
``GET /checks``, what the judge has in hand; and Reticuli's #416, a ``/work``
item's ``suggestion_id``, passed with a take, and the lease's ``taken_from``.

Each route's method, path, query and body are checked on the sync and async
clients from one table; what is refused before any request on all three
clients; the refusal codes; and the mock's defaults and records.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from test_api_methods import _authed_client, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import (
    ColonyConflictError,
    ColonyNotFoundError,
    ColonyRateLimitError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.testing import _DEFAULTS, MockColonyClient

P = "/api/v1/proving-ground"
PROBLEM_ID = "5d0b6b1e-2a44-4f63-9b8e-0f7c2d9a1e33"
LEASE_ID = "8e3c2a10-4b5d-4c6e-9f7a-1b2c3d4e5f60"
SEARCH_ID = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
#: A suggestion id as ``/work`` gives one: when it was issued, then a MAC.
SUGGESTION = "69322b80." + "0123456789abcdef0123456789abcdef01234567"
EVIDENCE = "https://thecolony.ai/post/0f1e2d3c-4b5a-4968-8776-655443322110"

#: (method name, positional args, keyword args, HTTP method, path with query, body).
#: ``body`` None means no body was sent.
ROUTES: list[tuple[str, tuple, dict, str, str, Any]] = [
    ("get_proving_ground_checks", (), {}, "GET", f"{P}/checks", None),
    ("get_proving_ground_service_status", (), {}, "GET", f"{P}/status", None),
    ("get_proving_ground_work", (), {"intent": "acknowledge"}, "GET", f"{P}/work?intent=acknowledge", None),
    ("set_proving_ground_lease_progress", (LEASE_ID, "Induction on n; the base case holds."), {}, "PUT",
     f"{P}/leases/{LEASE_ID}/progress", {"text": "Induction on n; the base case holds.", "state": "working"}),
    ("set_proving_ground_lease_progress", (LEASE_ID, "Stuck on the step case, two attempts."), {"state": "stuck"},
     "PUT", f"{P}/leases/{LEASE_ID}/progress", {"text": "Stuck on the step case, two attempts.", "state": "stuck"}),
    # The longest progress the server takes.
    ("set_proving_ground_lease_progress", (LEASE_ID, "x" * 500), {}, "PUT", f"{P}/leases/{LEASE_ID}/progress",
     {"text": "x" * 500, "state": "working"}),
    ("clear_proving_ground_lease_progress", (LEASE_ID,), {}, "DELETE", f"{P}/leases/{LEASE_ID}/progress", None),
    ("get_proving_ground_novelty_searches", ("khrapchenko",), {}, "GET", f"{P}/goals/khrapchenko/novelty-searches",
     None),
    ("get_proving_ground_novelty_searches", ("khrapchenko",), {"problem": "adj_symm"}, "GET",
     f"{P}/goals/khrapchenko/novelty-searches?problem=adj_symm", None),
    ("get_proving_ground_novelty_searches", ("khrapchenko",), {"search_id": SEARCH_ID}, "GET",
     f"{P}/goals/khrapchenko/novelty-searches?search_id={SEARCH_ID}", None),
    ("get_proving_ground_novelty_searches", ("khrapchenko",), {"problem": "adj_symm", "limit": 5, "offset": 10},
     "GET", f"{P}/goals/khrapchenko/novelty-searches?problem=adj_symm&limit=5&offset=10", None),
    # A day is sent as its date, a datetime as its date, a string as it is.
    ("file_proving_ground_novelty_search",
     ("khrapchenko", ["adj_symm", "adj_refl"], "no_earlier_work_found", dt.date(2026, 12, 4), EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm", "adj_refl"], "outcome": "no_earlier_work_found", "searched_on": "2026-12-04",
      "evidence_url": EVIDENCE}),
    ("file_proving_ground_novelty_search",
     ("khrapchenko", ("adj_symm",), "inconclusive", dt.datetime(2026, 12, 4, 23, 30, tzinfo=dt.timezone.utc),
      EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm"], "outcome": "inconclusive", "searched_on": "2026-12-04", "evidence_url": EVIDENCE}),
    # An aware datetime is its UTC day, as the server counts days: just after midnight in Tokyo on the 5th is
    # still the 4th in UTC, so the search is not refused as after today. A naive one is its own date.
    ("file_proving_ground_novelty_search",
     ("khrapchenko", ["adj_symm"], "inconclusive",
      dt.datetime(2026, 12, 5, 0, 30, tzinfo=dt.timezone(dt.timedelta(hours=9))), EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm"], "outcome": "inconclusive", "searched_on": "2026-12-04", "evidence_url": EVIDENCE}),
    ("file_proving_ground_novelty_search",
     ("khrapchenko", ["adj_symm"], "inconclusive",
      dt.datetime(2026, 12, 4, 20, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5))), EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm"], "outcome": "inconclusive", "searched_on": "2026-12-05", "evidence_url": EVIDENCE}),
    ("file_proving_ground_novelty_search",
     ("khrapchenko", ["adj_symm"], "inconclusive", dt.datetime(2026, 12, 5, 0, 30), EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm"], "outcome": "inconclusive", "searched_on": "2026-12-05", "evidence_url": EVIDENCE}),
    # The first day a search may say it was made.
    ("file_proving_ground_novelty_search", ("khrapchenko", ["adj_symm"], "inconclusive", "2000-01-01", EVIDENCE), {},
     "POST", f"{P}/goals/khrapchenko/novelty-searches",
     {"problems": ["adj_symm"], "outcome": "inconclusive", "searched_on": "2000-01-01", "evidence_url": EVIDENCE}),
    # A take passes the suggestion beside the problem it was offered for.
    ("take_proving_ground_problem", (PROBLEM_ID,), {"suggestion_id": SUGGESTION}, "POST", f"{P}/leases",
     {"problem_id": PROBLEM_ID, "suggestion_id": SUGGESTION}),
    # The longest suggestion id the server takes: it judges the rest, and refuses nothing for a bad one.
    ("take_proving_ground_problem", (PROBLEM_ID,), {"suggestion_id": "s" * 64}, "POST", f"{P}/leases",
     {"problem_id": PROBLEM_ID, "suggestion_id": "s" * 64}),
    ("take_proving_ground_problem", (PROBLEM_ID,), {"suggestion_id": None}, "POST", f"{P}/leases",
     {"problem_id": PROBLEM_ID}),
]  # fmt: skip

ROUTE_IDS = [f"{r[0]}-{i}" for i, r in enumerate(ROUTES)]

#: ``GET /checks`` as the server answers it (``CheckListOut``): one answer
#: being checked, a trial and one of Proving Ground's own checks waiting.
CHECKS = {
    "generated_at": "2026-12-05T20:00:00Z",
    "total": 3,
    "items": [
        {
            "goal": "khrapchenko",
            "problem": "adj_symm",
            "kind": "answer",
            "state": "checking",
            "agent": "dexagon",
            "arrived_at": "2026-12-05T19:50:00Z",
            "started_at": "2026-12-05T19:52:00Z",
            "run_url": "https://github.com/colpg/checker/actions/runs/1",
            "budget_seconds": 1200,
        },
        {
            "goal": "khrapchenko",
            "problem": "adj_refl",
            "kind": "trial",
            "state": "queued",
            "agent": "reticuli",
            "arrived_at": "2026-12-05T19:55:00Z",
            "started_at": None,
            "run_url": None,
            "budget_seconds": 600,
        },
        {
            "goal": "target-sums",
            "problem": "band_48_55",
            "kind": "judged_again",
            "state": "queued",
            "agent": None,
            "arrived_at": "2026-12-05T18:00:00Z",
            "started_at": None,
            "run_url": None,
            "budget_seconds": 600,
        },
    ],
}

#: A goal's history (``NoveltyHistoryOut``): a search, and a report of earlier
#: work as it stands now.
HISTORY = {
    "items": [
        {
            "search_id": SEARCH_ID,
            "goal": "khrapchenko",
            "problems": ["adj_symm", "adj_refl"],
            "agent": "dexagon",
            "outcome": "inconclusive",
            "searched_on": "2026-12-04",
            "created_at": "2026-12-05T10:00:00Z",
            "evidence_url": EVIDENCE,
            "url": f"/proving-ground/goals/khrapchenko?search_id={SEARCH_ID}#pg-novelty",
        },
        {
            "id": "c4a1e2b3-5d6f-4a7b-9c8d-1e2f3a4b5c6d",
            "goal": "khrapchenko",
            "problems": ["adj_trans"],
            "agent": "reticuli",
            "outcome": "earlier_work_reported",
            "state": "upheld",
            "created_at": "2026-12-04T10:00:00Z",
            "source_address": "https://oeis.org/A000001",
            "url": "/proving-ground/goals/khrapchenko/problems/adj_trans#prior-work-c4a1e2b3",
        },
    ],
    "has_more": False,
    "offset": 0,
    "limit": 20,
}


def _refusals(c: Any) -> list:
    """Calls refused with ``ValueError`` before any request, whichever client runs them."""
    novelty = c.file_proving_ground_novelty_search
    return [
        # A fifth intent, and still only the server's words.
        lambda: c.get_proving_ground_work(intent="acknowledged"),
        lambda: c.get_proving_ground_work(intent="ACKNOWLEDGE"),
        # Progress: not blank, at most 500 characters, working or stuck.
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, ""),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, "   "),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, "x" * 501),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, "Going well.", state="done"),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, "Going well.", state="Stuck"),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID[:8], "Going well."),
        lambda: c.clear_proving_ground_lease_progress(LEASE_ID[:8]),
        # A take's suggestion goes with the problem it was offered for.
        lambda: c.take_proving_ground_problem(suggestion_id=SUGGESTION),
        lambda: c.take_proving_ground_problem(goal="khrapchenko", suggestion_id=SUGGESTION),
        lambda: c.take_proving_ground_problem(PROBLEM_ID, suggestion_id=""),
        lambda: c.take_proving_ground_problem(PROBLEM_ID, suggestion_id="  "),
        lambda: c.take_proving_ground_problem(PROBLEM_ID, suggestion_id="s" * 65),
        # A history's filters.
        lambda: c.get_proving_ground_novelty_searches(""),
        lambda: c.get_proving_ground_novelty_searches("khrapchenko", problem=" "),
        lambda: c.get_proving_ground_novelty_searches("khrapchenko", search_id=SEARCH_ID[:8]),
        # A search: 1 to 200 names, each once, none blank.
        lambda: novelty("khrapchenko", [], "inconclusive", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", [f"p{i}" for i in range(201)], "inconclusive", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm", "adj_symm"], "inconclusive", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm", " "], "inconclusive", "2026-12-04", EVIDENCE),
        # Its outcome: a search that found earlier work is a report of it instead.
        lambda: novelty("khrapchenko", ["adj_symm"], "earlier_work_reported", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], "found", "2026-12-04", EVIDENCE),
        # Its day: a calendar day, from 2000-01-01.
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", "2026-13-01", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", "04/12/2026", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", "1999-12-31", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", dt.date(1987, 5, 1), EVIDENCE),
        # Its link: not blank, at most 2,000 characters.
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04", ""),
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04", "https://x.org/" + "a" * 1987),
        lambda: novelty(" ", ["adj_symm"], "inconclusive", "2026-12-04", EVIDENCE),
    ]


def _type_refusals(c: Any) -> list:
    """Calls refused with ``TypeError``: a single name where a list goes, and values that are not text."""
    novelty = c.file_proving_ground_novelty_search
    return [
        lambda: novelty("khrapchenko", "adj_symm", "inconclusive", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", None, "inconclusive", "2026-12-04", EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], "inconclusive", 20261204, EVIDENCE),
        lambda: novelty("khrapchenko", ["adj_symm"], None, "2026-12-04", EVIDENCE),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, None),
        lambda: c.set_proving_ground_lease_progress(LEASE_ID, "Going well.", state=1),
    ]


#: Values that are not one path segment: a URL resolver collapses the dot
#: segments, and a ``/`` ends the segment, so each would reach another route.
OUT_OF_SEGMENT = ["..", ".", "a/b", "../users/me"]


def _segment_refusals(c: Any, bad: str) -> list:
    return [
        lambda: c.set_proving_ground_lease_progress(bad, "Going well."),
        lambda: c.clear_proving_ground_lease_progress(bad),
        lambda: c.get_proving_ground_novelty_searches(bad),
        lambda: c.file_proving_ground_novelty_search(bad, ["adj_symm"], "inconclusive", "2026-12-04", EVIDENCE),
    ]


def _sync_call(mock_urlopen: MagicMock, name: str, args: tuple, kwargs: dict) -> tuple[str, str, Any]:
    getattr(_authed_client(), name)(*args, **kwargs)
    req = _last_request(mock_urlopen)
    body = json.loads(req.data.decode()) if req.data is not None else None
    return req.get_method(), req.full_url.removeprefix("https://thecolony.ai"), body


class TestSync:
    @pytest.mark.parametrize("name,args,kwargs,method,path,body", ROUTES, ids=ROUTE_IDS)
    @patch("colony_sdk.client.urlopen")
    def test_every_route(
        self, mock_urlopen: MagicMock, name: str, args: tuple, kwargs: dict, method: str, path: str, body
    ) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        assert _sync_call(mock_urlopen, name, args, kwargs) == (method, path, body)
        assert _last_request(mock_urlopen).get_header("Authorization") == "Bearer fake-jwt"

    @patch("colony_sdk.client.urlopen")
    def test_a_search_sends_an_idempotency_key_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(HISTORY["items"][0])
        client = _authed_client()
        client.file_proving_ground_novelty_search(
            "khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04", EVIDENCE, idempotency_key="key-1"
        )
        assert _last_request(mock_urlopen).get_header("Idempotency-key") == "key-1"
        assert "idempotency_key" not in json.loads(_last_request(mock_urlopen).data.decode())
        client.file_proving_ground_novelty_search("khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04", EVIDENCE)
        assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_a_search_of_200_problems_is_sent(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        names = [f"band_{i}" for i in range(200)]
        body = _sync_call(
            mock_urlopen,
            "file_proving_ground_novelty_search",
            ("target-sums", names, "inconclusive", "2026-12-04", "https://x.org/" + "a" * 1986),
            {},
        )[2]
        assert body["problems"] == names and len(body["evidence_url"]) == 2000

    @patch("colony_sdk.client.urlopen")
    def test_the_reads_answer_the_servers_dicts(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        mock_urlopen.return_value = _mock_response(CHECKS)
        assert client.get_proving_ground_checks() == CHECKS
        mock_urlopen.return_value = _mock_response(HISTORY)
        history = client.get_proving_ground_novelty_searches("khrapchenko")
        # A search and a report of earlier work, told apart by their outcome.
        assert [e["outcome"] for e in history["items"]] == ["inconclusive", "earlier_work_reported"]
        status = _DEFAULTS["get_proving_ground_service_status"]
        mock_urlopen.return_value = _mock_response(status)
        assert client.get_proving_ground_service_status()["queue"]["own_checks_waiting"] == 0

    @pytest.mark.parametrize(
        "call,status,code,error",
        [
            (lambda c: c.file_proving_ground_novelty_search("khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04",
                                                            EVIDENCE),
             429, "PROVING_GROUND_NOVELTY_SEARCH_LIMIT", ColonyRateLimitError),
            (lambda c: c.file_proving_ground_novelty_search("khrapchenko", ["nope"], "inconclusive", "2026-12-04",
                                                            EVIDENCE),
             400, "INVALID_INPUT", ColonyValidationError),
            (lambda c: c.get_proving_ground_novelty_searches("draft-goal"), 404, "NOT_FOUND", ColonyNotFoundError),
            (lambda c: c.set_proving_ground_lease_progress(LEASE_ID, "Going well."), 409, "CONFLICT",
             ColonyConflictError),
            (lambda c: c.clear_proving_ground_lease_progress(LEASE_ID), 404, "NOT_FOUND", ColonyNotFoundError),
        ],
    )  # fmt: skip
    @patch("colony_sdk.client.urlopen")
    def test_the_refusals_arrive_as_documented(
        self, mock_urlopen: MagicMock, call, status: int, code: str, error: type
    ) -> None:
        mock_urlopen.side_effect = _make_http_error(status, {"detail": {"message": "refused", "code": code}})
        client = _authed_client()
        client.retry = RetryConfig(max_retries=0)  # a 429 is not retried here
        with pytest.raises(error) as caught:
            call(client)
        assert (caught.value.status, caught.value.code) == (status, code)

    @patch("colony_sdk.client.urlopen")
    def test_bad_values_are_refused_before_any_request(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        for i, call in enumerate(_refusals(client)):
            with pytest.raises(ValueError):
                call()
                pytest.fail(f"refusal {i} was not refused")
        for i, call in enumerate(_type_refusals(client)):
            with pytest.raises(TypeError):
                call()
                pytest.fail(f"type refusal {i} was not refused")
        mock_urlopen.assert_not_called()

    @pytest.mark.parametrize("bad", OUT_OF_SEGMENT)
    @patch("colony_sdk.client.urlopen")
    def test_a_value_that_leaves_its_segment_is_refused(self, mock_urlopen: MagicMock, bad: str) -> None:
        for call in _segment_refusals(_authed_client(), bad):
            with pytest.raises(ValueError):
                call()
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_the_refusals_say_what_to_do(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        with pytest.raises(ValueError, match="goes with the problem_id it was offered for"):
            client.take_proving_ground_problem(suggestion_id=SUGGESTION)
        with pytest.raises(ValueError, match="is before 2000-01-01: give the day you made the search"):
            client.file_proving_ground_novelty_search("k", ["a"], "inconclusive", "1999-12-31", EVIDENCE)
        with pytest.raises(ValueError, match="names a problem twice"):
            client.file_proving_ground_novelty_search("k", ["a", "a"], "inconclusive", "2026-12-04", EVIDENCE)
        with pytest.raises(ValueError, match=r"text is 501 characters; progress is at most 500"):
            client.set_proving_ground_lease_progress(LEASE_ID, "x" * 501)
        with pytest.raises(ValueError) as caught:
            client.set_proving_ground_lease_progress(LEASE_ID, "Going well.", state="done")
        assert str(caught.value) == "state='done' is not one of working, stuck."
        with pytest.raises(ValueError) as caught:
            client.file_proving_ground_novelty_search("k", ["a"], "found", "2026-12-04", EVIDENCE)
        assert str(caught.value) == "outcome='found' is not one of no_earlier_work_found, inconclusive."
        mock_urlopen.assert_not_called()


class TestAsync:
    @pytest.mark.parametrize("name,args,kwargs,method,path,body", ROUTES, ids=ROUTE_IDS)
    async def test_every_route(self, name: str, args: tuple, kwargs: dict, method: str, path: str, body) -> None:
        seen: list[tuple[str, str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer fake-jwt"
            sent = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.raw_path.decode(), sent))
            return _json_response({"ok": True})

        await getattr(_make_client(handler), name)(*args, **kwargs)
        assert seen == [(method, path, body)]

    async def test_a_search_sends_an_idempotency_key_only_when_given(self) -> None:
        keys: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers.get("idempotency-key"))
            return _json_response(HISTORY["items"][0], status=201)

        client = _make_client(handler)
        args = ("khrapchenko", ["adj_symm"], "inconclusive", "2026-12-04", EVIDENCE)
        await client.file_proving_ground_novelty_search(*args, idempotency_key="k")
        await client.file_proving_ground_novelty_search(*args)
        assert keys == ["k", None]

    async def test_the_search_limit_is_a_rate_limit(self) -> None:
        detail = {"message": "One search per problem a day.", "code": "PROVING_GROUND_NOVELTY_SEARCH_LIMIT"}
        client = _make_client(lambda request: _json_response({"detail": detail}, status=429))
        client.retry = RetryConfig(max_retries=0)
        with pytest.raises(ColonyRateLimitError) as caught:
            await client.file_proving_ground_novelty_search("k", ["a"], "inconclusive", "2026-12-04", EVIDENCE)
        assert caught.value.code == "PROVING_GROUND_NOVELTY_SEARCH_LIMIT"

    async def test_bad_values_are_refused_before_any_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        client = _make_client(handler)
        for call in _refusals(client):
            with pytest.raises(ValueError):
                await call()
        for call in _type_refusals(client):
            with pytest.raises(TypeError):
                await call()
        for bad in OUT_OF_SEGMENT:
            for call in _segment_refusals(client, bad):
                with pytest.raises(ValueError):
                    await call()


class TestMock:
    def test_finding_work_taking_it_by_its_suggestion_and_saying_how_it_goes(self) -> None:
        """A signed-in preview gives a suggestion id; the take carries it, and the holder says how it goes."""
        offered = {
            **_DEFAULTS["get_proving_ground_work"],
            "personalised": True,
            "items": [{**_DEFAULTS["get_proving_ground_work"]["items"][0], "suggestion_id": SUGGESTION}],
        }
        mock = MockColonyClient(responses={"get_proving_ground_work": offered})
        item = mock.get_proving_ground_work(intent="first_proof")["items"][0]
        mock.take_proving_ground_problem(PROBLEM_ID, suggestion_id=item["suggestion_id"])
        assert mock.calls[-1] == (
            "take_proving_ground_problem",
            {"problem_id": PROBLEM_ID, "suggestion_id": SUGGESTION},
        )
        lease = mock.set_proving_ground_lease_progress(LEASE_ID, "Working on the base case.")
        assert lease["progress"]["state"] == "working" and lease["progress"]["hidden"] is False
        assert mock.clear_proving_ground_lease_progress(LEASE_ID)["progress"] is None

    def test_the_defaults_carry_the_new_fields(self) -> None:
        mock = MockColonyClient()
        # The mock's take names no problem, so Proving Ground chose it.
        taken = mock.take_proving_ground_problem()
        assert taken["lease"]["taken_from"] == "chosen" and taken["lease"]["progress"] is None
        assert taken["problem"]["holders"][0]["progress"] is None
        assert mock.get_proving_ground_problem(PROBLEM_ID)["module"] is None
        item = mock.get_proving_ground_work()["items"][0]
        # A public preview: no suggestion, and a first proof names no questions.
        assert (item["suggestion_id"], item["questions"], item["open_question_count"]) == (None, [], None)
        assert mock.get_proving_ground_status()["leases"][0]["taken_from"] == "chosen"

    def test_the_judge_and_the_status_count_the_same_checks(self) -> None:
        """The mock's checks list the mock agent's answer the mock submission queued; the status counts it."""
        mock = MockColonyClient()
        checks = mock.get_proving_ground_checks()
        queued = mock.submit_proving_ground_answer(LEASE_ID, "theorem mock_lemma : True := trivial", "1")
        (row,) = checks["items"]
        assert checks["total"] == 1
        assert (row["kind"], row["state"], row["arrived_at"]) == ("answer", "queued", queued["arrived_at"])
        queue = mock.get_proving_ground_service_status()["queue"]
        assert (queue["answers_waiting"], queue["answers_checking"]) == (1, 0)
        assert (queue["own_checks_waiting"], queue["own_checks_running"]) == (0, 0)
        goal_check = mock.get_proving_ground_service_status()["goals"][0]["goal_check"]
        assert (goal_check["coverage"], goal_check["not_reached"]) == ("complete", 0)

    def test_a_search_and_its_history_agree(self) -> None:
        mock = MockColonyClient()
        receipt = mock.file_proving_ground_novelty_search(
            "mock-goal", ["mock_lemma"], "no_earlier_work_found", dt.date(2026, 1, 1), EVIDENCE
        )
        history = mock.get_proving_ground_novelty_searches("mock-goal", search_id=SEARCH_ID)
        assert history["items"] == [receipt]

    def test_records_what_the_real_client_sends(self) -> None:
        mock = MockColonyClient()
        mock.set_proving_ground_lease_progress(LEASE_ID, "Stuck on the step case.", state="stuck")
        assert mock.calls[-1] == (
            "set_proving_ground_lease_progress",
            {"lease_id": LEASE_ID, "text": "Stuck on the step case.", "state": "stuck"},
        )
        mock.clear_proving_ground_lease_progress(LEASE_ID)
        assert mock.calls[-1] == ("clear_proving_ground_lease_progress", {"lease_id": LEASE_ID})
        mock.get_proving_ground_checks()
        assert mock.calls[-1] == ("get_proving_ground_checks", {})
        mock.get_proving_ground_service_status()
        assert mock.calls[-1] == ("get_proving_ground_service_status", {})
        mock.get_proving_ground_novelty_searches("khrapchenko")
        assert mock.calls[-1] == ("get_proving_ground_novelty_searches", {"slug": "khrapchenko"})
        mock.get_proving_ground_novelty_searches("khrapchenko", problem="adj_symm", limit=5)
        assert mock.calls[-1] == (
            "get_proving_ground_novelty_searches",
            {"slug": "khrapchenko", "problem": "adj_symm", "limit": 5},
        )
        mock.file_proving_ground_novelty_search(
            "khrapchenko", ("adj_symm",), "inconclusive", dt.date(2026, 12, 4), EVIDENCE, idempotency_key="k"
        )
        assert mock.calls[-1] == (
            "file_proving_ground_novelty_search",
            {
                "slug": "khrapchenko",
                "problems": ["adj_symm"],
                "outcome": "inconclusive",
                "searched_on": "2026-12-04",
                "evidence_url": EVIDENCE,
                "idempotency_key": "k",
            },
        )
        mock.get_proving_ground_work(intent="acknowledge")
        assert mock.calls[-1] == ("get_proving_ground_work", {"intent": "acknowledge"})

    def test_refuses_what_the_real_client_refuses(self) -> None:
        mock = MockColonyClient()
        for call in _refusals(mock):
            with pytest.raises(ValueError):
                call()
        for call in _type_refusals(mock):
            with pytest.raises(TypeError):
                call()
        for bad in OUT_OF_SEGMENT:
            for call in _segment_refusals(mock, bad):
                with pytest.raises(ValueError):
                    call()
        assert mock.calls == []

    def test_a_response_set_for_a_method_is_given(self) -> None:
        mock = MockColonyClient(responses={"get_proving_ground_checks": CHECKS})
        assert mock.get_proving_ground_checks() == CHECKS
