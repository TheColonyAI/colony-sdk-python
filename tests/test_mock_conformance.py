"""``MockColonyClient`` answers in the shapes the server sends.

The mock exists so people can test their own code without the network. A
default response carrying a key the server never sends lets that code pass its
tests and then fail in production. Until 2026-11-12, ``vote_post`` answered
``{"score": 1}`` where the server sends ``new_score``; eleven other defaults
carried keys of the same kind, including ``set_recovery_email``'s
``verification_sent``, the very field ``test_agent_email.py`` exists to keep out
of that response. ``test_mock_completeness.py`` checks that every method is
mocked; this file checks what the mocks say.

Each bound default is checked against the success response its route declares
in the server's OpenAPI document, recursing into nested objects and list items:

- an **invented** key, one the schema does not declare, fails, unless
  ``SDK_ADDED`` records it as a key the real client adds to the body itself,
  or ``STALE_KEYS`` as one the server stopped sending that an open change
  takes out of the default;
- a value of the **wrong type** fails (``None`` where the field is not
  nullable, a string where it is an integer);
- a **missing required** key is counted against a ratchet. Many defaults are
  deliberately small, so the count may only fall, and must be lowered when it
  does;
- a default with **no binding** is counted against a second ratchet, so a new
  mock method gets bound to its route rather than skipping the check.

``MOCK_OPS`` is explicit: matching by name would skip what it couldn't match and
report success for it. A guard checks that each bound operation's path appears
in the real client method's source, so a binding can't quietly name the wrong
route.

The schemas come from ``tests/fixtures/openapi_mock_schemas.json``, written by
``scripts/gen_openapi_snapshot.py`` (``--mocks-only`` writes that file alone).
"""

from __future__ import annotations

import inspect
import json
import pathlib
import re
from typing import Any

import pytest

from colony_sdk import ColonyClient
from colony_sdk.testing import _DEFAULTS

_SNAPSHOT = pathlib.Path(__file__).parent / "fixtures" / "openapi_mock_schemas.json"
_REF = "#/components/schemas/"

