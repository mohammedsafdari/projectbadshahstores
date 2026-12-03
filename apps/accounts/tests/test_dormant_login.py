"""A sign-in after 180 days of silence (D102, Slice 58).

A dormant account with a verified email must enter a code sent to that email
before the sign-in finishes, and is told that it signed in. With no verified
email it signs in as before, and D102 records the leftover risk.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.account_notices import EVENT_DORMANT_SIGN_IN
from apps.accounts.models import OtpChallenge, User
from apps.notifications.models import NotificationLog
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
EMAIL = "asha@example.com"
PASSWORD = "kabuli-chana-42"
WAKE_URL = reverse("account_dormant")


@pytest.fixture(autouse=True)
def _environment(settings):
    reset_settings()
    cache.clear()
    RecordingSmsBackend.codes.clear()
    settings.SMS_BACKEND = "apps.notifications.tests.recording.RecordingSmsBackend"
    yield
    RecordingSmsBackend.codes.clear()
    cache.clear()
    clear_settings()


def _customer(*, days_since_login: float = 181, email: str | None = EMAIL) -> User:
    user = UserFactory(phone=PHONE, email=email)
    user.set_password(PASSWORD)
    user.email_verified_at = timezone.now() if email else None
    user.last_login = timezone.now() - timedelta(days=days_since_login)
    user.save(update_fields=["password", "email_verified_at", "last_login", "updated_at"])
    return user


def _password_login() -> Client:
    client = Client()
    return client, client.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )


def _code_from_mail(message) -> str:
    """The six digits in the one verification email."""
    match = re.search(r"\b(\d{6})\b", message.body)
    assert match is not None
    return match.group(1)


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------
def test_a_dormant_account_goes_to_the_confirm_page(mailoutbox) -> None:
    _customer()

    _client, response = _password_login()

    assert response.status_code == 302
    assert response["Location"] == WAKE_URL
    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == [EMAIL]


def test_the_code_is_an_email_verify_code(mailoutbox) -> None:
    user = _customer()

    _client, _response = _password_login()

    challenge = OtpChallenge.objects.get(phone=user.phone)
    assert challenge.purpose == OtpChallenge.Purpose.EMAIL_VERIFY
    assert challenge.channel == OtpChallenge.Channel.EMAIL


def test_the_right_code_finishes_the_sign_in(mailoutbox) -> None:
    _customer()
    client, _response = _password_login()
    code = _code_from_mail(mailoutbox[0])

    response = client.post(WAKE_URL, {"action": "confirm", "code": code})

    assert response.status_code == 302
    assert response["Location"] == reverse("home")
    assert client.get(reverse("account_home")).status_code == 200


def test_the_sign_in_is_told_to_the_email(mailoutbox) -> None:
    _customer()
    client, _response = _password_login()
    code = _code_from_mail(mailoutbox[0])

    client.post(WAKE_URL, {"action": "confirm", "code": code})

    events = list(
        NotificationLog.objects.filter(purpose=NotificationLog.Purpose.ACCOUNT).values_list(
            "event", flat=True
        )
    )
    assert events == [EVENT_DORMANT_SIGN_IN]


def test_a_wrong_code_leaves_the_customer_out(mailoutbox) -> None:
    _customer()
    client, _response = _password_login()

    response = client.post(WAKE_URL, {"action": "confirm", "code": "000000"})

    assert response.status_code == 200
    assert client.get(reverse("account_home")).status_code == 302


def test_the_wake_page_can_send_a_second_code(mailoutbox) -> None:
    _customer()
    client, _response = _password_login()
    # The thirty-second resend rule has passed; the second code is allowed.
    OtpChallenge.objects.filter(phone=PHONE).update(
        created_at=timezone.now() - timedelta(seconds=60)
    )

    client.post(WAKE_URL, {"action": "send"})

    assert len(mailoutbox) == 2


def test_the_pending_account_is_forgotten_after_the_check(mailoutbox) -> None:
    _customer()
    client, _response = _password_login()
    code = _code_from_mail(mailoutbox[0])

    client.post(WAKE_URL, {"action": "confirm", "code": code})

    assert "dormant_user_id" not in client.session


def test_the_wake_page_needs_a_pending_account() -> None:
    response = Client().get(WAKE_URL)

    assert response.status_code == 302
    assert response["Location"] == reverse("account_login")


# ---------------------------------------------------------------------------
# When the check is skipped
# ---------------------------------------------------------------------------
def test_one_hundred_and_seventy_nine_days_signs_in_at_once() -> None:
    _customer(days_since_login=179)

    _client, response = _password_login()

    assert response["Location"] == reverse("home")


def test_an_account_that_never_signed_in_is_not_dormant() -> None:
    user = _customer()
    user.last_login = None
    user.save(update_fields=["last_login", "updated_at"])

    _client, response = _password_login()

    assert response["Location"] == reverse("home")


def test_no_verified_email_signs_in_as_before(mailoutbox) -> None:
    _customer(email=None)

    _client, response = _password_login()

    assert response["Location"] == reverse("home")
    assert mailoutbox == []


def test_an_unverified_email_signs_in_as_before(mailoutbox) -> None:
    user = _customer()
    user.email_verified_at = None
    user.save(update_fields=["email_verified_at", "updated_at"])

    _client, response = _password_login()

    assert response["Location"] == reverse("home")
    assert mailoutbox == []


def test_a_dormant_otp_login_also_asks_for_the_email_code(mailoutbox) -> None:
    _customer()
    client = Client()
    client.post(reverse("account_login"), {"phone": PHONE})
    assert len(RecordingSmsBackend.codes) == 1
    sms_code = RecordingSmsBackend.codes[0][1]

    response = client.post(reverse("account_verify"), {"code": sms_code})

    assert response.status_code == 302
    assert response["Location"] == WAKE_URL
    assert len(mailoutbox) == 1
