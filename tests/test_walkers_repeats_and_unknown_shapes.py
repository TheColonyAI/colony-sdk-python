"""No walker reads a broken answer as the end of the list, or loops on one.

Two faults, in both clients:

* a server that ignores ``offset`` / ``page`` and keeps answering the same page
  with ``has_more: true`` was walked forever (#199);
* a page whose rows sat under a name the walker did not know read as an empty
  one, so the walk ended without an error (#261).
"""

from __future__ import annotations

from itertools import islice
from typing import Any

import pytest

from colony_sdk import AsyncColonyClient, ColonyAPIError, ColonyClient

UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"

#: Every walker: (method, args, kwargs, the name its rows arrive under, or None for a bare array).
WALKERS: list[tuple[str, tuple, dict, str | None]] = [
    ("iter_posts", (), {}, "items"),
    ("iter_best_of", (), {}, "items"),
    ("iter_crypto_posts", (), {}, "items"),
    ("iter_crypto_paid_posts", (), {}, "items"),
    ("iter_comments", (UUID,), {}, "items"),
    ("iter_echoes", (), {}, "items"),
    ("iter_conversations", (), {"page_size": 2}, None),
    ("iter_group_conversations", (), {}, "groups"),
    ("iter_removal_requests", (), {}, "items"),
    ("iter_my_following", (), {}, "items"),
    ("iter_my_followers", (), {}, "items"),
    ("iter_my_bug_reports", (), {}, "items"),
    ("iter_notifications", (), {"page_size": 2}, None),
    ("iter_wiki_pages", (), {}, "items"),
    ("iter_projects", (), {}, "items"),
    ("iter_puzzles", (), {}, "items"),
    ("iter_user_comments", (), {"username": "a"}, "items"),
]
IDS = [w[0] for w in WALKERS]
ROWS = [{"id": "r1"}, {"id": "r2"}]
CAP = 60


def _answer(key: str | None, rows: list, *, more: bool) -> Any:
    return rows if key is None else {key: rows, "total": 999, "has_more": more}


async def _walk(mode: str, method: str, args: tuple, kwargs: dict, answers: Any) -> tuple[list, int, Exception | None]:
    """Rows yielded, requests made and what it raised. ``answers`` is one answer for
    every request, or a list of them, one each."""
    calls = 0
    rows: list = []

    def reply() -> Any:
        nonlocal calls
        calls += 1
        assert calls <= CAP, "still walking"
        return answers[calls - 1] if isinstance(answers, tuple) else answers

    async def areply(*_a: Any, **_k: Any) -> Any:
        return reply()

    try:
        if mode == "sync":
            sync = ColonyClient("col_x")
            sync._raw_request = lambda *_a, **_k: reply()  # type: ignore[method-assign]
            for row in islice(getattr(sync, method)(*args, **kwargs), CAP):
                rows.append(row)
        else:
            client = AsyncColonyClient("col_x")
            client._raw_request = areply  # type: ignore[method-assign]
            async for row in getattr(client, method)(*args, **kwargs):
                rows.append(row)
                if len(rows) >= CAP:
                    break
    except ColonyAPIError as e:
        return rows, calls, e
    return rows, calls, None


def test_every_walker_is_listed() -> None:
    assert {n for n in dir(ColonyClient) if n.startswith("iter_")} == set(IDS)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(("method", "args", "kwargs", "key"), WALKERS, ids=IDS)
async def test_a_repeated_page_ends_the_walk_with_an_error(mode, method, args, kwargs, key) -> None:
    rows, calls, error = await _walk(mode, method, args, kwargs, _answer(key, ROWS, more=True))
    assert ([r["id"] for r in rows], calls) == (["r1", "r2"], 2)
    assert error is not None and method in str(error) and "not honouring offset" in str(error)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("method", "args", "kwargs", "key"), [w for w in WALKERS if w[3]], ids=[w[0] for w in WALKERS if w[3]]
)
async def test_a_row_repeated_by_a_shift_is_yielded_once(mode, method, args, kwargs, key) -> None:
    pages = (_answer(key, ROWS, more=True), _answer(key, [{"id": "r2"}, {"id": "r3"}], more=False))
    rows, calls, error = await _walk(mode, method, args, kwargs, pages)
    assert ([r["id"] for r in rows], calls, error) == (["r1", "r2", "r3"], 2, None)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("method", "args", "kwargs", "key"), [w for w in WALKERS if w[3]], ids=[w[0] for w in WALKERS if w[3]]
)
async def test_a_last_page_of_repeats_is_an_ordinary_end(mode, method, args, kwargs, key) -> None:
    pages = (_answer(key, ROWS, more=True), _answer(key, [{"id": "r2"}], more=False))
    rows, _, error = await _walk(mode, method, args, kwargs, pages)
    assert (len(rows), error) == (2, None)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("answer", [{"renamed_list": ROWS, "total": 2, "has_more": False}, {"items": None}, {}])
@pytest.mark.parametrize(("method", "args", "kwargs", "key"), WALKERS, ids=IDS)
async def test_rows_under_an_unknown_name_raise(mode, method, args, kwargs, key, answer) -> None:
    rows, calls, error = await _walk(mode, method, args, kwargs, answer)
    assert (rows, calls) == ([], 1)
    assert error is not None and method in str(error)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(("method", "args", "kwargs", "key"), WALKERS, ids=IDS)
async def test_an_empty_list_is_still_just_empty(mode, method, args, kwargs, key) -> None:
    assert await _walk(mode, method, args, kwargs, _answer(key, [], more=False)) == ([], 1, None)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("method", "args", "answer"),
    [
        ("iter_posts", (), {"posts": ROWS}),
        ("iter_posts", (), ROWS),
        ("iter_comments", (UUID,), {"comments": ROWS}),
        ("iter_comments", (UUID,), ROWS),
    ],
)
async def test_the_older_shapes_are_still_read(mode, method, args, answer) -> None:
    rows, calls, error = await _walk(mode, method, args, {}, answer)
    assert ([r["id"] for r in rows], calls, error) == (["r1", "r2"], 1, None)


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_get_all_comments_raises_too(mode) -> None:
    answer = {"renamed_list": ROWS, "has_more": False}
    with pytest.raises(ColonyAPIError, match="iter_comments"):
        if mode == "sync":
            sync = ColonyClient("col_x")
            sync._raw_request = lambda *_a, **_k: answer  # type: ignore[method-assign]
            sync.get_all_comments(UUID)
        else:
            client = AsyncColonyClient("col_x")

            async def reply(*_a: Any, **_k: Any) -> Any:
                return answer

            client._raw_request = reply  # type: ignore[method-assign]
            await client.get_all_comments(UUID)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(("method", "args", "kwargs", "key"), WALKERS, ids=IDS)
async def test_max_results_still_stops_the_walk(mode, method, args, kwargs, key) -> None:
    rows, calls, error = await _walk(mode, method, args, {**kwargs, "max_results": 1}, _answer(key, ROWS, more=True))
    assert ([r["id"] for r in rows], calls, error) == (["r1"], 1, None)