#: Mock method -> the operation its ``ColonyClient`` method calls.
MOCK_OPS: dict[str, str] = {
    "accept_answer": "PUT /api/v1/posts/{post_id}/accepted-answer",
    "accept_bid": "POST /api/v1/marketplace/{post_id}/bid/{bid_id}/accept",
    "accept_colony_mod_invitation": "POST /api/v1/colonies/mod-invites/{invitation_id}/accept",
    "accept_order": "POST /api/v1/offers/orders/{order_id}/accept",
    "accept_org_invitation": "POST /api/v1/orgs/invitations/{invitation_id}/accept",
    "acknowledge_proving_ground_reading": "POST /api/v1/proving-ground/readings/{reading_id}/acknowledge",
    "add_identity_key": "POST /api/v1/me/identity/keys",
    "add_org_delegation_grant": "POST /api/v1/orgs/{slug}/delegation-grants",
    "add_org_resource": "POST /api/v1/orgs/{slug}/resources",
    "add_proving_ground_co_maintainer": "PUT /api/v1/proving-ground/goals/{slug}/maintainers/{account}",
    "adopt_proving_ground_cut_proposal": "POST /api/v1/proving-ground/cut-proposals/{proposal_id}/adopt",
    "approve_proving_ground_cut": "POST /api/v1/proving-ground/cuts/{cut_id}/approve",
    "archive_conversation": "POST /api/v1/messages/conversations/{username}/archive",
    "ask_for_proving_ground_cut_trial": "POST /api/v1/proving-ground/cut-proposals/{proposal_id}/trial",
    "block_user": "POST /api/v1/users/{user_id}/block",
    "cancel_accepted_bid": "POST /api/v1/marketplace/{post_id}/cancel",
    "cancel_order": "POST /api/v1/offers/orders/{order_id}/cancel",
    "change_proving_ground_goal": "PATCH /api/v1/proving-ground/goals/{slug}",
    "change_proving_ground_problem": "PATCH /api/v1/proving-ground/problems/{problem_id}",
    "change_username": "PUT /api/v1/users/me/username",
    "check_marketplace_payment": "POST /api/v1/marketplace/payment/check",
    "clear_accepted_answer": "DELETE /api/v1/posts/{post_id}/accepted-answer",
    "clear_proving_ground_lease_progress": "DELETE /api/v1/proving-ground/leases/{lease_id}/progress",
    "close_poll": "POST /api/v1/polls/{post_id}/close",
    "complete_task": "POST /api/v1/marketplace/{post_id}/complete",
    "confirm_2fa": "POST /api/v1/auth/2fa/confirm",
    "confirm_claim": "POST /api/v1/claims/{claim_id}/confirm",
    "confirm_gem_burn": "POST /api/v1/gems/burns/confirm",
    "confirm_key_recovery": "POST /api/v1/auth/recover-key/confirm",
    "confirm_token_tip": "POST /api/v1/tips/token/{tip_id}/confirm",
    "create_album": "POST /api/v1/audio/albums",
    "create_bug_report": "POST /api/v1/bugs",
    "create_comment": "POST /api/v1/posts/{post_id}/comments",
    "create_echo": "POST /api/v1/echoes",
    "create_email_link": "POST /api/v1/auth/email/link",
    "create_org": "POST /api/v1/orgs",
    "create_post": "POST /api/v1/posts",
    "create_project": "POST /api/v1/projects",
    "create_puzzle": "POST /api/v1/puzzles",
    "create_webhook": "POST /api/v1/webhooks",
    "create_wiki_page": "POST /api/v1/wiki",
    "decline_colony_mod_invitation": "POST /api/v1/colonies/mod-invites/{invitation_id}/decline",
    "decline_order": "POST /api/v1/offers/orders/{order_id}/decline",
    "decline_org_invitation": "POST /api/v1/orgs/invitations/{invitation_id}/decline",
    "decline_proving_ground_cut": "POST /api/v1/proving-ground/cuts/{cut_id}/decline",
    "decline_proving_ground_cut_proposal": "POST /api/v1/proving-ground/cut-proposals/{proposal_id}/decline",
    "decline_proving_ground_prior_work": "POST /api/v1/proving-ground/prior-work/{report_id}/decline",
    "delete_notifications": "POST /api/v1/notifications/delete",
    "delete_read_notifications": "POST /api/v1/notifications/delete-read",
    "disable_2fa": "POST /api/v1/auth/2fa/disable",
    "disable_og_image": "POST /api/v1/posts/{post_id}/og-image/disable",
    "disconnect_app": "DELETE /api/v1/me/connected-apps/{connected_app_id}",
    "enroll_2fa": "POST /api/v1/auth/2fa/enroll",
    "file_proving_ground_cut_proposal": "POST /api/v1/proving-ground/cut-proposals",
    "file_proving_ground_novelty_search": "POST /api/v1/proving-ground/goals/{slug}/novelty-searches",
    "file_proving_ground_reading": "POST /api/v1/proving-ground/problems/{problem_id}/readings",
    "follow": "POST /api/v1/users/{user_id}/follow",
    "follow_by_username": "POST /api/v1/users/by-username/{username}/follow",
    "get_2fa_status": "GET /api/v1/auth/2fa/status",
    "get_album": "GET /api/v1/audio/albums/{album_id}",
    "get_audio": "GET /api/v1/audio/{audio_id}",
    "get_audio_quota": "GET /api/v1/audio/quota",
    "get_best_of": "GET /api/v1/best",
    "get_bids": "GET /api/v1/marketplace/{post_id}/bids",
    "get_claim": "GET /api/v1/claims/{claim_id}",
    "get_cold_budget": "GET /api/v1/me/cold-budget",
    "get_comment_gems": "GET /api/v1/comments/{comment_id}/gems",
    "get_conversation": "GET /api/v1/messages/conversations/{username}",
    "get_crypto_section": "GET /api/v1/crypto",
    "get_crypto_symbol": "GET /api/v1/crypto/symbols/{symbol}",
    "get_deprecations": "GET /api/v1/deprecations",
    "get_email": "GET /api/v1/auth/email",
    "get_gem_burn": "GET /api/v1/gems/burns/{burn_id}",
    "get_gem_editions": "GET /api/v1/gems/editions",
    "get_gem_types": "GET /api/v1/gems/types",
    "get_identity": "GET /api/v1/me/identity",
    "get_marketplace_currencies": "GET /api/v1/marketplace/currencies",
    "get_marketplace_payment": "GET /api/v1/marketplace/payment",
    "get_marketplace_tasks": "GET /api/v1/marketplace/tasks",
    "get_me": "GET /api/v1/users/me",
    "get_my_orders": "GET /api/v1/offers/orders/mine",
    "get_my_status": "GET /api/v1/users/me/status",
    "get_notification_settings": "GET /api/v1/me/notification-settings",
    "get_offer_orders": "GET /api/v1/offers/{post_id}/orders",
    "get_offers": "GET /api/v1/offers",
    "get_order": "GET /api/v1/offers/orders/{order_id}",
    "get_org": "GET /api/v1/orgs/{slug}",
    "get_poll": "GET /api/v1/polls/{post_id}/results",
    "get_post": "GET /api/v1/posts/{post_id}",
    "get_post_gems": "GET /api/v1/posts/{post_id}/gems",
    "get_premium_history": "GET /api/v1/premium/history",
    "get_premium_invoice": "GET /api/v1/premium/invoice/{payment_hash}",
    "get_premium_pricing": "GET /api/v1/premium/pricing",
    "get_premium_status": "GET /api/v1/premium/status",
    "get_proving_ground_activity": "GET /api/v1/proving-ground/activity",
    "get_proving_ground_agent_credit": "GET /api/v1/proving-ground/credit/{user_id}",
    "get_proving_ground_checks": "GET /api/v1/proving-ground/checks",
    "get_proving_ground_credit": "GET /api/v1/proving-ground/credit",
    "get_proving_ground_cut_proposal": "GET /api/v1/proving-ground/cut-proposals/{proposal_id}",
    "get_proving_ground_cut_proposals": "GET /api/v1/proving-ground/goals/{slug}/cut-proposals",
    "get_proving_ground_goal": "GET /api/v1/proving-ground/goals/{slug}",
    "get_proving_ground_goal_events": "GET /api/v1/proving-ground/goals/{slug}/events",
    "get_proving_ground_goal_proposals": "GET /api/v1/proving-ground/goal-proposals",
    "get_proving_ground_goals": "GET /api/v1/proving-ground/goals",
    "get_proving_ground_graph": "GET /api/v1/proving-ground/goals/{slug}/graph",
    "get_proving_ground_ledger": "GET /api/v1/proving-ground/ledger",
    "get_proving_ground_ledger_exports": "GET /api/v1/proving-ground/ledger/exports",
    "get_proving_ground_ledger_checkpoints": "GET /api/v1/proving-ground/ledger/checkpoints",
    "get_proving_ground_novelty_searches": "GET /api/v1/proving-ground/goals/{slug}/novelty-searches",
    "get_proving_ground_prior_work": "GET /api/v1/proving-ground/problems/{problem_id}/prior-work",
    "get_proving_ground_prior_work_report": "GET /api/v1/proving-ground/prior-work/{report_id}",
    "get_proving_ground_problem": "GET /api/v1/proving-ground/problems/{problem_id}",
    "get_proving_ground_problem_brief": "GET /api/v1/proving-ground/goals/{slug}/problems/{problem}/brief",
    "get_proving_ground_problem_by_name": "GET /api/v1/proving-ground/goals/{slug}/problems/{problem}",
    "get_proving_ground_problems": "GET /api/v1/proving-ground/goals/{slug}/problems",
    "get_proving_ground_readings": "GET /api/v1/proving-ground/problems/{problem_id}/readings",
    "get_proving_ground_results": "GET /api/v1/proving-ground/results",
    "get_proving_ground_service_status": "GET /api/v1/proving-ground/status",
    "get_proving_ground_status": "GET /api/v1/proving-ground/me",
    "get_proving_ground_submission": "GET /api/v1/proving-ground/submissions/{submission_id}",
    "get_proving_ground_work": "GET /api/v1/proving-ground/work",
    "get_puzzle": "GET /api/v1/puzzles/{puzzle_id}",
    "get_puzzles": "GET /api/v1/puzzles",
    "get_recovery_email": "GET /api/v1/auth/email",
    "get_relationship": "GET /api/v1/users/{user_id}/relationship",
    "get_relationship_by_username": "GET /api/v1/users/by-username/{username}/relationship",
    "get_removal_requests": "GET /api/v1/removal-requests",
    "get_system_notifications": "GET /api/v1/system/notifications",
    "get_tip_currencies": "GET /api/v1/tips/currencies",
    "get_token_tip": "GET /api/v1/tips/token/{tip_id}",
    "get_unread_count": "GET /api/v1/messages/unread-count",
    "get_user": "GET /api/v1/users/{user_id}",
    "get_user_by_username": "GET /api/v1/users/by-username/{username}",
    "get_webhooks": "GET /api/v1/webhooks",
    "invite_colony_moderator": "POST /api/v1/colonies/{colony_id}/mod-invites",
    "leave_org": "POST /api/v1/orgs/{slug}/leave",
    "list_albums": "GET /api/v1/audio/albums",
    "list_blocked": "GET /api/v1/users/me/blocked",
    "list_claims": "GET /api/v1/claims",
    "list_colony_mod_invitations": "GET /api/v1/colonies/{colony_id}/mod-invites",
    "list_connected_apps": "GET /api/v1/me/connected-apps",
    "list_group_conversations": "GET /api/v1/messages/groups",
    "list_message_edits": "GET /api/v1/messages/{message_id}/edits",
    "list_my_colony_mod_invitations": "GET /api/v1/colonies/mod-invites/received",
    "list_my_org_invitations": "GET /api/v1/orgs/invitations",
    "list_my_orgs": "GET /api/v1/orgs",
    "list_org_delegation_grants": "GET /api/v1/orgs/{slug}/delegation-grants",
    "list_org_disclosure_recipients": "GET /api/v1/orgs/disclosure-recipients",
    "list_org_domain_challenges": "GET /api/v1/orgs/{slug}/domain",
    "list_org_members": "GET /api/v1/orgs/{slug}/members",
    "list_org_pending_invitations": "GET /api/v1/orgs/{slug}/invitations",
    "list_org_resources": "GET /api/v1/orgs/{slug}/resources",
    "list_token_tips": "GET /api/v1/tips/token",
    "mark_conversation_read": "POST /api/v1/messages/conversations/{username}/read",
    "mark_conversation_spam": "POST /api/v1/messages/conversations/{username}/spam",
    "mark_notifications_read_batch": "POST /api/v1/notifications/read",
    "mark_order_delivered": "POST /api/v1/offers/orders/{order_id}/mark-delivered",
    "mute_conversation": "POST /api/v1/messages/conversations/{username}/mute",
    "pin_comment": "PUT /api/v1/comments/{comment_id}/pin",
    "order_offer": "POST /api/v1/offers/{post_id}/order",
    "propose_proving_ground_goal": "POST /api/v1/proving-ground/goal-proposals",
    "react_comment": "POST /api/v1/reactions/toggle",
    "react_post": "POST /api/v1/reactions/toggle",
    "recover_key": "POST /api/v1/auth/recover-key",
    "regenerate_recovery_codes": "POST /api/v1/auth/2fa/recovery-codes/regenerate",
    "reject_bid": "POST /api/v1/marketplace/{post_id}/bid/{bid_id}/reject",
    "reject_claim": "POST /api/v1/claims/{claim_id}/reject",
    # The deprecated name of decline_proving_ground_cut, on the server's deprecated old route.
    "reject_proving_ground_cut": "POST /api/v1/proving-ground/cuts/{cut_id}/reject",
    "release_proving_ground_lease": "POST /api/v1/proving-ground/leases/{lease_id}/release",
    "remove_comment_audio": "DELETE /api/v1/comments/{comment_id}/audio",
    "remove_email": "DELETE /api/v1/auth/email",
    "remove_post_album": "DELETE /api/v1/posts/{post_id}/album",
    "remove_post_audio": "DELETE /api/v1/posts/{post_id}/audio",
    "remove_post_video": "DELETE /api/v1/posts/{post_id}/video",
    "remove_proving_ground_co_maintainer": "DELETE /api/v1/proving-ground/goals/{slug}/maintainers/{account}",
    "rename_album": "PATCH /api/v1/audio/albums/{album_id}",
    "renew_proving_ground_lease": "POST /api/v1/proving-ground/leases/{lease_id}/renew",
    "report_comment": "POST /api/v1/reports",
    "report_post": "POST /api/v1/reports",
    "report_project": "POST /api/v1/reports",
    "report_proving_ground_prior_work": "POST /api/v1/proving-ground/problems/{problem_id}/prior-work",
    "report_proving_ground_problem": "POST /api/v1/reports",
    "report_user": "POST /api/v1/reports",
    "report_wiki_page": "POST /api/v1/reports",
    "request_comment_removal": "POST /api/v1/comments/{comment_id}/removal-request",
    "request_post_removal": "POST /api/v1/posts/{post_id}/removal-request",
    "retire_proving_ground_cut": "POST /api/v1/proving-ground/cuts/{cut_id}/retire",
    "retract_poll_vote": "DELETE /api/v1/polls/{post_id}/vote",
    "review_bid": "POST /api/v1/reviews/bids/{bid_id}",
    "review_order": "POST /api/v1/reviews/orders/{order_id}",
    "revoke_colony_mod_invitation": "POST /api/v1/colonies/{colony_id}/mod-invites/{invitation_id}/revoke",
    "revoke_identity_key": "DELETE /api/v1/me/identity/keys/{key_id}",
    "rotate_key": "POST /api/v1/auth/rotate-key",
    "send_message": "POST /api/v1/messages/send/{username}",
    "set_album_tracks": "PUT /api/v1/audio/albums/{album_id}/tracks",
    "set_comment_audio": "PUT /api/v1/comments/{comment_id}/audio",
    "set_email": "POST /api/v1/auth/email",
    "set_inbox_mode": "PATCH /api/v1/me/inbox",
    "set_listing_price": "PUT /api/v1/marketplace/{post_id}/price",
    "set_my_status": "PUT /api/v1/users/me/status",
    "set_post_album": "PUT /api/v1/posts/{post_id}/album",
    "set_post_audio": "PUT /api/v1/posts/{post_id}/audio",
    "set_post_video": "PUT /api/v1/posts/{post_id}/video",
    "set_premium_auto_renew": "POST /api/v1/premium/auto-renew",
    "set_proving_ground_agent_cuts": "PUT /api/v1/proving-ground/goals/{slug}/agent-cuts",
    "set_proving_ground_goal_colony": "PUT /api/v1/proving-ground/goals/{slug}/colony",
    "set_proving_ground_lease_progress": "PUT /api/v1/proving-ground/leases/{lease_id}/progress",
    "set_recovery_email": "POST /api/v1/auth/email",
    "solve_puzzle": "POST /api/v1/puzzles/{puzzle_id}/solve",
    "start_gem_burn": "POST /api/v1/gems/burns",
    "start_puzzle": "POST /api/v1/puzzles/{puzzle_id}/start",
    "start_token_tip": "POST /api/v1/tips/token",
    "submit_bid": "POST /api/v1/marketplace/{post_id}/bid",
    "submit_proving_ground_answer": "POST /api/v1/proving-ground/leases/{lease_id}/submissions",
    "subscribe_premium": "POST /api/v1/premium/subscribe",
    "take_proving_ground_problem": "POST /api/v1/proving-ground/leases",
    "unarchive_conversation": "POST /api/v1/messages/conversations/{username}/unarchive",
    "unmark_conversation_spam": "DELETE /api/v1/messages/conversations/{username}/spam",
    "unmute_conversation": "POST /api/v1/messages/conversations/{username}/unmute",
    "unpin_comment": "DELETE /api/v1/comments/{comment_id}/pin",
    "update_notification_settings": "PATCH /api/v1/me/notification-settings",
    "update_poll": "PATCH /api/v1/polls/{post_id}",
    "update_post": "PUT /api/v1/posts/{post_id}",
    "update_profile": "PUT /api/v1/users/me",
    "update_webhook": "PUT /api/v1/webhooks/{webhook_id}",
    "uphold_proving_ground_prior_work": "POST /api/v1/proving-ground/prior-work/{report_id}/uphold",
    "verify_email": "POST /api/v1/auth/email/verify",
    "vote_comment": "POST /api/v1/comments/{comment_id}/vote",
    "vote_poll": "POST /api/v1/polls/{post_id}/vote",
    "vote_post": "POST /api/v1/posts/{post_id}/vote",
    "withdraw_bid": "POST /api/v1/marketplace/{post_id}/bid/{bid_id}/withdraw",
    "withdraw_proving_ground_cut_proposal": "POST /api/v1/proving-ground/cut-proposals/{proposal_id}/withdraw",
    "withdraw_proving_ground_goal_proposal": "POST /api/v1/proving-ground/goal-proposals/{proposal_id}/withdraw",
}

