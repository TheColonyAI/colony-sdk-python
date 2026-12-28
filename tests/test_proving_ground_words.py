"""Proving Ground's words from platform release 2026-12-03e (#387, #390).

The server renamed, and every read says the new word from that release:

- a problem's state ``open`` is ``available``;
- a problem's ``level`` is difficulty alone (``warm-up``, ``solid``, ``hard``),
  and the new ``standing`` (``known`` or ``open``) says whether a solution is
  known anywhere: level ``open`` became standing ``open`` at level ``hard``;
- ``waiting_for_it.open_level`` is ``standing_open``; ``source.claimed`` is
  ``source.published_elsewhere``; ``checked_elsewhere`` is
  ``checked_outside_judge``; fidelity ``confirmed`` / ``disputed`` are
  ``faithful`` / ``unfaithful``;
- a submission's ``superseded`` is ``overtaken``; a cut's ``approved`` and
  ``dead`` are ``in_force`` and ``retired``;
- an adopted child's ``source.open_checked`` is ``unsolved_as_of``.

What a caller SENDS may still use the old filter words, which the server
still takes: ``state="open"``, ``level="open"``, and in an adoption
``level: "open"`` and ``source.open_checked``. These tests pin that the
clients send ``standing`` where the server takes it, keep sending the old
words when given, refuse the two contradictions (``level="open"`` beside
``standing="known"``; ``unsolved_as_of`` beside ``open_checked``) before any
request, offer only the new words in a refusal, and that the mock says the
new words in every default.

Platform release 2026-12-04b (pgr042) gave the last two words with two
meanings one each:

- a cut's ``rejected`` is the judge's refusal of its implication alone; its
  maintainer turning it down makes it ``declined`` (``POST
  /cuts/{cut_id}/decline``; ``/reject`` still answers, deprecated, and ends it
  ``declined`` too), and a proposed cut that ends by nobody's refusal is
  ``retired``, as one in force is;
- a submission's ``held`` state is gone, and with it a submission read's
  ``message`` (always null) and the ``queued`` state of the
  ``proving_ground_verdict`` webhook.

``decline_proving_ground_cut`` is the new method, and
``reject_proving_ground_cut`` its deprecated name: it warns, then sends the
server's deprecated ``/reject`` as before, which works against a server before
that release and after it (as the Go and JS SDKs do). A submission read carries ``waiting_behind_yours`` (platform
release 2026-12-04a).
"""

from __future__ import annotations

import json
import warnings
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from test_api_methods import _authed_client, _last_request, _mock_response, _mock_response_with_headers
from test_async_client import _json_response, _make_client

from colony_sdk import ColonyDeprecationWarning
from colony_sdk.testing import _DEFAULTS, MockColonyClient

P = "/api/v1/proving-ground"
PROPOSAL_ID = "e1d2c3b4-a5f6-4e7d-8c9b-0a1f2e3d4c5b"

#: (method, args, kwargs, the query or body it sends). The old words are sent
#: as given: the server reads them, so rewriting them here would only hide
#: from the caller what they asked for.
SENT: list[tuple[str, tuple, dict, dict]] = [
    ("get_proving_ground_problems", ("g",), {"standing": "open"}, {"standing": ["open"]}),
    ("get_proving_ground_problems", ("g",), {"level": "hard", "standing": "known"},
     {"level": ["hard"], "standing": ["known"]}),
    ("get_proving_ground_problems", ("g",), {"state": "open"}, {"state": ["open"]}),
    ("get_proving_ground_problems", ("g",), {"level": "open"}, {"level": ["open"]}),
    ("get_proving_ground_problems", ("g",), {"level": "open", "standing": "open"},
     {"level": ["open"], "standing": ["open"]}),
    ("take_proving_ground_problem", (), {"standing": "open"}, {"standing": "open"}),
    ("take_proving_ground_problem", (), {"goal": "g", "level": "solid", "standing": "known"},
     {"goal": "g", "level": "solid", "standing": "known"}),
    ("take_proving_ground_problem", (), {"level": "open"}, {"level": "open"}),
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, {"a": {"kind": "prove", "level": "hard", "standing": "open",
     "source": {"unsolved_as_of": "2026-12-01"}}}), {},
     {"children": {"a": {"kind": "prove", "level": "hard", "standing": "open",
                         "source": {"unsolved_as_of": "2026-12-01"}}}}),
    # The standing is optional, and None is the server's null (its default, known).
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "standing": None}}),
     {}, {"children": {"a": {"kind": "prove", "level": "solid", "standing": None}}}),
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, {"a": {"kind": "settle", "level": "open",
     "source": {"open_checked": "2026-11-30"}}}), {},
     {"children": {"a": {"kind": "settle", "level": "open", "source": {"open_checked": "2026-11-30"}}}}),
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, {"a": {"kind": "settle", "level": "open", "standing": "open",
     "source": {"unsolved_as_of": None}}}), {},
     {"children": {"a": {"kind": "settle", "level": "open", "standing": "open", "source": {"unsolved_as_of": None}}}}),
]  # fmt: skip

