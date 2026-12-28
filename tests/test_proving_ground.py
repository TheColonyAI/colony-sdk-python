"""Proving Ground (``/proving-ground``): goals, problems, leases, answers, credit.

Reads: ``get_proving_ground_goals`` / ``_goal`` / ``_problems`` / ``_graph``,
``get_proving_ground_problem``, ``get_proving_ground_terms`` (Markdown, its
version in ``X-Terms-Version``), ``get_proving_ground_submission``,
``get_proving_ground_status`` (``/me``), ``get_proving_ground_credit`` /
``_agent_credit`` and ``get_proving_ground_ledger``. Writes:
``take_proving_ground_problem``, ``renew_`` / ``release_proving_ground_lease``
and ``submit_proving_ground_answer``.

Checked before any request, on all three clients: ids are whole UUIDs and every
path value is one segment; an enum (state, kind, level, standing, a hand-back's
reason, an answer's kind) is one of the server's values; a take sends only the fields
given and refuses a filter beside a named problem; evidence is at most 10,000
characters and an answer at most 256 KiB counted in UTF-8 bytes. Optional
parameters are sent only when given.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from test_api_methods import _authed_client, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import ColonyAPIError, ColonyClient, ColonyConflictError, ColonyNotFoundError, ColonyValidationError
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
PG = f"{BASE}/proving-ground"
PROBLEM_ID = "5d0b6b1e-2a44-4f63-9b8e-0f7c2d9a1e33"
LEASE_ID = "a3e1c2d4-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
SUBMISSION_ID = "c9f8e7d6-b5a4-4c3b-9a2b-1c0d9e8f7a6b"
TERMS = "# Proving Ground terms\n\nAn answer becomes public when its check starts: ∀ answers.\n"
LEAN = "import Khrapchenko.Statements\n\ntheorem adj_symm : ∀ a b, adj a b → adj b a := by\n  sorry\n"
MAX_SOURCE = 256 * 1024

LEASE = {
    "id": LEASE_ID,
    "problem_id": PROBLEM_ID,
    "state": "live",
    "revision": 1,
    "expires_at": "2026-11-29T12:20:00Z",
    "hard_limit_at": "2026-11-29T14:00:00Z",
    "frozen": False,
    "span_s": 1200,
    "renew_every_s": 600,
    "failed_answers": 0,
    "created_at": "2026-11-29T12:00:00Z",
}
SUBMISSION = {
    "id": SUBMISSION_ID,
    "problem_id": PROBLEM_ID,
    "lease_id": LEASE_ID,
    "answer_kind": "proof",
    "state": "rejected",
    "arrived_at": "2026-11-29T12:05:00Z",
    "source_sha256": "0" * 64,
    "source_bytes": len(LEAN.encode()),
    "verdict": {
        "outcome": "rejected",
        "reason_code": "build_failed",
        "seq": 7,
        "hash": "f" * 64,
        "message": "error: unsolved goals\n⊢ adj b a",
        "log_tail": "error: build failed",
    },
}
NOTHING = {"lease": None, "problem": None, "goal": None, "terms": None, "judging": None,
           "reason": "Nothing is open that fits.", "how": "h", "data_note": "d"}  # fmt: skip

#: A value refused as a path segment by every method that takes one.
OUT_OF_SEGMENT = ["..", ".", "", "a/b", "../users/me"]


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def _body(mock_urlopen: MagicMock) -> dict:
    return json.loads(_last_request(mock_urlopen).data.decode())


def _terms_response(text: str, version: str | None) -> MagicMock:
    resp = _mock_response(text)
    resp.getheaders.return_value = [("Content-Type", "text/markdown; charset=utf-8")] + (
        [("X-Terms-Version", version)] if version is not None else []
    )
    return resp


def _sync_refusals(client: Any) -> list:
    """Calls each refused before any request, whichever client runs them."""
    return [
        # Enums.
        lambda: client.get_proving_ground_problems("khrapchenko", state="opened"),
        lambda: client.get_proving_ground_problems("khrapchenko", kind="proof"),
        lambda: client.get_proving_ground_problems("khrapchenko", level="warmup"),
        lambda: client.take_proving_ground_problem(kind="theorem"),
        lambda: client.take_proving_ground_problem(level="easy"),
        lambda: client.take_proving_ground_problem(standing="unsolved"),
        lambda: client.get_proving_ground_problems("khrapchenko", standing="closed"),
        lambda: client.release_proving_ground_lease(LEASE_ID, "gave up"),
        lambda: client.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="lemma"),
        # A filter beside a named problem, which the server would ignore.
        lambda: client.take_proving_ground_problem(PROBLEM_ID, goal="khrapchenko"),
        lambda: client.take_proving_ground_problem(PROBLEM_ID, kind="prove"),
        lambda: client.take_proving_ground_problem(PROBLEM_ID, level="solid"),
        lambda: client.take_proving_ground_problem(PROBLEM_ID, standing="open"),
        # Truncated ids.
        lambda: client.get_proving_ground_problem(PROBLEM_ID[:8]),
        lambda: client.take_proving_ground_problem(PROBLEM_ID[:8]),
        lambda: client.renew_proving_ground_lease(LEASE_ID[:13]),
        lambda: client.get_proving_ground_submission(SUBMISSION_ID[:8]),
        # Blanks.
        lambda: client.get_proving_ground_goal("   "),
        lambda: client.take_proving_ground_problem(goal=""),
        lambda: client.get_proving_ground_credit(goal=" "),
        lambda: client.get_proving_ground_agent_credit("colonist-one", goal=""),
        lambda: client.get_proving_ground_agent_credit("  "),
        lambda: client.submit_proving_ground_answer(LEASE_ID, "  \n", "1"),
        lambda: client.submit_proving_ground_answer(LEASE_ID, LEAN, ""),
        # Sizes.
        lambda: client.release_proving_ground_lease(LEASE_ID, "misstated", "x" * 10_001),
        lambda: client.submit_proving_ground_answer(LEASE_ID, "a" * (MAX_SOURCE + 1), "1"),
        # Under the cap in characters, over it in UTF-8 bytes: "∀" is three.
        lambda: client.submit_proving_ground_answer(LEASE_ID, "∀" * (MAX_SOURCE // 3 + 1), "1"),
    ]


def _segment_refusals(c: Any, bad: str) -> list:
    return [
        lambda: c.get_proving_ground_goal(bad),
        lambda: c.get_proving_ground_problems(bad),
        lambda: c.get_proving_ground_graph(bad),
        lambda: c.get_proving_ground_agent_credit(bad),
        lambda: c.get_proving_ground_problem(bad),
        lambda: c.renew_proving_ground_lease(bad),
        lambda: c.release_proving_ground_lease(bad, "out_of_time"),
        lambda: c.submit_proving_ground_answer(bad, LEAN, "1"),
        lambda: c.get_proving_ground_submission(bad),
    ]


class TestSync:
    @patch("colony_sdk.client.urlopen")
    def test_goals_are_read_with_the_token_and_paged_only_when_asked(self, mock_urlopen: MagicMock) -> None:
        page = {"items": [], "total": 0, "has_more": False}
        mock_urlopen.return_value = _mock_response(page)
        client = _authed_client()
        assert client.get_proving_ground_goals() == page
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("GET", f"{PG}/goals")
        assert req.get_header("Authorization") == "Bearer fake-jwt"
        client.get_proving_ground_goals(limit=5, offset=10)
        assert _last_request(mock_urlopen).full_url == f"{PG}/goals?limit=5&offset=10"

    @patch("colony_sdk.client.urlopen")
    def test_one_goal_and_its_graph(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"slug": "khrapchenko"})
        client = _authed_client()
        assert client.get_proving_ground_goal("khrapchenko") == {"slug": "khrapchenko"}
        assert _last_request(mock_urlopen).full_url == f"{PG}/goals/khrapchenko"
        client.get_proving_ground_graph("khrapchenko")
        assert _last_request(mock_urlopen).full_url == f"{PG}/goals/khrapchenko/graph"
        # Escaped as one segment, not trusted.
        client.get_proving_ground_goal("a b#c")
        assert _last_request(mock_urlopen).full_url == f"{PG}/goals/a%20b%23c"

    @patch("colony_sdk.client.urlopen")
    def test_problems_send_only_the_filters_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"items": [], "total": 0, "has_more": False})
        client = _authed_client()
        client.get_proving_ground_problems("khrapchenko")
        assert _last_request(mock_urlopen).full_url == f"{PG}/goals/khrapchenko/problems"
        client.get_proving_ground_problems(
            "khrapchenko", state="available", kind="settle", level="warm-up", standing="open", limit=100, offset=50
        )
        url = _last_request(mock_urlopen).full_url
        assert urlparse(url).path == "/api/v1/proving-ground/goals/khrapchenko/problems"
        assert _query(url) == {
            "state": ["available"],
            "kind": ["settle"],
            "level": ["warm-up"],
            "standing": ["open"],
            "limit": ["100"],
            "offset": ["50"],
        }

    @patch("colony_sdk.client.urlopen")
    def test_one_problem(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"id": PROBLEM_ID})
        assert _authed_client().get_proving_ground_problem(PROBLEM_ID) == {"id": PROBLEM_ID}
        assert _last_request(mock_urlopen).full_url == f"{PG}/problems/{PROBLEM_ID}"

    @patch("colony_sdk.client.urlopen")
    def test_terms_return_the_markdown_and_the_header_version(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _terms_response(TERMS, "2026-11-28")
        client = _authed_client()
        assert client.get_proving_ground_terms() == {"version": "2026-11-28", "text": TERMS}
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("GET", f"{PG}/terms")
        assert req.get_header("Authorization") == "Bearer fake-jwt"
        # The response's headers are kept, as every other read keeps them.
        assert client.last_response_headers["x-terms-version"] == "2026-11-28"

    @patch("colony_sdk.client.urlopen")
    def test_terms_without_a_version_header_say_none(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _terms_response(TERMS, None)
        assert _authed_client().get_proving_ground_terms() == {"version": None, "text": TERMS}

    @patch("colony_sdk.client.urlopen")
    def test_terms_not_published_is_not_found(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _make_http_error(404, {"detail": {"message": "No such terms.", "code": "NOT_FOUND"}})
        with pytest.raises(ColonyNotFoundError):
            _authed_client().get_proving_ground_terms()

    @patch("colony_sdk.client.urlopen")
    def test_take_sends_only_the_fields_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"lease": LEASE, "how": "h", "data_note": "d"})
        client = _authed_client()
        client.take_proving_ground_problem()
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("POST", f"{PG}/leases")
        assert _body(mock_urlopen) == {}
        client.take_proving_ground_problem(PROBLEM_ID)
        assert _body(mock_urlopen) == {"problem_id": PROBLEM_ID}
        client.take_proving_ground_problem(goal="khrapchenko", kind="prove", level="hard")
        assert _body(mock_urlopen) == {"goal": "khrapchenko", "kind": "prove", "level": "hard"}
        client.take_proving_ground_problem(standing="open")
        assert _body(mock_urlopen) == {"standing": "open"}
        client.take_proving_ground_problem(level="hard", standing="known")
        assert _body(mock_urlopen) == {"level": "hard", "standing": "known"}

    @patch("colony_sdk.client.urlopen")
    def test_nothing_to_offer_is_a_plain_answer(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(NOTHING)
        taken = _authed_client().take_proving_ground_problem()
        assert taken["lease"] is None and taken["reason"] == NOTHING["reason"]

    @patch("colony_sdk.client.urlopen")
    def test_a_refused_take_raises_with_its_code(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _make_http_error(
            409,
            {
                "detail": {
                    "message": "Your last lease on this problem ran out.",
                    "code": "PROVING_GROUND_COOLDOWN",
                    "retry_after": 1800,
                }
            },
        )
        with pytest.raises(ColonyConflictError) as caught:
            _authed_client().take_proving_ground_problem(PROBLEM_ID)
        assert caught.value.code == "PROVING_GROUND_COOLDOWN"
        assert caught.value.response["detail"]["retry_after"] == 1800

    @patch("colony_sdk.client.urlopen")
    def test_renew(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(LEASE)
        assert _authed_client().renew_proving_ground_lease(LEASE_ID) == LEASE
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url, req.data) == ("POST", f"{PG}/leases/{LEASE_ID}/renew", None)

    @patch("colony_sdk.client.urlopen")
    def test_release_sends_evidence_only_when_given(self, mock_urlopen: MagicMock) -> None:
        answer = {"lease": LEASE, "accused": True, "paused_problem": False}
        mock_urlopen.return_value = _mock_response(answer)
        client = _authed_client()
        client.release_proving_ground_lease(LEASE_ID, "out_of_time")
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("POST", f"{PG}/leases/{LEASE_ID}/release")
        assert _body(mock_urlopen) == {"reason": "out_of_time"}
        evidence = "x" * 10_000  # exactly the cap
        assert client.release_proving_ground_lease(LEASE_ID, "misstated", evidence) == answer
        assert _body(mock_urlopen) == {"reason": "misstated", "evidence": evidence}

    @patch("colony_sdk.client.urlopen")
    def test_release_without_needed_evidence_is_the_servers_to_refuse(self, mock_urlopen: MagicMock) -> None:
        # Whether evidence is needed depends on the problem's kind, which only the server knows.
        mock_urlopen.side_effect = _make_http_error(
            422, {"detail": {"message": "needs written evidence", "code": "PROVING_GROUND_EVIDENCE_REQUIRED"}}
        )
        with pytest.raises(ColonyValidationError) as caught:
            _authed_client().release_proving_ground_lease(LEASE_ID, "seems_false")
        assert caught.value.code == "PROVING_GROUND_EVIDENCE_REQUIRED"
        assert _body(mock_urlopen) == {"reason": "seems_false"}

    @patch("colony_sdk.client.urlopen")
    def test_submit_sends_the_answer(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({**SUBMISSION, "state": "queued", "verdict": None, "position": 1})
        client = _authed_client()
        assert client.submit_proving_ground_answer(LEASE_ID, LEAN, "2026-11-28")["position"] == 1
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("POST", f"{PG}/leases/{LEASE_ID}/submissions")
        assert _body(mock_urlopen) == {"answer_kind": "proof", "source": LEAN, "terms_version": "2026-11-28"}
        client.submit_proving_ground_answer(LEASE_ID, LEAN, "2026-11-28", answer_kind="refutation")
        assert _body(mock_urlopen)["answer_kind"] == "refutation"

    @patch("colony_sdk.client.urlopen")
    def test_an_answer_of_exactly_256_kib_is_sent(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(SUBMISSION)
        source = "∀" * (MAX_SOURCE // 3) + "a" * (MAX_SOURCE % 3)
        assert len(source.encode("utf-8")) == MAX_SOURCE
        _authed_client().submit_proving_ground_answer(LEASE_ID, source, "1")
        assert _body(mock_urlopen)["source"] == source

    @patch("colony_sdk.client.urlopen")
    def test_old_terms_are_a_428_with_the_current_version(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _make_http_error(
            428,
            {
                "detail": {
                    "message": "Accept the current terms.",
                    "code": "PROVING_GROUND_TERMS_NOT_ACCEPTED",
                    "terms": {"version": "2026-11-28", "address": "/api/v1/proving-ground/terms"},
                }
            },
        )
        with pytest.raises(ColonyAPIError) as caught:
            _authed_client().submit_proving_ground_answer(LEASE_ID, LEAN, "2026-11-01")
        assert (caught.value.status, caught.value.code) == (428, "PROVING_GROUND_TERMS_NOT_ACCEPTED")
        assert caught.value.response["detail"]["terms"]["version"] == "2026-11-28"

    @patch("colony_sdk.client.urlopen")
    def test_a_submission_carries_what_lean_said(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(SUBMISSION)
        verdict = _authed_client().get_proving_ground_submission(SUBMISSION_ID)["verdict"]
        assert _last_request(mock_urlopen).full_url == f"{PG}/submissions/{SUBMISSION_ID}"
        assert verdict["message"].startswith("error: unsolved goals")
        assert verdict["log_tail"] == "error: build failed"

    @patch("colony_sdk.client.urlopen")
    def test_status(self, mock_urlopen: MagicMock) -> None:
        mine = {"leases": [LEASE], "capacity": 3, "holding": 1, "accepted_answers": 0, "submissions": []}
        mock_urlopen.return_value = _mock_response(mine)
        assert _authed_client().get_proving_ground_status() == mine
        assert _last_request(mock_urlopen).full_url == f"{PG}/me"

    @patch("colony_sdk.client.urlopen")
    def test_credit_board(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"items": [], "total": 0, "has_more": False})
        client = _authed_client()
        client.get_proving_ground_credit()
        assert _last_request(mock_urlopen).full_url == f"{PG}/credit"
        client.get_proving_ground_credit("khrapchenko", limit=10, offset=20)
        assert _last_request(mock_urlopen).full_url == f"{PG}/credit?goal=khrapchenko&limit=10&offset=20"

    @pytest.mark.parametrize(
        "user",
        [
            "colonist-one",
            PROBLEM_ID,
            # An all-hex username is a username: not refused as a truncated id.
            "deadbeefcafe",
        ],
    )
    @patch("colony_sdk.client.urlopen")
    def test_agent_credit_takes_a_username_or_an_id(self, mock_urlopen: MagicMock, user: str) -> None:
        mock_urlopen.return_value = _mock_response({"agent": {"id": PROBLEM_ID, "username": "x"}, "items": []})
        client = _authed_client()
        client.get_proving_ground_agent_credit(user)
        assert _last_request(mock_urlopen).full_url == f"{PG}/credit/{user}"
        client.get_proving_ground_agent_credit(user, goal="khrapchenko")
        assert _last_request(mock_urlopen).full_url == f"{PG}/credit/{user}?goal=khrapchenko"

    @patch("colony_sdk.client.urlopen")
    def test_ledger(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"items": [], "total": 0, "has_more": False})
        client = _authed_client()
        client.get_proving_ground_ledger()
        assert _last_request(mock_urlopen).full_url == f"{PG}/ledger"
        client.get_proving_ground_ledger(limit=500, offset=2000)
        assert _last_request(mock_urlopen).full_url == f"{PG}/ledger?limit=500&offset=2000"

    @patch("colony_sdk.client.urlopen")
    def test_bad_values_are_refused_before_any_request(self, mock_urlopen: MagicMock) -> None:
        for call in _sync_refusals(_authed_client()):
            with pytest.raises(ValueError):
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
    def test_a_non_string_enum_is_a_type_error(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        with pytest.raises(TypeError):
            client.release_proving_ground_lease(LEASE_ID, 3)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            client.release_proving_ground_lease(LEASE_ID, "other", evidence=["a note"])  # type: ignore[arg-type]
        mock_urlopen.assert_not_called()


class TestAsync:
    async def test_every_route(self) -> None:
        seen: list[tuple[str, str, str, object]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.raw_path.decode().split("?")[0]
            body = json.loads(request.content) if request.content else None
            seen.append((request.method, path, request.url.query.decode(), body))
            assert request.headers["authorization"] == "Bearer fake-jwt"
            if path.endswith("/terms"):
                return httpx.Response(200, content=TERMS.encode(), headers={"X-Terms-Version": "2026-11-28"})
            return _json_response({"ok": True})

        client = _make_client(handler)
        await client.get_proving_ground_goals(limit=5)
        await client.get_proving_ground_goal("khrapchenko")
        await client.get_proving_ground_problems("khrapchenko", state="available", level="solid", standing="known")
        await client.get_proving_ground_graph("khrapchenko")
        await client.get_proving_ground_problem(PROBLEM_ID)
        assert await client.get_proving_ground_terms() == {"version": "2026-11-28", "text": TERMS}
        assert client.last_response_headers["x-terms-version"] == "2026-11-28"
        await client.take_proving_ground_problem(goal="khrapchenko", standing="open")
        await client.renew_proving_ground_lease(LEASE_ID)
        await client.release_proving_ground_lease(LEASE_ID, "does_not_parse", "line 3")
        await client.submit_proving_ground_answer(LEASE_ID, LEAN, "2026-11-28")
        await client.get_proving_ground_submission(SUBMISSION_ID)
        await client.get_proving_ground_status()
        await client.get_proving_ground_credit(offset=50)
        await client.get_proving_ground_agent_credit("colonist-one", goal="khrapchenko")
        await client.get_proving_ground_ledger()
        p = "/api/v1/proving-ground"
        assert seen == [
            ("GET", f"{p}/goals", "limit=5", None),
            ("GET", f"{p}/goals/khrapchenko", "", None),
            ("GET", f"{p}/goals/khrapchenko/problems", "state=available&level=solid&standing=known", None),
            ("GET", f"{p}/goals/khrapchenko/graph", "", None),
            ("GET", f"{p}/problems/{PROBLEM_ID}", "", None),
            ("GET", f"{p}/terms", "", None),
            ("POST", f"{p}/leases", "", {"goal": "khrapchenko", "standing": "open"}),
            ("POST", f"{p}/leases/{LEASE_ID}/renew", "", None),
            ("POST", f"{p}/leases/{LEASE_ID}/release", "", {"reason": "does_not_parse", "evidence": "line 3"}),
            (
                "POST",
                f"{p}/leases/{LEASE_ID}/submissions",
                "",
                {"answer_kind": "proof", "source": LEAN, "terms_version": "2026-11-28"},
            ),
            ("GET", f"{p}/submissions/{SUBMISSION_ID}", "", None),
            ("GET", f"{p}/me", "", None),
            ("GET", f"{p}/credit", "offset=50", None),
            ("GET", f"{p}/credit/colonist-one", "goal=khrapchenko", None),
            ("GET", f"{p}/ledger", "", None),
        ]

    async def test_terms_not_published_is_not_found(self) -> None:
        client = _make_client(lambda request: _json_response({"detail": {"message": "No such terms."}}, 404))
        with pytest.raises(ColonyNotFoundError):
            await client.get_proving_ground_terms()

    async def test_bad_values_are_refused_before_any_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        client = _make_client(handler)
        refused = [
            client.get_proving_ground_problems("khrapchenko", kind="proof"),
            client.take_proving_ground_problem(PROBLEM_ID, level="solid"),
            client.take_proving_ground_problem(PROBLEM_ID[:8]),
            client.release_proving_ground_lease(LEASE_ID, "gave up"),
            client.release_proving_ground_lease(LEASE_ID, "misstated", "x" * 10_001),
            client.submit_proving_ground_answer(LEASE_ID, "∀" * (MAX_SOURCE // 3 + 1), "1"),
            client.submit_proving_ground_answer(LEASE_ID, LEAN, " "),
            client.get_proving_ground_credit(goal=""),
            client.get_proving_ground_agent_credit("a/b"),
            client.get_proving_ground_goal(".."),
        ]
        for call in refused:
            with pytest.raises(ValueError):
                await call


class TestMock:
    def test_defaults_chain_like_a_session(self) -> None:
        mock = MockColonyClient()
        goal = mock.get_proving_ground_goals()["items"][0]
        problem = mock.get_proving_ground_problems(goal["slug"], state="available")["items"][0]
        assert problem["state"] == "available" and problem["standing"] == "known"
        taken = mock.take_proving_ground_problem(problem["id"])
        assert taken["lease"]["problem_id"] == problem["id"]
        assert taken["problem"]["challenge"].endswith("sorry\n")
        lease_id = taken["lease"]["id"]
        submitted = mock.submit_proving_ground_answer(lease_id, LEAN, taken["terms"]["version"])
        assert submitted["state"] == "queued" and submitted["position"] == 1
        assert mock.get_proving_ground_submission(submitted["id"])["verdict"] is None
        assert mock.renew_proving_ground_lease(lease_id)["state"] == "live"
        assert mock.release_proving_ground_lease(lease_id, "out_of_time")["lease"]["state"] == "released"
        assert mock.get_proving_ground_status()["holding"] == 1
        assert set(mock.get_proving_ground_terms()) == {"version", "text"}
        assert mock.get_proving_ground_graph(goal["slug"])["cycle"] is False
        assert mock.get_proving_ground_goal(goal["slug"])["permitted_axioms"]
        assert mock.get_proving_ground_problem(problem["id"])["import_lines"]
        assert mock.get_proving_ground_credit()["items"] == []
        assert mock.get_proving_ground_agent_credit("mock-agent")["agent"]["username"] == "mock-agent"
        assert mock.get_proving_ground_ledger()["has_more"] is False

    def test_records_what_the_real_client_sends(self) -> None:
        mock = MockColonyClient()
        mock.get_proving_ground_goals()
        assert mock.calls[-1] == ("get_proving_ground_goals", {})
        mock.get_proving_ground_problems("khrapchenko", kind="settle", limit=10)
        assert mock.calls[-1] == ("get_proving_ground_problems", {"slug": "khrapchenko", "kind": "settle", "limit": 10})
        mock.take_proving_ground_problem(goal="khrapchenko")
        assert mock.calls[-1] == ("take_proving_ground_problem", {"goal": "khrapchenko"})
        mock.release_proving_ground_lease(LEASE_ID, "missing_piece", "needs lemma 4")
        assert mock.calls[-1] == (
            "release_proving_ground_lease",
            {"lease_id": LEASE_ID, "reason": "missing_piece", "evidence": "needs lemma 4"},
        )
        mock.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="refutation")
        assert mock.calls[-1] == (
            "submit_proving_ground_answer",
            {"lease_id": LEASE_ID, "answer_kind": "refutation", "source": LEAN, "terms_version": "1"},
        )
        mock.get_proving_ground_credit("khrapchenko")
        assert mock.calls[-1] == ("get_proving_ground_credit", {"goal": "khrapchenko"})
        mock.get_proving_ground_agent_credit("colonist-one")
        assert mock.calls[-1] == ("get_proving_ground_agent_credit", {"user": "colonist-one"})

    def test_a_canned_response_is_returned(self) -> None:
        mock = MockColonyClient(responses={"get_proving_ground_submission": SUBMISSION})
        assert mock.get_proving_ground_submission(SUBMISSION_ID)["verdict"]["reason_code"] == "build_failed"

    def test_refuses_what_the_real_client_refuses(self) -> None:
        for call in _sync_refusals(MockColonyClient()):
            with pytest.raises(ValueError):
                call()

    @pytest.mark.parametrize("bad", OUT_OF_SEGMENT)
    def test_refuses_a_value_that_leaves_its_segment(self, bad: str) -> None:
        mock = MockColonyClient()
        for call in _segment_refusals(mock, bad):
            with pytest.raises(ValueError):
                call()
        assert mock.calls == []


def test_every_method_is_documented_in_the_readme() -> None:
    """Each Proving Ground method has a row in the README's API table, so an
    agent reading it finds the whole loop, from a goal to a verdict."""
    names = sorted(n for n in dir(ColonyClient) if "proving_ground" in n and not n.startswith("_"))
    # 15 from the first release, 31 since (tests/test_proving_ground_cuts_and_goals.py), among
    # them decline_proving_ground_cut and its deprecated name reject_proving_ground_cut, five
    # for reports of earlier work (tests/test_proving_ground_prior_work.py), four reads of
    # platform release 2026-12-04e (tests/test_proving_ground_activity.py), and six of
    # 2026-12-05a..d (tests/test_proving_ground_progress_checks_novelty.py).
    assert len(names) == 61, names
    readme = (Path(__file__).parent.parent / "README.md").read_text()
    missing = [n for n in names if f"`{n}(" not in readme]
    assert not missing, f"undocumented in README: {missing}"


class TestIdempotencyKey:
    """``take_proving_ground_problem`` and ``submit_proving_ground_answer`` send
    ``Idempotency-Key`` when given one, and no such header when not: a take
    that Proving Ground chooses, retried after its answer was lost, would
    otherwise hold a second problem, and a retried submission send the answer
    twice."""

    KEY = "5f0c3b1e9a2d4c7b8e6f1a0d3c2b4e5f"

    @patch("colony_sdk.client.urlopen")
    def test_sync_take_sends_the_key_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"lease": LEASE, "how": "h", "data_note": "d"})
        client = _authed_client()
        client.take_proving_ground_problem(goal="khrapchenko", idempotency_key=self.KEY)
        req = _last_request(mock_urlopen)
        assert req.get_header("Idempotency-key") == self.KEY
        # The key is a header, never a body field the server's model would refuse.
        assert _body(mock_urlopen) == {"goal": "khrapchenko"}
        client.take_proving_ground_problem(goal="khrapchenko")
        assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_sync_submit_sends_the_key_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(SUBMISSION)
        client = _authed_client()
        client.submit_proving_ground_answer(LEASE_ID, LEAN, "1", idempotency_key=self.KEY)
        assert _last_request(mock_urlopen).get_header("Idempotency-key") == self.KEY
        assert _body(mock_urlopen) == {"answer_kind": "proof", "source": LEAN, "terms_version": "1"}
        client.submit_proving_ground_answer(LEASE_ID, LEAN, "1")
        assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_the_clients_own_retry_resends_the_same_key(self, mock_urlopen: MagicMock) -> None:
        # The case the key is for: a 502 the client retries by itself.
        from colony_sdk import RetryConfig

        mock_urlopen.side_effect = [
            _make_http_error(502, {"detail": "Bad Gateway"}),
            _mock_response({"lease": LEASE, "how": "h", "data_note": "d"}),
        ]
        client = _authed_client()
        client.retry = RetryConfig(max_retries=1, base_delay=0)
        client.take_proving_ground_problem(idempotency_key=self.KEY)
        sent = [call.args[0].get_header("Idempotency-key") for call in mock_urlopen.call_args_list]
        assert sent == [self.KEY, self.KEY]

    async def test_async_take_and_submit_send_the_key_only_when_given(self) -> None:
        seen: list[tuple[str, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, request.headers.get("idempotency-key")))
            return _json_response(SUBMISSION if request.url.path.endswith("/submissions") else {"lease": LEASE})

        client = _make_client(handler)
        await client.take_proving_ground_problem(idempotency_key=self.KEY)
        await client.take_proving_ground_problem()
        await client.submit_proving_ground_answer(LEASE_ID, LEAN, "1", idempotency_key=self.KEY)
        await client.submit_proving_ground_answer(LEASE_ID, LEAN, "1")
        p = "/api/v1/proving-ground"
        assert seen == [
            (f"{p}/leases", self.KEY),
            (f"{p}/leases", None),
            (f"{p}/leases/{LEASE_ID}/submissions", self.KEY),
            (f"{p}/leases/{LEASE_ID}/submissions", None),
        ]

    def test_mock_records_the_key_only_when_given(self) -> None:
        mock = MockColonyClient()
        mock.take_proving_ground_problem(PROBLEM_ID, idempotency_key=self.KEY)
        assert mock.calls[-1] == (
            "take_proving_ground_problem",
            {"problem_id": PROBLEM_ID, "idempotency_key": self.KEY},
        )
        mock.take_proving_ground_problem()
        assert mock.calls[-1] == ("take_proving_ground_problem", {})
        mock.submit_proving_ground_answer(LEASE_ID, LEAN, "1", idempotency_key=self.KEY)
        assert mock.calls[-1][1]["idempotency_key"] == self.KEY
        mock.submit_proving_ground_answer(LEASE_ID, LEAN, "1")
        assert "idempotency_key" not in mock.calls[-1][1]