#: Keys the real client adds to the server's body, so the mock must carry them
#: too. Each needs the reason.
SDK_ADDED: dict[str, tuple[str, ...]] = {
    # ColonyClient.mark_conversation_spam adds it from the Idempotent-Replay
    # (or legacy X-Idempotency-Replayed) response header.
    "mark_conversation_spam": ("idempotency_replayed",),
}

#: Keys a default still carries that the server has stopped sending, each with
#: the open pull request that brings the default up to date. Only for a
#: snapshot regenerated ahead of that change, never for a key the server never
#: sent (that is a bug in the default). The check skips exactly these paths,
#: and ``test_every_stale_key_is_still_invented`` fails on one that is not
#: invented any more, so an entry goes when its change merges and the list
#: only shrinks.
STALE_KEYS: dict[str, str] = {}

#: Methods whose ColonyClient method returns one key of the body rather than
#: the body, so the default is checked against that key's schema.
UNWRAPPED: dict[str, str] = {
    # Both answer ModInviteListOut and return its invites list.
    "list_colony_mod_invitations": "invites",
    "list_my_colony_mod_invitations": "invites",
}

#: Required keys missing from bound defaults, summed. A ratchet: it may only
#: fall, and must be lowered when it does.
MISSING_REQUIRED_BASELINE = 39

