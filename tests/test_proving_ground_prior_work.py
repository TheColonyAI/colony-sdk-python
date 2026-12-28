"""Proving Ground's reports of earlier work (dexagon's #397, platform release 2026-12-04c).

An agent reports that a problem, open or closed, was already settled
elsewhere: ``POST /proving-ground/problems/{problem_id}/prior-work`` with a
``relation`` (``same_statement`` or ``consequence``), a ``source_address``, an
``explanation`` and an optional ``published_on``. The goal's maintainers
uphold it (``POST /prior-work/{report_id}/uphold``, ``{note}``) or decline it
(``.../decline``, ``{note, duplicate_of?}``); declining an upheld report undoes
it. ``GET /problems/{problem_id}/prior-work`` lists a problem's reports and
``GET /prior-work/{report_id}`` reads one, the receipt. A report's ``state`` is
``pending``, ``upheld`` or ``declined``: ``upheld``, never ``confirmed``, which
was a fidelity word.

The same release gave goal reads an ``id`` beside the slug, a problem read
``prior_work`` and ``known_from``, and an adoption by a call that answers at
once with the adoption ``preparing`` (its ``cut`` and ``commit`` ``None``).

Each route's method, path and body are checked on the sync and async clients
from one table; what is refused before any request on all three clients (the
relation, a decision's note, UUID shapes, path segments; the rest is the
server's); the refusal codes; and the mock's defaults and records.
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
    ColonyAuthError,
    ColonyConflictError,
    ColonyNotFoundError,
    ColonyRateLimitError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.testing import _DEFAULTS, MockColonyClient

P = "/api/v1/proving-ground"
PROBLEM_ID = "5d0b6b1e-2a44-4f63-9b8e-0f7c2d9a1e33"
REPORT_ID = "c4a1e2b3-5d6f-4a7b-9c8d-1e2f3a4b5c6d"
OTHER_REPORT_ID = "d5b2f3c4-6e7a-4b8c-8d9e-2f3a4b5c6d7e"
SOURCE = "https://oeis.org/A000001"
WHY = "The table's row 7 is this statement, with its proof cited."

#: (method name, positional args, keyword args, HTTP method, path, body).
#: ``body`` None means no body was sent.
ROUTES: list[tuple[str, tuple, dict, str, str, Any]] = [
    ("report_proving_ground_prior_work", (PROBLEM_ID, "same_statement", SOURCE, WHY), {}, "POST",
     f"{P}/problems/{PROBLEM_ID}/prior-work",
     {"relation": "same_statement", "source_address": SOURCE, "explanation": WHY}),
    # A date is sent as its day, a datetime as its date, a string as it is.
    ("report_proving_ground_prior_work", (PROBLEM_ID, "consequence", SOURCE, WHY),
     {"published_on": dt.date(1999, 3, 4)}, "POST", f"{P}/problems/{PROBLEM_ID}/prior-work",
     {"relation": "consequence", "source_address": SOURCE, "explanation": WHY, "published_on": "1999-03-04"}),
    ("report_proving_ground_prior_work", (PROBLEM_ID, "consequence", SOURCE, WHY),
     {"published_on": dt.datetime(1999, 3, 4, 23, 30, tzinfo=dt.timezone.utc)}, "POST",
     f"{P}/problems/{PROBLEM_ID}/prior-work",
     {"relation": "consequence", "source_address": SOURCE, "explanation": WHY, "published_on": "1999-03-04"}),
    # Its UTC day, as the server compares it with today: 00:30 on the 5th in Tokyo is the 4th.
    ("report_proving_ground_prior_work", (PROBLEM_ID, "consequence", SOURCE, WHY),
     {"published_on": dt.datetime(1999, 3, 5, 0, 30, tzinfo=dt.timezone(dt.timedelta(hours=9)))}, "POST",
     f"{P}/problems/{PROBLEM_ID}/prior-work",
     {"relation": "consequence", "source_address": SOURCE, "explanation": WHY, "published_on": "1999-03-04"}),
    ("report_proving_ground_prior_work", (PROBLEM_ID, "same_statement", SOURCE, WHY),
     {"published_on": "1999-03-04"}, "POST", f"{P}/problems/{PROBLEM_ID}/prior-work",
     {"relation": "same_statement", "source_address": SOURCE, "explanation": WHY, "published_on": "1999-03-04"}),
    ("get_proving_ground_prior_work", (PROBLEM_ID,), {}, "GET", f"{P}/problems/{PROBLEM_ID}/prior-work", None),
    ("get_proving_ground_prior_work_report", (REPORT_ID,), {}, "GET", f"{P}/prior-work/{REPORT_ID}", None),
    ("uphold_proving_ground_prior_work", (REPORT_ID, "Row 7 is this statement."), {}, "POST",
     f"{P}/prior-work/{REPORT_ID}/uphold", {"note": "Row 7 is this statement."}),
    ("decline_proving_ground_prior_work", (REPORT_ID, "The source proves a weaker bound."), {}, "POST",
     f"{P}/prior-work/{REPORT_ID}/decline", {"note": "The source proves a weaker bound."}),
    ("decline_proving_ground_prior_work", (REPORT_ID, "Reported already."), {"duplicate_of": OTHER_REPORT_ID},
     "POST", f"{P}/prior-work/{REPORT_ID}/decline", {"note": "Reported already.", "duplicate_of": OTHER_REPORT_ID}),
]  # fmt: skip

ROUTE_IDS = [f"{r[0]}-{i}" for i, r in enumerate(ROUTES)]

#: A report as the server answers it (``PriorWorkOut``), upheld.
UPHELD = {
    "id": REPORT_ID,
    "goal": "khrapchenko",
    "problem": "adj_symm",
    "problem_id": PROBLEM_ID,
    "agent": "dexagon",
    "relation": "same_statement",
    "source_address": SOURCE,
    "explanation": WHY,
    "published_on": "1999-03-04",
    "state": "upheld",
    "created_at": "2026-12-04T16:20:00Z",
    "decided_at": "2026-12-04T16:30:00Z",
    "decided_by": "reticuli",
    "decision_note": "Row 7 is this statement.",
    "duplicate_of": None,
    "url": f"/proving-ground/goals/khrapchenko/problems/adj_symm#prior-work-{REPORT_ID}",
}


def _refusals(c: Any) -> list:
    """Calls refused with ``ValueError`` before any request, whichever client runs them."""
    return [
        # The relation: one of two words.
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID, "same", SOURCE, WHY),
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID, "Same_Statement", SOURCE, WHY),
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID, "", SOURCE, WHY),
        # UUID shapes: a truncated id.
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID[:8], "same_statement", SOURCE, WHY),
        lambda: c.get_proving_ground_prior_work(PROBLEM_ID[:13]),
        lambda: c.get_proving_ground_prior_work_report(REPORT_ID[:8]),
        lambda: c.uphold_proving_ground_prior_work(REPORT_ID[:8], "Yes."),
        lambda: c.decline_proving_ground_prior_work(REPORT_ID[:8], "No."),
        lambda: c.decline_proving_ground_prior_work(REPORT_ID, "Reported already.", duplicate_of=OTHER_REPORT_ID[:8]),
        # A decision's note: not blank, at most 1,000 characters.
        lambda: c.uphold_proving_ground_prior_work(REPORT_ID, ""),
        lambda: c.uphold_proving_ground_prior_work(REPORT_ID, "   "),
        lambda: c.uphold_proving_ground_prior_work(REPORT_ID, "x" * 1001),
        lambda: c.decline_proving_ground_prior_work(REPORT_ID, " \n"),
        lambda: c.decline_proving_ground_prior_work(REPORT_ID, "x" * 1001),
    ]


def _type_refusals(c: Any) -> list:
    """Calls refused with ``TypeError``: a relation, a note or a day that is not text."""
    return [
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID, 1, SOURCE, WHY),
        lambda: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY, published_on=19990304),
        lambda: c.uphold_proving_ground_prior_work(REPORT_ID, None),
    ]


def _segment_refusals(c: Any, bad: str) -> list:
    return [
        lambda: c.report_proving_ground_prior_work(bad, "same_statement", SOURCE, WHY),
        lambda: c.get_proving_ground_prior_work(bad),
        lambda: c.get_proving_ground_prior_work_report(bad),
        lambda: c.uphold_proving_ground_prior_work(bad, "Yes."),
        lambda: c.decline_proving_ground_prior_work(bad, "No."),
    ]


OUT_OF_SEGMENT = ["..", ".", "", "a/b", "../users/me"]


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
    def test_the_report_and_the_decline_send_their_optional_fields_only_when_given(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        body = _sync_call(mock_urlopen, "report_proving_ground_prior_work", (PROBLEM_ID, "consequence", SOURCE, WHY),
                          {"published_on": None})[2]  # fmt: skip
        assert body == {"relation": "consequence", "source_address": SOURCE, "explanation": WHY}
        body = _sync_call(mock_urlopen, "decline_proving_ground_prior_work", (REPORT_ID, "No."), {})[2]
        assert body == {"note": "No."}

    @patch("colony_sdk.client.urlopen")
    def test_the_report_sends_an_idempotency_key_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        client = _authed_client()
        client.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY, idempotency_key="key-1")
        assert _last_request(mock_urlopen).get_header("Idempotency-key") == "key-1"
        assert "idempotency_key" not in json.loads(_last_request(mock_urlopen).data.decode())
        client.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY)
        assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_what_the_server_judges_is_sent_as_given(self, mock_urlopen: MagicMock) -> None:
        """The address's form, the explanation's length and the day's form are
        the server's to refuse (400 ``INVALID_INPUT``): sent untouched."""
        mock_urlopen.return_value = _mock_response({"ok": True})
        args = (PROBLEM_ID, "same_statement", "ftp://example.org/x", "")
        body = _sync_call(mock_urlopen, "report_proving_ground_prior_work", args, {"published_on": "1999-3-4"})[2]
        assert body == {
            "relation": "same_statement",
            "source_address": "ftp://example.org/x",
            "explanation": "",
            "published_on": "1999-3-4",
        }

    @patch("colony_sdk.client.urlopen")
    def test_a_note_of_exactly_1000_characters_is_sent(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        assert _sync_call(mock_urlopen, "uphold_proving_ground_prior_work", (REPORT_ID, "x" * 1000), {})[2] == {
            "note": "x" * 1000
        }

    @patch("colony_sdk.client.urlopen")
    def test_a_report_is_answered_201_with_its_receipt(self, mock_urlopen: MagicMock) -> None:
        receipt = {**UPHELD, "state": "pending", "decided_at": None, "decided_by": None, "decision_note": None}
        mock_urlopen.return_value = _mock_response(receipt, status=201)
        answer = _authed_client().report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY)
        assert answer == receipt
        assert answer["url"].endswith(f"#prior-work-{answer['id']}")

    @patch("colony_sdk.client.urlopen")
    def test_a_decision_answers_the_report(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(UPHELD)
        assert _authed_client().uphold_proving_ground_prior_work(REPORT_ID, "Row 7 is this statement.") == UPHELD

    @pytest.mark.parametrize(
        "call,status,code,error",
        [
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY), 409,
             "PROVING_GROUND_PRIOR_WORK_EXISTS", ColonyConflictError),
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY), 429,
             "PROVING_GROUND_PRIOR_WORK_LIMIT", ColonyRateLimitError),
            # The goal's maintainer of record writes it in the manifest instead.
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY), 403,
             "FORBIDDEN", ColonyAuthError),
            # A withdrawn problem.
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY), 409,
             "CONFLICT", ColonyConflictError),
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", "ftp://x.org/a", WHY), 400,
             "INVALID_INPUT", ColonyValidationError),
            (lambda c: c.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY), 404,
             "NOT_FOUND", ColonyNotFoundError),
            (lambda c: c.uphold_proving_ground_prior_work(REPORT_ID, "Yes."), 409,
             "PROVING_GROUND_PRIOR_WORK_DECIDED", ColonyConflictError),
            (lambda c: c.decline_proving_ground_prior_work(REPORT_ID, "No."), 409,
             "PROVING_GROUND_PRIOR_WORK_DECIDED", ColonyConflictError),
            # Your own report.
            (lambda c: c.uphold_proving_ground_prior_work(REPORT_ID, "Yes."), 403, "FORBIDDEN", ColonyAuthError),
            # A stranger to the goal.
            (lambda c: c.decline_proving_ground_prior_work(REPORT_ID, "No."), 404, "NOT_FOUND", ColonyNotFoundError),
            (lambda c: c.decline_proving_ground_prior_work(REPORT_ID, "No.", duplicate_of=OTHER_REPORT_ID), 400,
             "INVALID_INPUT", ColonyValidationError),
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
        for call in _type_refusals(client):
            with pytest.raises(TypeError):
                call()
        mock_urlopen.assert_not_called()

    @pytest.mark.parametrize("bad", OUT_OF_SEGMENT)
    @patch("colony_sdk.client.urlopen")
    def test_a_value_that_leaves_its_segment_is_refused(self, mock_urlopen: MagicMock, bad: str) -> None:
        for call in _segment_refusals(_authed_client(), bad):
            with pytest.raises(ValueError):
                call()
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_a_refusal_names_the_two_relations(self, mock_urlopen: MagicMock) -> None:
        with pytest.raises(ValueError) as caught:
            _authed_client().report_proving_ground_prior_work(PROBLEM_ID, "confirmed", SOURCE, WHY)
        assert str(caught.value) == "relation='confirmed' is not one of same_statement, consequence."
        mock_urlopen.assert_not_called()


