"""The code-check lock after ten wrong codes (D102, Slice 58).

Ten wrong codes for one phone within an hour refuse every check for that phone
for thirty minutes, and the answer is the same one a wrong code gets.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import OtpChallenge, PhoneVerifyLock
from apps.accounts.otp import (
    REASON_LOCKED,
    REASON_OK,
    REASON_WRONG_CODE,
    _code_hmac,
    verify_code,
)
from apps.accounts.verify_lock import (
    LOCK_DURATION,
    MAX_WRONG_CODES,
    is_locked,
    lock_after_wrong_code,
    wrong_code_count,
)
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
OTHER_PHONE = "+919876543211"
RIGHT_CODE = "123456"


@pytest.fixture(autouse=True)
def _settings_row():
    reset_settings()
    yield
    clear_settings()


def _challenge(
    phone: str = PHONE,
    *,
    attempts: int = 0,
    code: str = RIGHT_CODE,
    hours_ago: float = 0.25,
    purpose: str = OtpChallenge.Purpose.LOGIN,
) -> OtpChallenge:
    """One challenge row with a known code and a chosen number of wrong tries."""
    now = timezone.now()
    return OtpChallenge.objects.create(
        phone=phone,
        purpose=purpose,
        code_hmac=_code_hmac(phone, purpose, code),
        created_at=now - timedelta(hours=hours_ago),
        # Still valid for checking, whatever its age: only the wrong-code
        # count cares how long ago the challenge was made.
        expires_at=now + timedelta(minutes=5),
        attempts=attempts,
    )


def _wrong_try(phone: str = PHONE):
    """One fresh challenge and one wrong code against it."""
    _challenge(phone)
    return verify_code(phone, "000000")


def test_nine_wrong_codes_do_not_lock_the_phone() -> None:
    for _index in range(9):
        assert _wrong_try().reason == REASON_WRONG_CODE

    assert is_locked(PHONE) is False
    assert PhoneVerifyLock.objects.filter(phone=PHONE).exists() is False


def test_the_tenth_wrong_code_locks_the_phone() -> None:
    for _index in range(MAX_WRONG_CODES):
        _wrong_try()

    assert is_locked(PHONE) is True
    assert PhoneVerifyLock.objects.filter(phone=PHONE).exists()


def test_a_correct_code_is_refused_while_locked() -> None:
    for _index in range(MAX_WRONG_CODES):
        _wrong_try()
    _challenge()

    result = verify_code(PHONE, RIGHT_CODE)

    assert result.ok is False
    assert result.reason == REASON_LOCKED


def test_a_locked_phone_shows_the_same_answer_as_a_wrong_code() -> None:
    wrong = _wrong_try()
    for _index in range(MAX_WRONG_CODES):
        _wrong_try()

    locked = verify_code(PHONE, "000000")

    assert wrong.ok is False
    assert locked.ok is False
    # A view prints one sentence for both; only the reason says which it was.
    assert locked.reason == REASON_LOCKED


def test_another_phone_is_not_locked() -> None:
    for _index in range(MAX_WRONG_CODES):
        _wrong_try(PHONE)

    assert is_locked(OTHER_PHONE) is False
    assert _wrong_try(OTHER_PHONE).reason == REASON_WRONG_CODE


def test_wrong_codes_across_two_challenges_add_up() -> None:
    _challenge(attempts=5)
    _challenge(attempts=4)
    _challenge()

    # One more wrong code makes ten across the three challenges.
    result = verify_code(PHONE, "000000")

    assert result.reason == REASON_WRONG_CODE
    assert is_locked(PHONE) is True


def test_wrong_codes_older_than_an_hour_do_not_count() -> None:
    _challenge(attempts=9, hours_ago=2)

    assert wrong_code_count(PHONE) == 0
    assert _wrong_try().reason == REASON_WRONG_CODE
    assert is_locked(PHONE) is False


def test_the_lock_expires_after_thirty_minutes() -> None:
    PhoneVerifyLock.objects.create(
        phone=PHONE,
        locked_until=timezone.now() - timedelta(minutes=1),
    )

    assert is_locked(PHONE) is False
    assert _wrong_try().reason == REASON_WRONG_CODE


def test_a_correct_code_works_once_the_lock_has_expired() -> None:
    PhoneVerifyLock.objects.create(
        phone=PHONE,
        locked_until=timezone.now() - timedelta(minutes=1),
    )
    _challenge()

    result = verify_code(PHONE, RIGHT_CODE)

    assert result.ok is True
    assert result.reason == REASON_OK


def test_the_code_key_is_not_the_session_signing_key(settings) -> None:
    # The digest of the same three values keyed with SECRET_KEY itself would be
    # a different string, which proves the codes use a derived key (D102).
    message = f"{PHONE}:{OtpChallenge.Purpose.LOGIN}:{RIGHT_CODE}".encode()
    plain = hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()

    assert _code_hmac(PHONE, OtpChallenge.Purpose.LOGIN, RIGHT_CODE) != plain


def test_a_lock_that_ran_out_locks_again_for_thirty_minutes() -> None:
    PhoneVerifyLock.objects.create(
        phone=PHONE,
        locked_until=timezone.now() - timedelta(minutes=1),
    )
    _challenge(attempts=MAX_WRONG_CODES)

    assert lock_after_wrong_code(PHONE) is True

    row = PhoneVerifyLock.objects.get(phone=PHONE)
    # The second lock is a fresh thirty minutes, not the rest of the first one.
    assert row.locked_until - timezone.now() <= timedelta(minutes=30)
    assert row.locked_until - timezone.now() > timedelta(minutes=29)


def test_the_lock_lasts_thirty_minutes() -> None:
    for _index in range(MAX_WRONG_CODES):
        _wrong_try()

    row = PhoneVerifyLock.objects.get(phone=PHONE)

    assert row.locked_until - timezone.now() > timedelta(minutes=29)
    assert LOCK_DURATION.total_seconds() == 30 * 60
    assert MAX_WRONG_CODES == 10


def test_a_lock_is_written_in_a_security_line(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")

    for _index in range(MAX_WRONG_CODES):
        _wrong_try()

    assert "event=verify_locked" in caplog.text
    assert "count=10" in caplog.text
    assert PHONE not in caplog.text


def test_one_lock_row_per_phone() -> None:
    for _index in range(MAX_WRONG_CODES + 2):
        _wrong_try()

    assert PhoneVerifyLock.objects.filter(phone=PHONE).count() == 1


def test_a_locked_phone_cannot_ask_for_a_code_and_check_it() -> None:
    for _index in range(MAX_WRONG_CODES):
        _wrong_try()
    # A fresh challenge with the right code, made directly, is still refused.
    _challenge(code="654321")

    assert verify_code(PHONE, "654321").reason == REASON_LOCKED