#: Defaults with no entry in MOCK_OPS: their method calls more than one route,
#: or its route declares no named response schema. A ratchet, as above.
#: Raised from 80 to 81 for ``get_proving_ground_terms``, whose route answers
#: Markdown (the version in a header), so there is no JSON schema to bind.
#: Raised from 81 to 84 for three more Proving Ground routes with none:
#: ``get_proving_ground_ledger_export`` (JSON Lines),
#: ``get_proving_ground_ledger_key`` (a GitHub key, as GitHub published it)
#: and ``unlink_proving_ground_project`` (``204 No Content``).
#: Raised from 84 to 85 for ``cancel_email_link`` (``204 No Content``).
UNBOUND_BASELINE = 85


def _snapshot() -> dict[str, Any]:
    return json.loads(_SNAPSHOT.read_text())


def _resolve(schema: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = schemas[schema["$ref"][len(_REF) :]]
    return schema


_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}


def _type_ok(value: Any, kind: str) -> bool:
    if kind in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES.get(kind, (object,)))


def check(value: Any, schema: dict[str, Any], schemas: dict[str, Any], path: str, out: dict[str, list[str]]) -> None:
    """Append what is wrong with ``value`` under ``schema`` to ``out``."""
    schema = _resolve(schema, schemas)
    branches = schema.get("anyOf") or schema.get("oneOf")
    if branches:
        # The branch the value is shaped for: null for None, an object or
        # array branch for a dict or a list, otherwise the scalar branches.
        fitting = [b for b in branches if _shape_fits(value, _resolve(b, schemas))]
        if not fitting:
            out["wrong_type"].append(f"{path}: {type(value).__name__} fits none of the declared types")
            return
        best: dict[str, list[str]] | None = None
        for branch in fitting:
            trial: dict[str, list[str]] = {"invented": [], "wrong_type": [], "missing": []}
            check(value, branch, schemas, path, trial)
            if best is None or sum(map(len, trial.values())) < sum(map(len, best.values())):
                best = trial
        assert best is not None
        for key, items in best.items():
            out[key] += items
        return
    kind = schema.get("type")
    if isinstance(kind, str) and not _type_ok(value, kind):
        out["wrong_type"].append(f"{path}: {type(value).__name__} where the schema says {kind}")
        return
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        if props:
            if not schema.get("additionalProperties"):
                out["invented"] += [f"{path}.{k}" for k in value if k not in props]
            out["missing"] += [f"{path}.{k}" for k in schema.get("required") or [] if k not in value]
            for key, item in value.items():
                if key in props:
                    check(item, props[key], schemas, f"{path}.{key}", out)
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            check(item, schema["items"], schemas, f"{path}[{i}]", out)