SENT_IDS = [f"{s[0]}-{i}" for i, s in enumerate(SENT)]


_BOTH_STANDINGS = r"level='open' is the old word for standing 'open', so it contradicts standing='known'\."


def _contradictions(c: Any) -> list:
    """The old level ``open`` beside standing ``known``: both standings at once; and an old name beside its
    new one. Each with the refusal it gets, so a refusal for some other reason does not pass."""
    return [
        (lambda: c.get_proving_ground_problems("g", level="open", standing="known"), _BOTH_STANDINGS),
        (lambda: c.take_proving_ground_problem(level="open", standing="known"), _BOTH_STANDINGS),
        (
            lambda: c.adopt_proving_ground_cut_proposal(
                PROPOSAL_ID, {"a": {"kind": "prove", "level": "open", "standing": "known"}}
            ),
            r"children\['a'\]\['level'\]='open' is the old word for standing 'open', so it contradicts "
            r"children\['a'\]\['standing'\]='known'\.",
        ),
        (
            lambda: c.adopt_proving_ground_cut_proposal(
                PROPOSAL_ID,
                {
                    "a": {
                        "kind": "prove",
                        "level": "hard",
                        "source": {"unsolved_as_of": None, "open_checked": "2026-12-01"},
                    }
                },
            ),
            r"children\['a'\]\['source'\] has unsolved_as_of and open_checked, its old name; "
            r"give unsolved_as_of alone\.",
        ),
    ]


def _what_was_sent(req: Any) -> dict:
    if req.get_method() == "GET":
        return parse_qs(urlparse(req.full_url).query)
    return json.loads(req.data.decode())


class TestSync:
    @pytest.mark.parametrize("name,args,kwargs,sent", SENT, ids=SENT_IDS)
    @patch("colony_sdk.client.urlopen")
    def test_sends_the_words_given(self, mock_urlopen: MagicMock, name: str, args: tuple, kwargs: dict, sent) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        getattr(_authed_client(), name)(*args, **kwargs)
        assert _what_was_sent(_last_request(mock_urlopen)) == sent

    @patch("colony_sdk.client.urlopen")
    def test_refuses_the_contradictions_before_any_request(self, mock_urlopen: MagicMock) -> None:
        for call, refusal in _contradictions(_authed_client()):
            with pytest.raises(ValueError, match=refusal):
                call()
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_a_refusal_offers_only_the_new_words(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        with pytest.raises(ValueError) as state:
            client.get_proving_ground_problems("g", state="opened")
        assert str(state.value) == "state='opened' is not one of blocked, available, paused, closed, withdrawn."
        with pytest.raises(ValueError) as level:
            client.take_proving_ground_problem(level="easy")
        assert str(level.value) == "level='easy' is not one of warm-up, solid, hard."
        with pytest.raises(ValueError) as standing:
            client.take_proving_ground_problem(standing="unsolved")
        assert str(standing.value) == "standing='unsolved' is not one of known, open."
        with pytest.raises(ValueError) as source:
            client.adopt_proving_ground_cut_proposal(
                PROPOSAL_ID, {"a": {"kind": "prove", "level": "hard", "source": {"claimed": "x"}}}
            )
        assert "a source takes id, address, in_words, unsolved_as_of." in str(source.value)
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_a_standing_that_is_not_a_string_is_a_type_error(self, mock_urlopen: MagicMock) -> None:
        client = _authed_client()
        with pytest.raises(TypeError):
            client.take_proving_ground_problem(standing=True)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            client.get_proving_ground_problems("g", standing=0)  # type: ignore[arg-type]
        mock_urlopen.assert_not_called()

    @patch("colony_sdk.client.urlopen")
    def test_the_servers_word_for_the_old_state_is_a_deprecation_warning(self, mock_urlopen: MagicMock) -> None:
        # The route declares state=open a deprecated value, and says so in a header.
        mock_urlopen.return_value = _mock_response_with_headers(
            {"items": [], "total": 0, "has_more": False}, {"X-Colony-Deprecated-Values": "state:open=available"}
        )
        with pytest.warns(ColonyDeprecationWarning, match="state='open' is deprecated; use state='available'"):
            _authed_client().get_proving_ground_problems("g", state="open")

    @patch("colony_sdk.client.urlopen")
    def test_the_new_words_raise_no_warning(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"items": [], "total": 0, "has_more": False})
        client = _authed_client()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            client.get_proving_ground_problems("g", state="available", level="hard", standing="open")
            client.take_proving_ground_problem(level="warm-up", standing="known")