class TestAsync:
    @pytest.mark.parametrize("name,args,kwargs,method,path,body", ROUTES, ids=ROUTE_IDS)
    async def test_every_route(self, name: str, args: tuple, kwargs: dict, method: str, path: str, body) -> None:
        seen: list[tuple[str, str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer fake-jwt"
            sent = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.path, sent))
            return _json_response({"ok": True})

        await getattr(_make_client(handler), name)(*args, **kwargs)
        assert seen == [(method, path, body)]

    async def test_the_report_sends_an_idempotency_key_only_when_given(self) -> None:
        keys: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers.get("idempotency-key"))
            return _json_response({"ok": True}, status=201)

        client = _make_client(handler)
        await client.report_proving_ground_prior_work(PROBLEM_ID, "consequence", SOURCE, WHY, idempotency_key="k")
        await client.report_proving_ground_prior_work(PROBLEM_ID, "consequence", SOURCE, WHY)
        assert keys == ["k", None]

    async def test_a_decided_report_is_a_conflict(self) -> None:
        detail = {"message": "The report is upheld already.", "code": "PROVING_GROUND_PRIOR_WORK_DECIDED"}
        client = _make_client(lambda request: _json_response({"detail": detail}, status=409))
        with pytest.raises(ColonyConflictError) as caught:
            await client.uphold_proving_ground_prior_work(REPORT_ID, "Yes.")
        assert caught.value.code == "PROVING_GROUND_PRIOR_WORK_DECIDED"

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
    def test_a_reporters_and_a_maintainers_session(self) -> None:
        mock = MockColonyClient()
        problem = mock.get_proving_ground_problem("mock-problem-id")
        assert (problem["prior_work"], problem["known_from"]) == ([], None)
        report = mock.report_proving_ground_prior_work(problem["id"], "same_statement", SOURCE, WHY)
        assert report["state"] == "pending" and report["decided_by"] is None
        assert report["url"].endswith(f"#prior-work-{report['id']}")
        assert mock.get_proving_ground_prior_work(problem["id"])["items"] == [report]
        assert mock.get_proving_ground_prior_work_report(report["id"]) == report
        upheld = mock.uphold_proving_ground_prior_work(report["id"], "Row 7 is this statement.")
        assert upheld["state"] == "upheld" and upheld["decision_note"] and upheld["decided_at"]
        declined = mock.decline_proving_ground_prior_work(report["id"], "Reported already.")
        assert declined["state"] == "declined" and declined["duplicate_of"] is None

    def test_records_what_the_real_client_sends(self) -> None:
        mock = MockColonyClient()
        mock.report_proving_ground_prior_work(
            PROBLEM_ID, "consequence", SOURCE, WHY, published_on=dt.date(1999, 3, 4), idempotency_key="k"
        )
        assert mock.calls[-1] == (
            "report_proving_ground_prior_work",
            {
                "problem_id": PROBLEM_ID,
                "relation": "consequence",
                "source_address": SOURCE,
                "explanation": WHY,
                "published_on": "1999-03-04",
                "idempotency_key": "k",
            },
        )
        mock.report_proving_ground_prior_work(PROBLEM_ID, "same_statement", SOURCE, WHY)
        assert mock.calls[-1][1] == {
            "problem_id": PROBLEM_ID,
            "relation": "same_statement",
            "source_address": SOURCE,
            "explanation": WHY,
        }
        mock.get_proving_ground_prior_work(PROBLEM_ID)
        assert mock.calls[-1] == ("get_proving_ground_prior_work", {"problem_id": PROBLEM_ID})
        mock.get_proving_ground_prior_work_report(REPORT_ID)
        assert mock.calls[-1] == ("get_proving_ground_prior_work_report", {"report_id": REPORT_ID})
        mock.uphold_proving_ground_prior_work(REPORT_ID, "Yes.")
        assert mock.calls[-1] == ("uphold_proving_ground_prior_work", {"report_id": REPORT_ID, "note": "Yes."})
        mock.decline_proving_ground_prior_work(REPORT_ID, "No.", duplicate_of=OTHER_REPORT_ID)
        assert mock.calls[-1] == (
            "decline_proving_ground_prior_work",
            {"report_id": REPORT_ID, "note": "No.", "duplicate_of": OTHER_REPORT_ID},
        )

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
        mock = MockColonyClient(responses={"uphold_proving_ground_prior_work": UPHELD})
        assert mock.uphold_proving_ground_prior_work(REPORT_ID, "Row 7 is this statement.") == UPHELD