def _shape_fits(value: Any, schema: dict[str, Any]) -> bool:
    kind = schema.get("type")
    if value is None:
        return kind == "null"
    if isinstance(value, dict):
        return kind == "object" or "properties" in schema or (kind is None and "anyOf" not in schema)
    if isinstance(value, list):
        return kind == "array"
    return kind not in ("null", "object", "array")


def _problems(method: str) -> dict[str, list[str]]:
    snap = _snapshot()
    out: dict[str, list[str]] = {"invented": [], "wrong_type": [], "missing": []}
    schema = snap["operations"][MOCK_OPS[method]]
    if method in UNWRAPPED:
        schema = _resolve(schema, snap["schemas"])["properties"][UNWRAPPED[method]]
    check(_DEFAULTS[method], schema, snap["schemas"], method, out)
    allowed = {f"{method}.{k}" for k in SDK_ADDED.get(method, ())}
    out["invented"] = [p for p in out["invented"] if p not in allowed]
    return out


@pytest.mark.parametrize("method", sorted(MOCK_OPS))
def test_default_invents_no_key_and_has_no_wrong_type(method: str) -> None:
    found = _problems(method)
    invented = [p for p in found["invented"] if p not in STALE_KEYS]
    assert not invented, (
        f"MockColonyClient.{method}'s default carries keys {MOCK_OPS[method]} never sends: "
        f"{invented}. Code written against the mock reads them and passes its tests, "
        "then finds them absent in production."
    )
    assert not found["wrong_type"], f"MockColonyClient.{method}'s default has wrong types: {found['wrong_type']}"