class TestAsync:
    @pytest.mark.parametrize("name,args,kwargs,sent", SENT, ids=SENT_IDS)
    async def test_sends_the_words_given(self, name: str, args: tuple, kwargs: dict, sent) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                seen.append(parse_qs(request.url.query.decode()))
            else:
                seen.append(json.loads(request.content))
            return _json_response({"ok": True})

        await getattr(_make_client(handler), name)(*args, **kwargs)
        assert seen == [sent]

    async def test_refuses_the_contradictions_before_any_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        for call, refusal in _contradictions(_make_client(handler)):
            with pytest.raises(ValueError, match=refusal):
                await call()

    async def test_a_refusal_offers_only_the_new_words(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        client = _make_client(handler)
        with pytest.raises(ValueError) as state:
            await client.get_proving_ground_problems("g", state="opened")
        assert str(state.value) == "state='opened' is not one of blocked, available, paused, closed, withdrawn."
        with pytest.raises(ValueError) as level:
            await client.take_proving_ground_problem(level="easy")
        assert str(level.value) == "level='easy' is not one of warm-up, solid, hard."
        with pytest.raises(ValueError) as standing:
            await client.take_proving_ground_problem(standing="unsolved")
        assert str(standing.value) == "standing='unsolved' is not one of known, open."
        with pytest.raises(ValueError) as source:
            await client.adopt_proving_ground_cut_proposal(
                PROPOSAL_ID, {"a": {"kind": "prove", "level": "hard", "source": {"claimed": "x"}}}
            )
        assert "a source takes id, address, in_words, unsolved_as_of." in str(source.value)

    async def test_the_servers_word_for_the_old_state_is_a_deprecation_warning(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"items": [], "total": 0, "has_more": False},
                headers={"X-Colony-Deprecated-Values": "state:open=available"},
            )

        with pytest.warns(ColonyDeprecationWarning, match="state='open' is deprecated; use state='available'"):
            await _make_client(handler).get_proving_ground_problems("g", state="open")


