"""A short notice after every account change (D102, Slice 58).

The verified email is told; the old address too when the email changed; and
only with no verified address is one SMS sent, at most three a day. The text
names what changed and the shop's phone number, never a link and never a code.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.account_notices import (
    EVENT_DORMANT_SIGN_IN,
    EVENT_EMAIL_CHANGED,
    EVENT_PASSWORD_CHANGED,
    EVENT_PASSWORD_RESET,
    EVENT_SIGNED_OUT_EVERYWHERE,
    SMS_NOTICES_PER_PHONE_PER_DAY,
    notice_body,
    notify_account_change,
)
from apps.accounts.models import OtpChallenge, User
from apps.accounts.otp import request_code
from apps.accounts.password_reset import confirm_password_reset
from apps.notifications.delivery import mask_recipient
from apps.notifications.models import NotificationLog
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings, set_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
EMAIL = "asha@example.com"
NEW_EMAIL = "asha.new@example.com"
PASSWORD = "kabuli-chana-42"
SHOP_PHONE = "0731 2345678"


@pytest.fixture(autouse=True)
def _environment(settings):
    reset_settings()
    set_settings(phone=SHOP_PHONE)
    cache.clear()
    RecordingSmsBackend.messages.clear()
    settings.SMS_BACKEND = "apps.notifications.tests.recording.RecordingSmsBackend"
    yield
    RecordingSmsBackend.messages.clear()
    cache.clear()
    clear_settings()


def _customer(*, verified_email: bool = True, email: str | None = EMAIL) -> User:
    user = UserFactory(phone=PHONE, email=email)
    user.set_password(PASSWORD)
    user.email_verified_at = timezone.now() if verified_email else None
    user.save(update_fields=["password", "email_verified_at", "updated_at"])
    return user


def _signed_in(user: User) -> Client:
    client = Client()
    client.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )
    return client


def _notice_rows() -> list[NotificationLog]:
    return list(NotificationLog.objects.filter(purpose=NotificationLog.Purpose.ACCOUNT))


# ---------------------------------------------------------------------------
# The email path
# ---------------------------------------------------------------------------
def test_a_password_change_is_told_to_the_verified_email(mailoutbox) -> None:
    user = _customer()
    client = _signed_in(user)

    client.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == [EMAIL]
    assert "password" in mailoutbox[0].body.lower()
    assert SHOP_PHONE in mailoutbox[0].body


def test_a_password_reset_is_told_to_the_verified_email(mailoutbox) -> None:
    _customer()
    kept: list[str] = []
    request_code(PHONE, purpose=OtpChallenge.Purpose.PASSWORD_RESET, send=kept.append)

    confirm_password_reset(
        phone=PHONE,
        channel="phone",
        code=kept[0],
        new_password="new-kabuli-42",
    )

    assert [row.event for row in _notice_rows()] == [EVENT_PASSWORD_RESET]
    assert mailoutbox[-1].to == [EMAIL]


def test_an_email_change_tells_the_old_address(mailoutbox) -> None:
    user = _customer()
    client = _signed_in(user)

    client.post(
        reverse("account_email"),
        {"email": NEW_EMAIL, "current_password": PASSWORD},
    )

    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == [EMAIL]
    assert NEW_EMAIL not in [address for message in mailoutbox for address in message.to]


def test_a_sign_out_everywhere_is_told_to_the_verified_email(mailoutbox) -> None:
    user = _customer()
    client = _signed_in(user)

    client.post(reverse("account_sign_out_everywhere"))

    assert [row.event for row in _notice_rows()] == [EVENT_SIGNED_OUT_EVERYWHERE]
    assert mailoutbox[-1].to == [EMAIL]


def test_the_notice_never_carries_a_link_or_a_code(mailoutbox) -> None:
    user = _customer()

    notify_account_change(user, EVENT_PASSWORD_CHANGED)

    body = mailoutbox[0].body
    assert "http" not in body
    assert "123456" not in body


def test_every_notice_kind_has_a_sentence() -> None:
    for event in (
        EVENT_PASSWORD_CHANGED,
        EVENT_PASSWORD_RESET,
        EVENT_EMAIL_CHANGED,
        EVENT_SIGNED_OUT_EVERYWHERE,
        EVENT_DORMANT_SIGN_IN,
    ):
        assert notice_body(event, SHOP_PHONE)


# ---------------------------------------------------------------------------
# The SMS fallback
# ---------------------------------------------------------------------------
def test_an_unverified_email_falls_back_to_one_sms() -> None:
    user = _customer(verified_email=False)

    count = notify_account_change(user, EVENT_PASSWORD_CHANGED)

    assert count == 1
    assert len(RecordingSmsBackend.messages) == 1
    phone, text = RecordingSmsBackend.messages[0]
    assert phone == PHONE
    assert "password" in text.lower()
    assert SHOP_PHONE in text
    assert "http" not in text


def test_an_account_without_an_email_gets_one_sms() -> None:
    user = _customer(email=None, verified_email=False)

    notify_account_change(user, EVENT_PASSWORD_CHANGED)

    assert len(RecordingSmsBackend.messages) == 1


def test_the_sms_fallback_stops_after_three_a_day() -> None:
    user = _customer(verified_email=False)
    hint = mask_recipient(NotificationLog.Channel.SMS, PHONE)
    for _index in range(SMS_NOTICES_PER_PHONE_PER_DAY):
        NotificationLog.objects.create(
            channel=NotificationLog.Channel.SMS,
            purpose=NotificationLog.Purpose.ACCOUNT,
            event=EVENT_PASSWORD_CHANGED,
            recipient_hint=hint,
            status=NotificationLog.Status.SENT,
        )

    count = notify_account_change(user, EVENT_PASSWORD_CHANGED)

    assert count == 0
    assert RecordingSmsBackend.messages == []


def test_the_sms_cap_counts_only_the_last_day() -> None:
    user = _customer(verified_email=False)
    hint = mask_recipient(NotificationLog.Channel.SMS, PHONE)
    old = NotificationLog.objects.create(
        channel=NotificationLog.Channel.SMS,
        purpose=NotificationLog.Purpose.ACCOUNT,
        event=EVENT_PASSWORD_CHANGED,
        recipient_hint=hint,
        status=NotificationLog.Status.SENT,
    )
    NotificationLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))

    count = notify_account_change(user, EVENT_PASSWORD_CHANGED)

    assert count == 1


# ---------------------------------------------------------------------------
# What the send log keeps
# ---------------------------------------------------------------------------
def test_the_send_log_keeps_a_masked_address() -> None:
    user = _customer()

    notify_account_change(user, EVENT_PASSWORD_CHANGED)

    row = NotificationLog.objects.get(purpose=NotificationLog.Purpose.ACCOUNT)
    assert row.recipient_hint == "a***@example.com"
    assert EMAIL not in row.recipient_hint
    assert PHONE not in row.recipient_hint


def test_a_notice_is_never_retried() -> None:
    user = _customer()

    notify_account_change(user, EVENT_PASSWORD_CHANGED)

    assert (
        NotificationLog.objects.filter(status=NotificationLog.Status.RETRY_PENDING).exists()
        is False
    )


def test_the_old_address_is_told_only_when_it_was_verified(mailoutbox) -> None:
    user = _customer(verified_email=False, email=NEW_EMAIL)

    count = notify_account_change(
        user,
        EVENT_EMAIL_CHANGED,
        old_email=EMAIL,
        old_email_verified=False,
    )

    # No verified address at all, so one SMS goes instead of any email.
    assert count == 1
    assert mailoutbox == []
    assert len(RecordingSmsBackend.messages) == 1