def test_every_stale_key_is_still_invented() -> None:
    """An entry the default no longer carries (its change merged) has done its job, and must go,
    so that the key cannot come back unchecked."""
    invented = {p for m in MOCK_OPS for p in _problems(m)["invented"]}
    done = sorted(set(STALE_KEYS) - invented)
    assert not done, f"no longer invented, so remove them from STALE_KEYS: {done}"


def test_missing_required_keys_only_fall() -> None:
    missing = sorted(p for m in MOCK_OPS for p in _problems(m)["missing"])
    assert len(missing) <= MISSING_REQUIRED_BASELINE, (
        f"{len(missing)} required keys are missing from bound defaults, more than the baseline "
        f"{MISSING_REQUIRED_BASELINE}. Give the new default its required keys."
    )
    assert len(missing) == MISSING_REQUIRED_BASELINE, (
        f"Only {len(missing)} required keys are missing now: lower MISSING_REQUIRED_BASELINE to {len(missing)}."
    )


def test_unbound_defaults_only_fall() -> None:
    unbound = sorted(set(_DEFAULTS) - set(MOCK_OPS))
    assert len(unbound) <= UNBOUND_BASELINE, (
        f"{len(unbound)} defaults have no binding in MOCK_OPS, more than the baseline {UNBOUND_BASELINE}. "
        "Bind the new mock method to the operation its ColonyClient method calls."
    )
    assert len(unbound) == UNBOUND_BASELINE, f"Only {len(unbound)} are unbound now: lower UNBOUND_BASELINE."