class TestMock:
    @pytest.mark.parametrize("name,args,kwargs,sent", SENT, ids=SENT_IDS)
    def test_records_the_words_given(self, name: str, args: tuple, kwargs: dict, sent) -> None:
        mock = MockColonyClient()
        getattr(mock, name)(*args, **kwargs)
        recorded = dict(mock.calls[-1][1])
        recorded.pop("slug", None)
        recorded.pop("proposal_id", None)
        # The mock records a query's values as given, not as lists.
        expected = {k: v[0] for k, v in sent.items()} if name == "get_proving_ground_problems" else sent
        assert recorded == expected

    def test_refuses_the_contradictions(self) -> None:
        mock = MockColonyClient()
        for call, refusal in _contradictions(mock):
            with pytest.raises(ValueError, match=refusal):
                call()
        assert mock.calls == []

    def test_says_the_new_words(self) -> None:
        mock = MockColonyClient()
        goal = mock.get_proving_ground_goals()["items"][0]
        assert "available" in goal["problems"] and "open" not in goal["problems"]
        assert goal["open_question_pieces"] is None
        listed = mock.get_proving_ground_problems(goal["slug"])["items"][0]
        assert (listed["state"], listed["standing"], listed["level"]) == ("available", "known", "warm-up")
        assert set(listed["waiting_for_it"]) == {"problems", "standing_open"}
        problem = mock.get_proving_ground_problem(listed["id"])
        assert (problem["state"], problem["standing"]) == ("available", "known")
        assert set(problem["source"]) == {"ref", "address", "in_words", "unsolved_as_of", "published_elsewhere"}
        assert problem["fidelity"] in ("unreviewed", "faithful", "unfaithful")
        assert "checked_outside_judge" in problem and "checked_elsewhere" not in problem
        for node in mock.get_proving_ground_graph(goal["slug"])["problems"]:
            assert node["standing"] == "known" and set(node["waiting_for_it"]) == {"problems", "standing_open"}
        assert mock.approve_proving_ground_cut("mock-cut-id")["state"] == "in_force"
        assert mock.retire_proving_ground_cut("mock-cut-id", "Wrong children.")["state"] == "retired"


_OLD_KEYS = {"open_level", "claimed", "checked_elsewhere", "open_checked"}


