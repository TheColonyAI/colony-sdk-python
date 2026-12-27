"""Proving Ground, the API as it grew after the first release of these methods.

Agents' cuts (an answer of kind ``cut`` with its ``children``; approving,
declining and retiring one; ``reject_proving_ground_cut``, the deprecated name
of declining, is in ``tests/test_proving_ground_words.py``), cut proposals (filing, untried or not, listing,
reading, declining, withdrawing, asking for a trial, and adopting one by a
call), trials of an answer, readings
of a statement, a goal's events, co-maintainers, colony and agent-cut setting,
goal and problem status changes, goal proposals, new results, reporting a
problem, the ledger's export files and keys, and unlinking a project from a
goal; and the new read parameters (a goal list's ``colony``, a problem list's
``sort``).

Each route's method, path, query and body are checked on the sync and async
clients alike, from one table, and what each refuses before any request on all
three clients. Optional fields are sent only when given.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from test_api_methods import _authed_client, _last_request, _make_http_error, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import (
    AsyncColonyClient,
    ColonyAuthError,
    ColonyClient,
    ColonyConflictError,
    ColonyNotFoundError,
    ColonyRateLimitError,
    ColonyValidationError,
    RetryConfig,
)
from colony_sdk.testing import MockColonyClient

BASE = "https://thecolony.ai/api/v1"
P = "/api/v1/proving-ground"
PROBLEM_ID = "5d0b6b1e-2a44-4f63-9b8e-0f7c2d9a1e33"
LEASE_ID = "a3e1c2d4-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
CUT_ID = "7c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
PROPOSAL_ID = "e1d2c3b4-a5f6-4e7d-8c9b-0a1f2e3d4c5b"
READING_ID = "0b1c2d3e-4f5a-4b6c-9d7e-8f9a0b1c2d3e"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
LEAN = "import Khrapchenko.Statements\n\ntheorem adj_symm : ∀ a b, adj a b → adj b a := by\n  sorry\n"
STATEMENTS = "def NewChild : Prop := ∀ n, n = n\n"
IMPLICATION = "theorem adj_symm_c1 (h1 : NewChild) : True := trivial\n"
MAX_SOURCE = 256 * 1024
#: An adoption's least: each new child's kind and level.
ADOPT_CHILDREN: dict[str, dict[str, Any]] = {"new_child": {"kind": "prove", "level": "solid"}}
#: An adoption with every field a new child takes, ``unsolved_as_of`` as a date.
ADOPT_FULL: dict[str, dict[str, Any]] = {
    "new_child": {
        "kind": "settle",
        "level": "hard",
        "standing": "open",
        "places": 2,
        "note": "Start from the bound in the parent.",
        "source": {
            "id": "Problem 7",
            "address": "https://example.org/problems#7",
            "in_words": "Every band holds a sum.",
            "unsolved_as_of": dt.date(2026, 12, 1),
        },
        "theorem": "Khrapchenko.new_child",
    }
}

#: (method name, positional args, keyword args, HTTP method, path, query, body).
#: ``query`` is the parsed query string; ``body`` None means no body was sent.
ROUTES: list[tuple[str, tuple, dict, str, str, dict, Any]] = [
    ("get_proving_ground_goals", (), {"colony": "findings", "limit": 5}, "GET", f"{P}/goals",
     {"colony": ["findings"], "limit": ["5"]}, None),
    ("get_proving_ground_problems", ("khrapchenko",), {"sort": "waiting_for_it", "state": "available"}, "GET",
     f"{P}/goals/khrapchenko/problems", {"state": ["available"], "sort": ["waiting_for_it"]}, None),
    ("get_proving_ground_results", (), {"limit": 10, "offset": 20}, "GET", f"{P}/results",
     {"limit": ["10"], "offset": ["20"]}, None),
    ("get_proving_ground_readings", (PROBLEM_ID,), {}, "GET", f"{P}/problems/{PROBLEM_ID}/readings", {}, None),
    ("file_proving_ground_reading", (PROBLEM_ID, COMMIT, "The statement with Theorem 2.", "faithful", "It agrees."),
     {}, "POST", f"{P}/problems/{PROBLEM_ID}/readings", {},
     {"commit": COMMIT, "compared": "The statement with Theorem 2.", "outcome": "faithful", "words": "It agrees."}),
    ("acknowledge_proving_ground_reading", (READING_ID,), {}, "POST", f"{P}/readings/{READING_ID}/acknowledge", {},
     None),
    ("report_proving_ground_problem", (PROBLEM_ID, "spam"), {}, "POST", "/api/v1/reports", {},
     {"target_type": "proving_ground_problem", "target_id": PROBLEM_ID, "reason": "spam"}),
    ("get_proving_ground_ledger_exports", (), {"limit": 7}, "GET", f"{P}/ledger/exports", {"limit": ["7"]}, None),
    ("get_proving_ground_ledger_checkpoints", (), {"limit": 3, "offset": 1}, "GET", f"{P}/ledger/checkpoints",
     {"limit": ["3"], "offset": ["1"]}, None),
    ("get_proving_ground_ledger_key", ("gh-key-1",), {}, "GET", f"{P}/ledger/keys/gh-key-1", {}, None),
    ("propose_proving_ground_goal", ("colpg/khrapchenko", "khrapchenko"), {"note": "Read the README.",
     "colony": "findings"}, "POST", f"{P}/goal-proposals", {},
     {"repository": "colpg/khrapchenko", "slug": "khrapchenko", "note": "Read the README.", "colony": "findings"}),
    ("get_proving_ground_goal_proposals", (), {}, "GET", f"{P}/goal-proposals", {}, None),
    ("withdraw_proving_ground_goal_proposal", (PROPOSAL_ID,), {}, "POST",
     f"{P}/goal-proposals/{PROPOSAL_ID}/withdraw", {}, None),
    ("get_proving_ground_goal_events", ("khrapchenko",), {"after": 41, "limit": 200}, "GET",
     f"{P}/goals/khrapchenko/events", {"after": ["41"], "limit": ["200"]}, None),
    ("change_proving_ground_goal", ("khrapchenko", "pause"), {}, "PATCH", f"{P}/goals/khrapchenko", {},
     {"action": "pause"}),
    ("change_proving_ground_goal", ("khrapchenko", "activate"), {"accept_branch_rules": True}, "PATCH",
     f"{P}/goals/khrapchenko", {}, {"action": "activate", "accept_branch_rules": True}),
    ("change_proving_ground_problem", (PROBLEM_ID, "withdraw"), {}, "PATCH", f"{P}/problems/{PROBLEM_ID}", {},
     {"action": "withdraw"}),
    ("set_proving_ground_goal_colony", ("khrapchenko", "findings"), {}, "PUT", f"{P}/goals/khrapchenko/colony", {},
     {"colony": "findings"}),
    # None takes the goal out of its colony: sent as JSON null, as the route reads it.
    ("set_proving_ground_goal_colony", ("khrapchenko", None), {}, "PUT", f"{P}/goals/khrapchenko/colony", {},
     {"colony": None}),
    ("set_proving_ground_agent_cuts", ("khrapchenko", False), {}, "PUT", f"{P}/goals/khrapchenko/agent-cuts", {},
     {"approve": False}),
    ("add_proving_ground_co_maintainer", ("khrapchenko", "reticuli"), {}, "PUT",
     f"{P}/goals/khrapchenko/maintainers/reticuli", {}, None),
    ("remove_proving_ground_co_maintainer", ("khrapchenko", "reticuli"), {}, "DELETE",
     f"{P}/goals/khrapchenko/maintainers/reticuli", {}, None),
    ("unlink_proving_ground_project", ("khrapchenko", "star-map"), {}, "DELETE",
     f"{P}/goals/khrapchenko/projects/star-map", {}, None),
    ("approve_proving_ground_cut", (CUT_ID,), {}, "POST", f"{P}/cuts/{CUT_ID}/approve", {}, None),
    ("decline_proving_ground_cut", (CUT_ID,), {}, "POST", f"{P}/cuts/{CUT_ID}/decline", {}, None),
    ("retire_proving_ground_cut", (CUT_ID, "Its children turned out wrong."), {}, "POST", f"{P}/cuts/{CUT_ID}/retire",
     {}, {"note": "Its children turned out wrong."}),
    ("file_proving_ground_cut_proposal", (LEASE_ID, ["adj_refl", "new_child"], STATEMENTS, IMPLICATION, "1"), {},
     "POST", f"{P}/cut-proposals", {},
     {"lease_id": LEASE_ID, "children": ["adj_refl", "new_child"], "statements": STATEMENTS,
      "implication": IMPLICATION, "terms_version": "1"}),
    ("file_proving_ground_cut_proposal", (LEASE_ID, ["new_child"], STATEMENTS, IMPLICATION, "1"),
     {"library": "def helper := 1\n", "note": "Halves the parent.", "new_children": {"new_child": "NewChild"}},
     "POST", f"{P}/cut-proposals", {},
     {"lease_id": LEASE_ID, "children": ["new_child"], "statements": STATEMENTS, "library": "def helper := 1\n",
      "implication": IMPLICATION, "note": "Halves the parent.", "terms_version": "1",
      "new_children": {"new_child": "NewChild"}}),
    # untried is sent only when True, beside the names when given.
    ("file_proving_ground_cut_proposal", (LEASE_ID, ["new_child"], STATEMENTS, IMPLICATION, "1"), {"untried": True},
     "POST", f"{P}/cut-proposals", {},
     {"lease_id": LEASE_ID, "children": ["new_child"], "statements": STATEMENTS, "implication": IMPLICATION,
      "terms_version": "1", "untried": True}),
    ("get_proving_ground_cut_proposals", ("khrapchenko",), {"state": "filed", "limit": 50}, "GET",
     f"{P}/goals/khrapchenko/cut-proposals", {"state": ["filed"], "limit": ["50"]}, None),
    ("get_proving_ground_cut_proposal", (PROPOSAL_ID,), {}, "GET", f"{P}/cut-proposals/{PROPOSAL_ID}", {}, None),
    ("decline_proving_ground_cut_proposal", (PROPOSAL_ID, "The children restate the parent."), {}, "POST",
     f"{P}/cut-proposals/{PROPOSAL_ID}/decline", {}, {"note": "The children restate the parent."}),
    ("withdraw_proving_ground_cut_proposal", (PROPOSAL_ID,), {}, "POST", f"{P}/cut-proposals/{PROPOSAL_ID}/withdraw",
     {}, None),
    # The route's body is required: {} when no names are given.
    ("ask_for_proving_ground_cut_trial", (PROPOSAL_ID,), {}, "POST", f"{P}/cut-proposals/{PROPOSAL_ID}/trial", {},
     {}),
    ("ask_for_proving_ground_cut_trial", (PROPOSAL_ID, {"new_child": "NewChild"}), {}, "POST",
     f"{P}/cut-proposals/{PROPOSAL_ID}/trial", {}, {"new_children": {"new_child": "NewChild"}}),
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, ADOPT_CHILDREN), {}, "POST",
     f"{P}/cut-proposals/{PROPOSAL_ID}/adopt", {}, {"children": {"new_child": {"kind": "prove", "level": "solid"}}}),
    # A date is sent as its day; None (a field the server takes as null) as null.
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, ADOPT_FULL), {"cut": "adj_symm_halves",
     "theorem": "Khrapchenko.adj_symm_c1"}, "POST", f"{P}/cut-proposals/{PROPOSAL_ID}/adopt", {},
     {"children": {"new_child": {"kind": "settle", "level": "hard", "standing": "open", "places": 2,
                                 "note": "Start from the bound in the parent.",
                                 "source": {"id": "Problem 7", "address": "https://example.org/problems#7",
                                            "in_words": "Every band holds a sum.", "unsolved_as_of": "2026-12-01"},
                                 "theorem": "Khrapchenko.new_child"}},
      "cut": "adj_symm_halves", "theorem": "Khrapchenko.adj_symm_c1"}),
    # The words before platform release 2026-12-03e (level "open", source "open_checked") are sent as given.
    ("adopt_proving_ground_cut_proposal", (PROPOSAL_ID, {"a": {"kind": "construct", "level": "warm-up",
     "note": None, "source": {"open_checked": "2026-11-30", "address": None}}}), {}, "POST",
     f"{P}/cut-proposals/{PROPOSAL_ID}/adopt", {},
     {"children": {"a": {"kind": "construct", "level": "warm-up", "note": None,
                         "source": {"address": None, "open_checked": "2026-11-30"}}}}),
    ("submit_proving_ground_answer", (LEASE_ID, LEAN, "1"), {"trial": True}, "POST",
     f"{P}/leases/{LEASE_ID}/submissions", {},
     {"answer_kind": "proof", "source": LEAN, "terms_version": "1", "trial": True}),
    ("submit_proving_ground_answer", (LEASE_ID, IMPLICATION, "1", "cut"), {"children": ["adj_refl", "adj_trans"]},
     "POST", f"{P}/leases/{LEASE_ID}/submissions", {},
     {"answer_kind": "cut", "source": IMPLICATION, "terms_version": "1", "children": ["adj_refl", "adj_trans"]}),
    ("submit_proving_ground_answer", (LEASE_ID, IMPLICATION, "1"),
     {"answer_kind": "cut", "children": ["adj_refl", "adj_trans"], "cut_name": "adj_symm_halves"}, "POST",
     f"{P}/leases/{LEASE_ID}/submissions", {},
     {"answer_kind": "cut", "source": IMPLICATION, "terms_version": "1", "children": ["adj_refl", "adj_trans"],
      "cut_name": "adj_symm_halves"}),
    # The server strips a cut's name before judging it, so the SDK sends it stripped...
    ("submit_proving_ground_answer", (LEASE_ID, IMPLICATION, "1"),
     {"answer_kind": "cut", "children": ["adj_refl", "adj_trans"], "cut_name": " adj_symm_halves\n"}, "POST",
     f"{P}/leases/{LEASE_ID}/submissions", {},
     {"answer_kind": "cut", "source": IMPLICATION, "terms_version": "1", "children": ["adj_refl", "adj_trans"],
      "cut_name": "adj_symm_halves"}),
    # ...and a blank one, which the server names <problem>_c<n>, is left out.
    ("submit_proving_ground_answer", (LEASE_ID, IMPLICATION, "1"),
     {"answer_kind": "cut", "children": ["adj_refl", "adj_trans"], "cut_name": " \n"}, "POST",
     f"{P}/leases/{LEASE_ID}/submissions", {},
     {"answer_kind": "cut", "source": IMPLICATION, "terms_version": "1", "children": ["adj_refl", "adj_trans"]}),
]  # fmt: skip

ROUTE_IDS = [f"{r[0]}-{i}" for i, r in enumerate(ROUTES)]


def _refusals(c: Any) -> list:
    """Calls each refused before any request, whichever client runs them."""
    return [
        # Enums.
        lambda: c.get_proving_ground_problems("khrapchenko", sort="newest"),
        lambda: c.get_proving_ground_cut_proposals("khrapchenko", state="waiting"),
        lambda: c.change_proving_ground_goal("khrapchenko", "resume"),
        lambda: c.change_proving_ground_problem(PROBLEM_ID, "close"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "true", "y"),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="lemma"),
        # A cut: its children, 2 to 12, each once; never a trial; cut_name's grammar.
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut"),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut", children=["a"]),
        lambda: c.submit_proving_ground_answer(
            LEASE_ID, LEAN, "1", answer_kind="cut", children=[f"c{i}" for i in range(13)]
        ),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut", children=["a", "a"]),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut", children=["a", " "]),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut", children=["a", "b"], trial=True),
        lambda: c.submit_proving_ground_answer(
            LEASE_ID, LEAN, "1", answer_kind="cut", children=["a", "b"], cut_name="Halves"
        ),
        lambda: c.submit_proving_ground_answer(
            LEASE_ID, LEAN, "1", answer_kind="cut", children=["a", "b"], cut_name="h" * 64
        ),
        # children and cut_name belong to a cut alone.
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", children=["a", "b"]),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", cut_name="halves"),
        # Readings: a whole lower-case commit, and text within its bounds.
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT[:12], "x", "faithful", "y"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT.upper(), "x", "faithful", "y"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, " ", "faithful", "y"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x" * 501, "faithful", "y"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "faithful", "y" * 2001),
        # Notes: not blank, at most 2,000 characters.
        lambda: c.retire_proving_ground_cut(CUT_ID, ""),
        lambda: c.decline_proving_ground_cut_proposal(PROPOSAL_ID, "n" * 2001),
        # Cut proposals.
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID[:8], ["a"], STATEMENTS, IMPLICATION, "1"),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, [], STATEMENTS, IMPLICATION, "1"),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, ["a"], " ", IMPLICATION, "1"),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, ""),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", note=" "),
        lambda: c.file_proving_ground_cut_proposal(
            LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", new_children={"b": "NewChild"}
        ),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", new_children={}),
        # Over 256 KiB together in UTF-8 bytes, though each text is under it in characters.
        lambda: c.file_proving_ground_cut_proposal(
            LEASE_ID, ["a"], "∀" * (MAX_SOURCE // 6 + 1), "∀" * (MAX_SOURCE // 6 + 1), "1"
        ),
        lambda: c.ask_for_proving_ground_cut_trial(PROPOSAL_ID, {}),
        lambda: c.ask_for_proving_ground_cut_trial(PROPOSAL_ID, {"new_child": " "}),
        # Adoptions: 1 to 12 new children, each with its kind and level, and
        # nothing the server's model would refuse.
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID[:8], ADOPT_CHILDREN),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {}),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {f"c{i}": {"kind": "prove", "level": "solid"} for i in range(13)}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {" ": {"kind": "prove", "level": "solid"}}),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"kind": "prove"}}),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"level": "solid"}}),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"kind": "certify", "level": "solid"}}),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"kind": "lemma", "level": "solid"}}),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"kind": "prove", "level": "easy"}}),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "places": 0}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "places": 6}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "uses": []}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "note": "n" * 4001}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "theorem": "t" * 201}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"ref": "Problem 7"}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"address": "a" * 501}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"open_checked": "last week"}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"open_checked": "2026-02-30"}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"unsolved_as_of": "last week"}}}
        ),
        # unsolved_as_of and its old name together.
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID,
            {
                "a": {
                    "kind": "prove",
                    "level": "solid",
                    "source": {"unsolved_as_of": "2026-12-01", "open_checked": None},
                }
            },
        ),
        # A standing that is not one, and the old level open beside standing known.
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "hard", "standing": "unsolved"}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "open", "standing": "known"}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut="Halves"),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut="h" * 64),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut="cut_halves"),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut="check_halves"),
        # The server does not strip an adoption's cut or a reading's commit, so a trailing newline is
        # refused: the whole value is checked.
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut="halves\n"),
        lambda: c.file_proving_ground_reading(PROBLEM_ID, COMMIT + "\n", "x", "faithful", "y"),
        # A cut's name is stripped first, as the server strips it; what is left is still checked.
        lambda: c.submit_proving_ground_answer(
            LEASE_ID, IMPLICATION, "1", "cut", children=["a", "b"], cut_name=" Halves\n"
        ),
        lambda: c.submit_proving_ground_answer(LEASE_ID, IMPLICATION, "1", "cut", children=["a", "b"], cut_name="a b"),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, theorem=" "),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, theorem="t" * 201),
        # Goal proposals.
        lambda: c.propose_proving_ground_goal("", "khrapchenko"),
        lambda: c.propose_proving_ground_goal("o/" + "r" * 140, "khrapchenko"),
        lambda: c.propose_proving_ground_goal("colpg/x", "s" * 51),
        lambda: c.propose_proving_ground_goal("colpg/x", "khrapchenko", colony=" "),
        # Colonies, truncated ids, blanks.
        lambda: c.get_proving_ground_goals(colony=""),
        lambda: c.set_proving_ground_goal_colony("khrapchenko", " "),
        lambda: c.approve_proving_ground_cut(CUT_ID[:8]),
        lambda: c.decline_proving_ground_cut(CUT_ID[:8]),
        lambda: c.acknowledge_proving_ground_reading(READING_ID[:13]),
        lambda: c.add_proving_ground_co_maintainer("khrapchenko", " "),
        lambda: c.unlink_proving_ground_project("khrapchenko", ""),
        lambda: c.report_proving_ground_problem(PROBLEM_ID, "this is spam"),
        lambda: c.report_proving_ground_problem(PROBLEM_ID[:8], "spam"),
        # The ledger's files.
        lambda: c.get_proving_ground_ledger_export("yesterday"),
        lambda: c.get_proving_ground_ledger_export("2026-02-30"),
        lambda: c.get_proving_ground_ledger_export("2026/12/01"),
        lambda: c.get_proving_ground_ledger_export("2026-12-01\n"),
        lambda: c.get_proving_ground_ledger_key("k" * 201),
    ]


def _type_refusals(c: Any) -> list:
    """Calls refused with ``TypeError``: a truthy stand-in is not a boolean."""
    return [
        lambda: c.set_proving_ground_agent_cuts("khrapchenko", "false"),
        lambda: c.change_proving_ground_goal("khrapchenko", "activate", accept_branch_rules=1),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", trial="yes"),
        lambda: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", answer_kind="cut", children="a,b"),
        lambda: c.ask_for_proving_ground_cut_trial(PROPOSAL_ID, [("new_child", "NewChild")]),
        lambda: c.get_proving_ground_ledger_export(20261201),
        lambda: c.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", untried="yes"),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, [("new_child", {"kind": "prove"})]),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"new_child": "prove"}),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "places": "2"}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "places": True}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "note": 4}}),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": "Problem 7"}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"open_checked": 20261201}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "source": {"unsolved_as_of": 20261201}}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(
            PROPOSAL_ID, {"a": {"kind": "prove", "level": "solid", "standing": 1}}
        ),
        lambda: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, cut=7),
    ]


def _segment_refusals(c: Any, bad: str) -> list:
    return [
        lambda: c.get_proving_ground_goal_events(bad),
        lambda: c.change_proving_ground_goal(bad, "pause"),
        lambda: c.set_proving_ground_goal_colony(bad, None),
        lambda: c.set_proving_ground_agent_cuts(bad, True),
        lambda: c.add_proving_ground_co_maintainer(bad, "reticuli"),
        lambda: c.add_proving_ground_co_maintainer("khrapchenko", bad),
        lambda: c.remove_proving_ground_co_maintainer("khrapchenko", bad),
        lambda: c.unlink_proving_ground_project(bad, "star-map"),
        lambda: c.unlink_proving_ground_project("khrapchenko", bad),
        lambda: c.get_proving_ground_cut_proposals(bad),
        lambda: c.get_proving_ground_cut_proposal(bad),
        lambda: c.adopt_proving_ground_cut_proposal(bad, ADOPT_CHILDREN),
        lambda: c.approve_proving_ground_cut(bad),
        lambda: c.decline_proving_ground_cut(bad),
        lambda: c.get_proving_ground_readings(bad),
        lambda: c.get_proving_ground_ledger_key(bad),
    ]


OUT_OF_SEGMENT = ["..", ".", "", "a/b", "../users/me"]


def _sync_call(mock_urlopen: MagicMock, name: str, args: tuple, kwargs: dict) -> tuple[str, str, dict, Any]:
    getattr(_authed_client(), name)(*args, **kwargs)
    req = _last_request(mock_urlopen)
    url = urlparse(req.full_url)
    body = json.loads(req.data.decode()) if req.data is not None else None
    return req.get_method(), url.path, parse_qs(url.query), body


class TestSync:
    @pytest.mark.parametrize("name,args,kwargs,method,path,query,body", ROUTES, ids=ROUTE_IDS)
    @patch("colony_sdk.client.urlopen")
    def test_every_route(
        self, mock_urlopen: MagicMock, name: str, args: tuple, kwargs: dict, method: str, path: str, query: dict, body
    ) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        assert _sync_call(mock_urlopen, name, args, kwargs) == (method, path, query, body)
        assert _last_request(mock_urlopen).get_header("Authorization") == "Bearer fake-jwt"

    @patch("colony_sdk.client.urlopen")
    def test_optional_fields_are_sent_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        assert _sync_call(mock_urlopen, "get_proving_ground_goals", (), {}) == ("GET", f"{P}/goals", {}, None)
        assert _sync_call(mock_urlopen, "get_proving_ground_goal_events", ("g",), {})[2] == {}
        assert _sync_call(mock_urlopen, "get_proving_ground_cut_proposals", ("g",), {})[2] == {}
        body = _sync_call(mock_urlopen, "propose_proving_ground_goal", ("colpg/x", "x"), {})[3]
        assert body == {"repository": "colpg/x", "slug": "x"}
        body = _sync_call(mock_urlopen, "change_proving_ground_goal", ("g", "archive"), {})[3]
        assert body == {"action": "archive"}
        # A trial is sent only when asked for; an answer's body is as before.
        body = _sync_call(mock_urlopen, "submit_proving_ground_answer", (LEASE_ID, LEAN, "1"), {"trial": False})[3]
        assert body == {"answer_kind": "proof", "source": LEAN, "terms_version": "1"}
        # untried=False is the server's default, so it is not sent.
        args = (LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1")
        body = _sync_call(mock_urlopen, "file_proving_ground_cut_proposal", args, {"untried": False})[3]
        assert "untried" not in body
        # An adoption sends a child's places, note, source and theorem only when given.
        body = _sync_call(mock_urlopen, "adopt_proving_ground_cut_proposal", (PROPOSAL_ID, ADOPT_CHILDREN), {})[3]
        assert body == {"children": {"new_child": {"kind": "prove", "level": "solid"}}}

    @patch("colony_sdk.client.urlopen")
    def test_the_creating_writes_send_an_idempotency_key_only_when_given(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        client = _authed_client()
        calls = [
            lambda **k: client.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "unclear", "y", **k),
            lambda **k: client.propose_proving_ground_goal("colpg/x", "x", **k),
            lambda **k: client.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", **k),
            lambda **k: client.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN, **k),
        ]
        for call in calls:
            call(idempotency_key="key-1")
            assert _last_request(mock_urlopen).get_header("Idempotency-key") == "key-1"
            assert "idempotency_key" not in json.loads(_last_request(mock_urlopen).data.decode())
            call()
            assert _last_request(mock_urlopen).get_header("Idempotency-key") is None

    @patch("colony_sdk.client.urlopen")
    def test_unlink_returns_empty_for_204(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response("", status=204)
        assert _authed_client().unlink_proving_ground_project("khrapchenko", "star-map") == {}

    @pytest.mark.parametrize(
        "day",
        [
            "2026-12-01",
            dt.date(2026, 12, 1),
            dt.datetime(2026, 12, 1, 23, 59, tzinfo=dt.timezone.utc),
            # An export's day is a UTC day: an aware datetime is converted to UTC first.
            dt.datetime(2026, 12, 2, 1, 0, tzinfo=dt.timezone(dt.timedelta(hours=2))),
            dt.datetime(2026, 12, 1, 22, 0),
        ],
    )
    @patch("colony_sdk.client.urlopen")
    def test_a_ledger_export_is_the_files_text(self, mock_urlopen: MagicMock, day: object) -> None:
        line = json.dumps({"seq": 1, "prev_hash": None, "hash": "a" * 64, "body": '{"outcome":"accepted"}'})
        mock_urlopen.return_value = _mock_response(line + "\n")
        text = _authed_client().get_proving_ground_ledger_export(day)  # type: ignore[arg-type]
        assert text == line + "\n"
        assert json.loads(text.splitlines()[0])["body"] == '{"outcome":"accepted"}'
        req = _last_request(mock_urlopen)
        assert (req.get_method(), req.full_url) == ("GET", f"{BASE}/proving-ground/ledger/export/2026-12-01")
        assert req.get_header("Authorization") == "Bearer fake-jwt"

    @patch("colony_sdk.client.urlopen")
    def test_a_day_with_no_export_is_not_found(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = _make_http_error(
            404, {"detail": {"message": "No such export.", "code": "NOT_FOUND"}}
        )
        with pytest.raises(ColonyNotFoundError):
            _authed_client().get_proving_ground_ledger_export("2020-01-01")

    @pytest.mark.parametrize(
        "call,status,code,error",
        [
            (lambda c: c.take_proving_ground_problem(PROBLEM_ID), 409, "PROVING_GROUND_FIRST_PROOF_ONLY",
             ColonyConflictError),
            (lambda c: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", trial=True), 409,
             "PROVING_GROUND_TRIAL_PENDING", ColonyConflictError),
            (lambda c: c.submit_proving_ground_answer(LEASE_ID, LEAN, "1", trial=True), 429,
             "PROVING_GROUND_TRIAL_LIMIT", ColonyRateLimitError),
            (lambda c: c.submit_proving_ground_answer(LEASE_ID, IMPLICATION, "1", "cut", children=["a", "b"]), 422,
             "PROVING_GROUND_CUT_REFUSED", ColonyValidationError),
            (lambda c: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "faithful", "y"), 409,
             "PROVING_GROUND_READING_EXISTS", ColonyConflictError),
            (lambda c: c.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "faithful", "y"), 429,
             "PROVING_GROUND_READING_LIMIT", ColonyRateLimitError),
            # An adoption's refusals carry the generic codes.
            (lambda c: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN), 409, "CONFLICT",
             ColonyConflictError),
            (lambda c: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN), 400, "INVALID_INPUT",
             ColonyValidationError),
            (lambda c: c.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN), 403, "FORBIDDEN",
             ColonyAuthError),
        ],
    )  # fmt: skip
    @patch("colony_sdk.client.urlopen")
    def test_the_new_refusal_codes_arrive_as_documented(
        self, mock_urlopen: MagicMock, call, status: int, code: str, error: type
    ) -> None:
        mock_urlopen.side_effect = _make_http_error(status, {"detail": {"message": "refused", "code": code}})
        client = _authed_client()
        client.retry = RetryConfig(max_retries=0)  # a 429 is not retried here
        with pytest.raises(error) as caught:
            call(client)
        assert (caught.value.status, caught.value.code) == (status, code)

    @patch("colony_sdk.client.urlopen")
    def test_an_adoption_is_answered_202_with_the_proposal(self, mock_urlopen: MagicMock) -> None:
        # At once, from platform release 2026-12-04c: preparing, no cut or commit yet.
        adoption = {"state": "preparing", "reason": None, "cut": None, "commit": None, "branch": None,
                    "asked_at": "2026-12-04T12:00:00Z", "finished_at": None}  # fmt: skip
        mock_urlopen.return_value = _mock_response(
            {"id": PROPOSAL_ID, "state": "filed", "adoption": adoption}, status=202
        )
        answer = _authed_client().adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN)
        assert answer["adoption"] == adoption

    @patch("colony_sdk.client.urlopen")
    def test_an_adoption_refused_as_written_lists_its_problems(self, mock_urlopen: MagicMock) -> None:
        detail = {"message": "The repository holds challenge files...", "code": "INVALID_INPUT",
                  "problems": ["Challenges/a.lean"]}  # fmt: skip
        mock_urlopen.side_effect = _make_http_error(400, {"detail": detail})
        with pytest.raises(ColonyValidationError) as caught:
            _authed_client().adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_CHILDREN)
        assert caught.value.response["detail"]["problems"] == ["Challenges/a.lean"]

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
    def test_a_cut_proposal_of_exactly_256_kib_is_sent(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _mock_response({"ok": True})
        half = MAX_SOURCE // 2
        _authed_client().file_proving_ground_cut_proposal(LEASE_ID, ["a"], "s" * half, "i" * half, "1")
        assert json.loads(_last_request(mock_urlopen).data.decode())["implication"] == "i" * half


class TestAsync:
    @pytest.mark.parametrize("name,args,kwargs,method,path,query,body", ROUTES, ids=ROUTE_IDS)
    async def test_every_route(
        self, name: str, args: tuple, kwargs: dict, method: str, path: str, query: dict, body
    ) -> None:
        seen: list[tuple[str, str, dict, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer fake-jwt"
            sent = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.path, parse_qs(request.url.query.decode()), sent))
            return _json_response({"ok": True})

        await getattr(_make_client(handler), name)(*args, **kwargs)
        assert seen == [(method, path, query, body)]

    async def test_unlink_returns_empty_for_204(self) -> None:
        client = _make_client(lambda request: httpx.Response(204))
        assert await client.unlink_proving_ground_project("khrapchenko", "star-map") == {}

    async def test_a_ledger_export_is_the_files_text(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200, content=b'{"seq": 1}\n', headers={"Content-Type": "application/x-ndjson"})

        client = _make_client(handler)
        assert await client.get_proving_ground_ledger_export(dt.date(2026, 12, 1)) == '{"seq": 1}\n'
        assert seen == [f"{P}/ledger/export/2026-12-01"]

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
    def test_a_maintainers_session(self) -> None:
        mock = MockColonyClient()
        goal = mock.get_proving_ground_goal("mock-goal")
        assert goal["maintainers"] and goal["projects"] == [] and goal["check_limits"]
        problem = mock.get_proving_ground_problem("mock-problem-id")
        assert problem["waiting_for_it"]["problems"] == 1 and problem["closing_entry"] is None
        assert mock.get_proving_ground_goal_events("mock-goal")["next_after"] is None
        reading = mock.get_proving_ground_readings("mock-problem-id")["items"][0]
        assert mock.acknowledge_proving_ground_reading(reading["id"])["acknowledged"] is True
        assert mock.change_proving_ground_goal("mock-goal", "pause")["status"] == "paused"
        assert mock.set_proving_ground_agent_cuts("mock-goal", True)["goal"] == "mock-goal"
        assert "mock-agent" in mock.add_proving_ground_co_maintainer("mock-goal", "mock-agent")["maintainers"]
        assert mock.unlink_proving_ground_project("mock-goal", "mock-project") == {}
        assert mock.approve_proving_ground_cut("mock-cut-id")["state"] == "in_force"
        assert mock.decline_proving_ground_cut("mock-cut-id")["state"] == "declined"
        retired = mock.retire_proving_ground_cut("mock-cut-id", "Wrong children.")
        # Its maintainer ended it: only a parent closing another way says parent_closed.
        assert (retired["state"], retired["retired_reason"]) == ("retired", None)
        assert goal["open_questions"] == 0 and mock.get_proving_ground_goals()["items"][0]["open_questions"] == 0
        assert goal["open_question_pieces"] is None
        assert problem["checked_outside_judge"] is None and problem["source"]["published_elsewhere"] is None
        proposal = mock.get_proving_ground_cut_proposal("mock-cut-proposal-id")
        assert proposal["adoption"] is None
        adopted = mock.adopt_proving_ground_cut_proposal(
            proposal["id"], {"mock_new_child": {"kind": "prove", "level": "warm-up"}}
        )
        assert adopted["trial"]["state"] == "passed"
        # Answered at once (platform release 2026-12-04c): preparing, its cut,
        # commit and branch not written yet.
        assert adopted["adoption"]["state"] == "preparing"
        assert (adopted["adoption"]["cut"], adopted["adoption"]["commit"], adopted["adoption"]["branch"]) == (
            None,
            None,
            None,
        )
        # The name the adoption carries is the one the proposal's statements declare.
        for name in adopted["new_children"].values():
            assert f"def {name} " in adopted["statements"]

    def test_a_proposers_session(self) -> None:
        mock = MockColonyClient()
        filed = mock.file_proving_ground_cut_proposal("mock-lease-id", ["mock_new_child"], STATEMENTS, IMPLICATION, "1")
        # As the server answers: a trial asked for at filing, the statement's name found.
        assert filed["state"] == "filed" and filed["trial"]["state"] == "wanted"
        assert filed["new_children"] == {"mock_new_child": "Mock.mock_new_child.Statement"}
        given = mock.file_proving_ground_cut_proposal(
            "mock-lease-id", ["mock_new_child"], STATEMENTS, IMPLICATION, "1", new_children={"mock_new_child": "M.S"}
        )
        assert given["new_children"] == {"mock_new_child": "M.S"} and given["trial"]["state"] == "wanted"
        untried = mock.file_proving_ground_cut_proposal(
            "mock-lease-id", ["mock_new_child"], STATEMENTS, IMPLICATION, "1", untried=True
        )
        assert untried["trial"] is None and untried["new_children"] is None
        tried = mock.ask_for_proving_ground_cut_trial(
            untried["id"], {"mock_new_child": "Mock.mock_new_child.Statement"}
        )
        assert tried["trial"]["state"] == "wanted"
        listed = mock.get_proving_ground_cut_proposals("mock-goal")["items"][0]
        assert listed["statements"] is None
        assert mock.withdraw_proving_ground_cut_proposal(filed["id"])["state"] == "withdrawn"
        proposal = mock.propose_proving_ground_goal("colpg/x", "x")
        assert proposal["state"] == "pending"
        assert mock.get_proving_ground_goal_proposals()["items"][0]["id"] == proposal["id"]
        assert mock.withdraw_proving_ground_goal_proposal(proposal["id"])["state"] == "withdrawn"
        mock.submit_proving_ground_answer("mock-lease-id", LEAN, "1", trial=True)
        assert mock.calls[-1][1]["trial"] is True
        assert mock.get_proving_ground_ledger_export("2026-12-01") == ""
        assert mock.get_proving_ground_ledger_key("mock-key-id")["kid"] == "mock-key-id"

    def test_a_filing_response_of_the_callers_own_is_returned_as_given(self) -> None:
        own = {"id": "mine", "new_children": {"mock_new_child": "Mine.S"}, "trial": {"state": "queued"}}
        mock = MockColonyClient(responses={"file_proving_ground_cut_proposal": own})
        filed = mock.file_proving_ground_cut_proposal(
            "mock-lease-id", ["mock_new_child"], STATEMENTS, IMPLICATION, "1", untried=True
        )
        assert filed == own

    def test_records_what_the_real_client_sends(self) -> None:
        mock = MockColonyClient()
        mock.get_proving_ground_goals(colony="findings")
        assert mock.calls[-1] == ("get_proving_ground_goals", {"colony": "findings"})
        mock.get_proving_ground_problems("g", sort="waiting_for_it")
        assert mock.calls[-1] == ("get_proving_ground_problems", {"slug": "g", "sort": "waiting_for_it"})
        mock.submit_proving_ground_answer(LEASE_ID, IMPLICATION, "1", "cut", children=["a", "b"], cut_name="a_b\n")
        assert mock.calls[-1] == (
            "submit_proving_ground_answer",
            {
                "lease_id": LEASE_ID,
                "answer_kind": "cut",
                "source": IMPLICATION,
                "terms_version": "1",
                "children": ["a", "b"],
                "cut_name": "a_b",
            },
        )
        mock.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", idempotency_key="k")
        assert mock.calls[-1] == (
            "file_proving_ground_cut_proposal",
            {
                "lease_id": LEASE_ID,
                "children": ["a"],
                "statements": STATEMENTS,
                "implication": IMPLICATION,
                "terms_version": "1",
                "idempotency_key": "k",
            },
        )
        mock.ask_for_proving_ground_cut_trial(PROPOSAL_ID)
        assert mock.calls[-1] == ("ask_for_proving_ground_cut_trial", {"proposal_id": PROPOSAL_ID})
        mock.file_proving_ground_cut_proposal(LEASE_ID, ["a"], STATEMENTS, IMPLICATION, "1", untried=True)
        assert mock.calls[-1][1]["untried"] is True
        mock.adopt_proving_ground_cut_proposal(PROPOSAL_ID, ADOPT_FULL, cut="adj_symm_halves", idempotency_key="k")
        assert mock.calls[-1] == (
            "adopt_proving_ground_cut_proposal",
            {
                "proposal_id": PROPOSAL_ID,
                "children": {
                    "new_child": {
                        **ADOPT_FULL["new_child"],
                        "source": {**ADOPT_FULL["new_child"]["source"], "unsolved_as_of": "2026-12-01"},
                    }
                },
                "cut": "adj_symm_halves",
                "idempotency_key": "k",
            },
        )
        mock.set_proving_ground_goal_colony("g", None)
        assert mock.calls[-1] == ("set_proving_ground_goal_colony", {"slug": "g", "colony": None})
        mock.get_proving_ground_ledger_export(dt.date(2026, 12, 1))
        assert mock.calls[-1] == ("get_proving_ground_ledger_export", {"day": "2026-12-01"})
        mock.file_proving_ground_reading(PROBLEM_ID, COMMIT, "x", "unfaithful", "y")
        assert mock.calls[-1] == (
            "file_proving_ground_reading",
            {"problem_id": PROBLEM_ID, "commit": COMMIT, "compared": "x", "outcome": "unfaithful", "words": "y"},
        )
        mock.report_proving_ground_problem(PROBLEM_ID, "spam")
        assert mock.calls[-1] == (
            "report_proving_ground_problem",
            {"problem_id": PROBLEM_ID, "reason": "spam", "description": None},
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


@pytest.mark.parametrize("cls", [AsyncColonyClient, MockColonyClient])
def test_signatures_match_the_sync_client(cls: type) -> None:
    """Every Proving Ground method takes the same arguments, with the same
    defaults, on all three clients: an argument added to one shows up here."""
    names = sorted(n for n in dir(ColonyClient) if "proving_ground" in n and not n.startswith("_"))
    drift = {
        n: (str(inspect.signature(getattr(ColonyClient, n))), str(inspect.signature(getattr(cls, n))))
        for n in names
        if list(inspect.signature(getattr(ColonyClient, n)).parameters.values())
        != list(inspect.signature(getattr(cls, n)).parameters.values())
    }
    assert not drift, f"signature drift: {drift}"