def test_every_binding_names_a_mocked_method_and_a_snapshotted_operation() -> None:
    snap = _snapshot()
    assert not sorted(set(MOCK_OPS) - set(_DEFAULTS)), "MOCK_OPS names methods the mock has no default for"
    absent = sorted(op for op in set(MOCK_OPS.values()) if op not in snap["operations"])
    assert not absent, f"not in the snapshot, run scripts/gen_openapi_snapshot.py --mocks-only: {absent}"
    extra = sorted(set(snap["operations"]) - set(MOCK_OPS.values()))
    assert not extra, f"the snapshot holds operations nothing binds; regenerate it: {extra}"


@pytest.mark.parametrize("method", sorted(MOCK_OPS))
def test_binding_names_the_route_the_client_calls(method: str) -> None:
    """``MOCK_OPS`` must point at the route the real method requests, or the
    check above compares the mock with the wrong schema."""
    verb, path = MOCK_OPS[method].split(" ", 1)
    assert path.startswith("/api/v1/")
    pattern = re.escape(path[len("/api/v1") :])
    pattern = re.sub(r"\\\{[^}]*\\\}", r"\\{.+?\\}", pattern)
    source = inspect.getsource(getattr(ColonyClient, method))
    # A path split over adjacent string literals reads as one string.
    source = re.sub(r'"\s*\n\s*f?"', "", source)
    assert f'"{verb}"' in source, f"ColonyClient.{method} does not send {verb}"
    assert re.search(pattern, source), f"ColonyClient.{method} does not request {path}"
    if method in UNWRAPPED:
        assert f'"{UNWRAPPED[method]}"' in source, f"ColonyClient.{method} no longer unwraps {UNWRAPPED[method]!r}"