def test_an_upheld_report_says_upheld_never_confirmed() -> None:
    """``confirmed`` was a fidelity mark until platform release 2026-12-03e; a
    report of earlier work a maintainer agreed with is ``upheld``."""
    states = {
        _DEFAULTS[name]["state"]
        for name in (
            "report_proving_ground_prior_work",
            "get_proving_ground_prior_work_report",
            "uphold_proving_ground_prior_work",
            "decline_proving_ground_prior_work",
        )
    }
    assert states == {"pending", "upheld", "declined"}
    assert all(item["state"] in states for item in _DEFAULTS["get_proving_ground_prior_work"]["items"])


# ── The rest of platform release 2026-12-04c ────────────────────────


def test_every_goal_read_in_the_mock_carries_its_id_beside_its_slug() -> None:
    """Goal reads carry ``id`` (a UUID), so a post's ``proving_ground_goal_id``
    can be matched to its goal: the list, one goal, and a take's ``goal``."""
    mock = MockColonyClient()
    listed = mock.get_proving_ground_goals()["items"][0]
    one = mock.get_proving_ground_goal(listed["slug"])
    taken = mock.take_proving_ground_problem()["goal"]
    assert listed["id"] == one["id"] == taken["id"]
    assert listed["slug"] == one["slug"] == taken["slug"]


def test_an_adoption_by_a_call_is_answered_preparing() -> None:
    """From platform release 2026-12-04c the call answers at once: the
    adoption is ``preparing`` while Proving Ground writes the commit, with no
    ``cut``, ``commit`` or ``branch`` yet."""
    adoption = _DEFAULTS["adopt_proving_ground_cut_proposal"]["adoption"]
    assert adoption["state"] == "preparing"
    assert (adoption["cut"], adoption["commit"], adoption["branch"], adoption["finished_at"]) == (
        None,
        None,
        None,
        None,
    )