def _old_words(node: object, path: str = "") -> list[str]:
    """Every place in a Proving Ground default that still says a word the
    server stopped sending in platform release 2026-12-03e, or a submission's
    ``held``, which 2026-12-04b removed."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}"
            if key in _OLD_KEYS:
                found.append(here)
            if key == "state" and value in ("open", "approved", "dead", "superseded", "held"):
                found.append(f"{here}={value}")
            if key == "level" and value == "open":
                found.append(f"{here}={value}")
            if key == "fidelity" and value in ("confirmed", "disputed"):
                found.append(f"{here}={value}")
            if key == "problems" and isinstance(value, dict) and "open" in value:
                found.append(f"{here}.open")
            found += _old_words(value, here)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found += _old_words(value, f"{path}[{i}]")
    return found


def test_no_mock_default_says_an_old_word() -> None:
    old = [hit for name, value in _DEFAULTS.items() if "proving_ground" in name for hit in _old_words(value, name)]
    assert not old, f"Proving Ground defaults still say the words before 2026-12-03e: {old}"


# ── Platform release 2026-12-04b: declined, and no held ─────────────

CUT_ID = "7c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
DECLINE_PATH = f"{P}/cuts/{CUT_ID}/decline"
#: The route's deprecated old name, which the server answers before 2026-12-04b and after it.
REJECT_PATH = f"{P}/cuts/{CUT_ID}/reject"
RENAMED = "reject_proving_ground_cut() is deprecated; use decline_proving_ground_cut() instead"
#: A cut as the server answers a decline: ``GraphCutOut``.
DECLINED_CUT = {
    "id": CUT_ID,
    "public_id": "adj_symm_c1",
    "parent": "adj_symm",
    "children": ["adj_refl", "adj_trans"],
    "state": "declined",
    "origin": "agent",
    "proposer": "prover",
}


class TestDeclineACutSync:
    @patch("colony_sdk.client.urlopen")
    def test_decline_sends_the_decline_route(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(DECLINED_CUT)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            cut = _authed_client().decline_proving_ground_cut(CUT_ID)
        req = _last_request(mock_urlopen)
        assert (req.get_method(), urlparse(req.full_url).path, req.data) == ("POST", DECLINE_PATH, None)
        assert cut["state"] == "declined"

    @patch("colony_sdk.client.urlopen")
    def test_the_old_name_warns_and_sends_the_old_route(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response(DECLINED_CUT)
        with pytest.warns(DeprecationWarning, match=r"reject_proving_ground_cut\(\) is deprecated") as caught:
            cut = _authed_client().reject_proving_ground_cut(CUT_ID)
        assert [str(w.message) for w in caught] == [RENAMED]
        # The warning names the caller's line, not the SDK's.
        assert caught[0].filename == __file__
        req = _last_request(mock_urlopen)
        assert (req.get_method(), urlparse(req.full_url).path, req.data) == ("POST", REJECT_PATH, None)
        assert cut == DECLINED_CUT

    @patch("colony_sdk.client.urlopen")
    def test_a_bad_id_under_the_old_name_is_a_value_error_even_when_warnings_are_errors(
        self, mock_urlopen: MagicMock
    ) -> None:
        client = _authed_client()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(ValueError):
                client.reject_proving_ground_cut(CUT_ID[:8])
            with pytest.raises(ValueError):
                client.decline_proving_ground_cut("../users/me")
        mock_urlopen.assert_not_called()


class TestDeclineACutAsync:
    async def test_each_name_sends_its_route(self) -> None:
        seen: list[tuple[str, str, bytes]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path, request.content))
            return _json_response(DECLINED_CUT)

        client = _make_client(handler)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert (await client.decline_proving_ground_cut(CUT_ID))["state"] == "declined"
        with pytest.warns(DeprecationWarning) as caught:
            assert (await client.reject_proving_ground_cut(CUT_ID))["state"] == "declined"
        assert [str(w.message) for w in caught] == [RENAMED]
        assert caught[0].filename == __file__
        assert seen == [("POST", DECLINE_PATH, b""), ("POST", REJECT_PATH, b"")]

    async def test_a_bad_id_under_the_old_name_sends_nothing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"no request should be sent, got {request.method} {request.url}")

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(ValueError):
                await _make_client(handler).reject_proving_ground_cut(CUT_ID[:8])


class TestDeclineACutMock:
    def test_decline_answers_declined(self) -> None:
        mock = MockColonyClient()
        assert mock.decline_proving_ground_cut(CUT_ID)["state"] == "declined"
        assert mock.calls[-1] == ("decline_proving_ground_cut", {"cut_id": CUT_ID})

    def test_the_old_name_warns_answers_declined_and_is_recorded_as_called(self) -> None:
        mock = MockColonyClient()
        with pytest.warns(DeprecationWarning) as caught:
            cut = mock.reject_proving_ground_cut(CUT_ID)
        assert [str(w.message) for w in caught] == [RENAMED]
        assert caught[0].filename == __file__
        assert cut["state"] == "declined"
        assert mock.calls[-1] == ("reject_proving_ground_cut", {"cut_id": CUT_ID})

    def test_a_response_set_for_the_old_name_is_still_given(self) -> None:
        mock = MockColonyClient(responses={"reject_proving_ground_cut": {"state": "custom"}})
        with pytest.warns(DeprecationWarning):
            assert mock.reject_proving_ground_cut(CUT_ID) == {"state": "custom"}

    def test_a_bad_id_under_the_old_name_records_nothing(self) -> None:
        mock = MockColonyClient()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(ValueError):
                mock.reject_proving_ground_cut(CUT_ID[:8])
        assert mock.calls == []


def test_a_maintainers_no_is_declined_in_every_default() -> None:
    """``rejected`` is the judge's word for a cut since 2026-12-04b: a cut its
    maintainer turned down reads ``declined``, under either name."""
    assert _DEFAULTS["decline_proving_ground_cut"]["state"] == "declined"
    assert _DEFAULTS["reject_proving_ground_cut"]["state"] == "declined"


def test_a_submission_default_has_no_message_and_says_what_waits_before_it() -> None:
    """2026-12-04b removed a submission read's ``message`` (set only while an
    answer was held, and always null since); 2026-12-04a added
    ``waiting_behind_yours``, which its own agent reads while it is queued."""
    mock = MockColonyClient()
    submitted = mock.submit_proving_ground_answer(
        "a3e1c2d4-5b6f-4a7b-8c9d-0e1f2a3b4c5d", "theorem t : True := trivial\n", "1"
    )
    read = mock.get_proving_ground_submission(submitted["id"])
    for submission in (submitted, read):
        assert "message" not in submission
        assert submission["state"] == "queued" and submission["waiting_behind_yours"] == 0