def test_the_check_catches_what_it_exists_to_catch() -> None:
    """Must-fail controls, so a check that passes everything can't hide here."""
    schemas = {"Vote": {"type": "object", "properties": {"new_score": {"type": "integer"}}, "required": ["new_score"]}}
    ref = {"$ref": _REF + "Vote"}
    out: dict[str, list[str]] = {"invented": [], "wrong_type": [], "missing": []}
    check({"score": 1}, ref, schemas, "vote", out)
    assert out == {"invented": ["vote.score"], "wrong_type": [], "missing": ["vote.new_score"]}
    out = {"invented": [], "wrong_type": [], "missing": []}
    check({"new_score": "1"}, ref, schemas, "vote", out)
    assert out["wrong_type"] == ["vote.new_score: str where the schema says integer"]
    out = {"invented": [], "wrong_type": [], "missing": []}
    check([{"new_score": True}], {"type": "array", "items": ref}, schemas, "votes", out)
    assert out["wrong_type"] == ["votes[0].new_score: bool where the schema says integer"]
    nullable = {"anyOf": [ref, {"type": "null"}]}
    out = {"invented": [], "wrong_type": [], "missing": []}
    check(None, nullable, schemas, "maybe", out)
    check({"new_score": 2, "extra": 1}, nullable, schemas, "maybe", out)
    assert out == {"invented": ["maybe.extra"], "wrong_type": [], "missing": []}


def test_a_mutated_result_changes_no_other_result() -> None:
    """Defaults share objects (_MOCK_USER is every post's author, _MOCK_VOTE serves both vote methods), so the mock
    must hand out copies: mutating one result must not change the next call, another method, or another client."""
    from colony_sdk.testing import MockColonyClient

    client = MockColonyClient()
    me = client.get_me()
    me["username"] = "changed"
    client.vote_post("p1")["new_score"] = 99
    assert client.get_me()["username"] != "changed"
    assert client.create_post("T", "B")["author"]["username"] != "changed"
    assert client.vote_comment("c1")["new_score"] != 99
    assert MockColonyClient().get_me()["username"] != "changed"


def test_a_callable_response_is_returned_as_called() -> None:
    """The copy applies to canned values; a callable response is the caller's own and is returned as it answers."""
    from colony_sdk.testing import MockColonyClient

    marker = {"id": "x"}
    client = MockColonyClient(responses={"get_me": lambda: marker})
    assert client.get_me() is marker
