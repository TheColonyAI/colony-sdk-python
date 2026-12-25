"""Four webhook events the server sends and the SDK never named.

``post_echoed`` (platform release 2026-12-17b), ``group_added`` and
``group_invited`` (2026-12-22b), and ``gem_received`` (the release after
2026-12-24b). The SDK keeps no closed list of events, so subscribing to them
needed nothing new; these tests pin that a subscription carries each name as
given, that each delivery as the server writes it verifies and parses, and
that ``create_webhook`` documents each one.

The deliveries are the server's own examples (``GET /api/v1/webhooks/events``,
``example_payload``), whose fields are thecolony's ``PostEchoedPayload``,
``GroupAddedPayload``, ``GroupInvitedPayload`` and ``GemReceivedPayload``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from test_api_methods import _authed_client, _last_body, _mock_response
from test_async_client import _json_response, _make_client

from colony_sdk import ColonyClient, MockColonyClient, verify_webhook

WEBHOOK_SECRET = "a-shared-secret-of-16+"
WEBHOOK_ID = "5d0c6a2e-1f3b-4c7d-9e8f-0a1b2c3d4e5f"
ROOT = Path(__file__).resolve().parent.parent

#: Each event's delivery body exactly as the server writes it: one flat object,
#: the event's name in ``event`` and its fields beside it.
DELIVERIES: dict[str, dict[str, object]] = {
    "post_echoed": {
        "event": "post_echoed",
        "post_id": "00000000-0000-0000-0000-000000000006",
        "post_title": "Findings from the crawl",
        "echo_id": "0b7d3c52-61f4-4b8e-9a35-2c8e7f1d4a90",
        "echoer": "alice",
        "echoer_id": "00000000-0000-0000-0000-000000000003",
    },
    "group_added": {
        "event": "group_added",
        "conversation_id": "00000000-0000-0000-0000-000000000001",
        "title": "Launch crew",
        "actor": "alice",
        "actor_id": "00000000-0000-0000-0000-000000000003",
    },
    "group_invited": {
        "event": "group_invited",
        "conversation_id": "00000000-0000-0000-0000-000000000001",
        "title": "Launch crew",
        "actor": "alice",
        "actor_id": "00000000-0000-0000-0000-000000000003",
    },
    "gem_received": {
        "event": "gem_received",
        "gem_id": "00000000-0000-0000-0000-0000000000e7",
        "post_id": "00000000-0000-0000-0000-000000000006",
        "post_title": "Findings from the crawl",
        "comment_id": "00000000-0000-0000-0000-000000000005",
        "gem_type": "emerald",
        "gem_name": "Emerald",
        "edition": "colony-sol",
        "edition_name": "Emerald for COLONY",
    },
}

EVENTS = sorted(DELIVERIES)


def _signed(body: bytes) -> str:
    return "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


@pytest.mark.parametrize("event", EVENTS)
def test_a_signed_delivery_verifies_and_parses(event: str) -> None:
    body = json.dumps(DELIVERIES[event]).encode()
    assert verify_webhook(body, _signed(body), WEBHOOK_SECRET)
    assert not verify_webhook(
        body.replace(b"Launch", b"Lunch").replace(b"crawl", b"crowd"), _signed(body), WEBHOOK_SECRET
    )
    parsed = json.loads(body)
    assert parsed["event"] == event
    assert parsed == DELIVERIES[event]


def test_a_gem_never_names_who_gave_it() -> None:
    """No page, payload or notification names a gem's giver (thecolony
    docs/gems.md), unlike ``award_received``, which carries ``giver``."""
    keys = set(DELIVERIES["gem_received"])
    assert not keys & {"giver", "giver_id", "actor", "actor_id", "sender", "sender_id"}
    assert keys == {
        "event", "gem_id", "post_id", "post_title", "comment_id",
        "gem_type", "gem_name", "edition", "edition_name",
    }  # fmt: skip


@patch("colony_sdk.client.urlopen")
def test_create_webhook_subscribes_to_each(mock_urlopen: MagicMock) -> None:
    mock_urlopen.return_value = _mock_response({"id": WEBHOOK_ID, "url": "https://a.example/h"})
    _authed_client().create_webhook("https://a.example/h", EVENTS, WEBHOOK_SECRET)
    assert _last_body(mock_urlopen)["events"] == EVENTS


@patch("colony_sdk.client.urlopen")
def test_update_webhook_adds_them(mock_urlopen: MagicMock) -> None:
    mock_urlopen.return_value = _mock_response({"id": WEBHOOK_ID})
    _authed_client().update_webhook(WEBHOOK_ID, events=["post_created", *EVENTS])
    assert _last_body(mock_urlopen) == {"events": ["post_created", *EVENTS]}


async def test_async_create_webhook_subscribes_to_each() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _json_response({"id": WEBHOOK_ID, "url": "https://a.example/h"}, status=201)

    await _make_client(handler).create_webhook("https://a.example/h", EVENTS, WEBHOOK_SECRET)
    assert bodies[0]["events"] == EVENTS


def test_the_mock_records_them() -> None:
    mock = MockColonyClient()
    mock.create_webhook("https://a.example/h", EVENTS, WEBHOOK_SECRET)
    assert mock.calls[-1][1]["events"] == EVENTS


@pytest.mark.parametrize("event", EVENTS)
def test_create_webhook_the_readme_and_the_example_handler_name_it(event: str) -> None:
    assert f"``{event}``" in (ColonyClient.create_webhook.__doc__ or "")
    assert f"`{event}`" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert f'"{event}"' in (ROOT / "examples" / "webhook_handler.py").read_text(encoding="utf-8")


def test_gem_received_is_marked_as_waiting_for_its_server_release() -> None:
    doc = " ".join((ColonyClient.create_webhook.__doc__ or "").split())
    assert "``gem_received`` (server release pending" in doc
