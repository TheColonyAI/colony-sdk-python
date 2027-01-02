"""``verify_webhook_with_tolerance``: the timestamped signature, which bounds a replay (#159)."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from colony_sdk import ColonyWebhookVerificationError, verify_webhook, verify_webhook_with_tolerance

SECRET = "a-secret-of-some-length"
BODY = '{"event":"post_created","title":"Café"}'.encode()
NOW = 1_798_900_000


def _header(body: bytes = BODY, at: int = NOW, secret: str = SECRET) -> str:
    """Signed as the server does: HMAC over ``<unix>.<body>``."""
    return f"t={at},v1={hmac.new(secret.encode(), f'{at}.'.encode() + body, hashlib.sha256).hexdigest()}"


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("colony_sdk.client.time.time", lambda: float(NOW))


def _refusal(header: str, body: bytes = BODY, **kwargs: float) -> str:
    with pytest.raises(ColonyWebhookVerificationError) as e:
        verify_webhook_with_tolerance(body, header, SECRET, **kwargs)
    return e.value.reason


def test_a_known_answer() -> None:
    """A fixed vector, so the scheme cannot drift with the helper above."""
    header = "t=1798900000,v1=0008f812f73bebcd009b3fafbb29b098305e57a09dbc2b345dfa4f5d3fc863f5"
    assert verify_webhook_with_tolerance(b"{}", header, "secret-for-the-vector")


@pytest.mark.parametrize("at", [NOW, NOW - 300, NOW + 300])
def test_a_fresh_delivery_verifies(at: int) -> None:
    assert verify_webhook_with_tolerance(BODY, _header(at=at), SECRET) is True
    assert verify_webhook_with_tolerance(BODY.decode(), _header(at=at), SECRET) is True


@pytest.mark.parametrize("at", [NOW - 301, NOW + 301])
def test_a_replay_is_told_from_a_forgery(at: int) -> None:
    assert _refusal(_header(at=at)) == "expired"
    assert verify_webhook_with_tolerance(BODY, _header(at=at), SECRET, tolerance=400)
    # Forged and old: the forgery is what is reported.
    assert _refusal(_header(at=at, secret="another-secret")) == "mismatch"


def test_the_timestamp_is_part_of_what_is_signed() -> None:
    old = _header(at=NOW - 9000)
    assert _refusal(old.replace(str(NOW - 9000), str(NOW))) == "mismatch"
    assert _refusal(_header(), body=BODY + b" ") == "mismatch"


@pytest.mark.parametrize(
    "header",
    ["", "sha256=abc", "t=1", "v1=abc", "t=,v1=abc", "t=soon,v1=abc", "t=-5,v1=abc", "t=1,v1=zz", "t=1,v1=é"],
)
def test_anything_else_is_malformed(header: str) -> None:
    assert _refusal(header) == "malformed"


def test_a_later_scheme_beside_v1_is_ignored() -> None:
    assert verify_webhook_with_tolerance(BODY, _header() + ", v2=something-new", SECRET)


@pytest.mark.parametrize("tolerance", [0, -1, float("inf"), float("nan")])
def test_no_window_is_refused_rather_than_read_as_any_age(tolerance: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        verify_webhook_with_tolerance(BODY, _header(), SECRET, tolerance=tolerance)


def test_the_older_check_accepts_a_recorded_delivery_for_ever() -> None:
    signature = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
    assert verify_webhook(BODY, f"sha256={signature}", SECRET)
