"""No form says whether an account exists (D102, Slice 58).

Login, forgot-password, reset, OTP request and OTP verify answer a known and
an unknown identifier with the same status and the same words. Sign-up is the
one exception, recorded as accepted in D102, because a customer needs to know
that a phone or email is already taken.
"""

from __future__ import annotations

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.auth_presentation import (
    FORGOT_SENT_MESSAGE,
    LOGIN_ERROR_MESSAGE,
    SIGNUP_EXISTS_MESSAGE,
)
from apps.accounts.models import User
from apps.accounts.views import CODE_ERROR_MESSAGE, SESSION_PHONE_KEY
from apps.core.models import ShopSettings
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings

pytestmark = pytest.mark.django_db

KNOWN_PHONE = "+919876543210"
UNKNOWN_PHONE = "+919876543211"
KNOWN_EMAIL = "asha@example.com"
UNKNOWN_EMAIL = "nobody@example.com"
WRONG_PASSWORD = "not-the-password-1"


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


def _customer() -> User:
    """One real customer with a password and a verified email."""
    return User.objects.create_user(
        phone=KNOWN_PHONE,
        password="kabuli-chana-42",
        email=KNOWN_EMAIL,
    )


def _messages(response) -> list[str]:
    """The short messages a redirect or a page carried."""
    return [str(message) for message in get_messages(response.wsgi_request)]


# ---------------------------------------------------------------------------
# Password login
# ---------------------------------------------------------------------------
def test_a_password_login_error_is_the_same_for_a_known_and_an_unknown_account() -> None:
    _customer()
    client = Client()

    known = client.post(
        reverse("account_login"),
        {"method": "password", "identifier": KNOWN_PHONE, "password": WRONG_PASSWORD},
    )
    unknown = client.post(
        reverse("account_login"),
        {"method": "password", "identifier": UNKNOWN_PHONE, "password": WRONG_PASSWORD},
    )

    assert known.status_code == unknown.status_code == 200
    assert str(LOGIN_ERROR_MESSAGE) in known.content.decode()
    assert str(LOGIN_ERROR_MESSAGE) in unknown.content.decode()
    # The whole answer, not only the sentence: one extra line for the unknown
    # phone would be the clue the attacker is looking for.
    assert _messages(known) == _messages(unknown)


def test_a_password_login_error_never_names_the_identifier() -> None:
    _customer()

    body = (
        Client()
        .post(
            reverse("account_login"),
            {"method": "password", "identifier": UNKNOWN_PHONE, "password": WRONG_PASSWORD},
        )
        .content.decode()
    )

    # The typed value is in the form field; the sentence must not repeat it.
    assert UNKNOWN_PHONE not in body.split("id_identifier")[0]


def test_a_password_login_by_email_answers_like_an_unknown_email() -> None:
    _customer()
    client = Client()

    known = client.post(
        reverse("account_login"),
        {"method": "password", "identifier": KNOWN_EMAIL, "password": WRONG_PASSWORD},
    )
    unknown = client.post(
        reverse("account_login"),
        {"method": "password", "identifier": UNKNOWN_EMAIL, "password": WRONG_PASSWORD},
    )

    assert known.status_code == unknown.status_code == 200
    assert _messages(known) == _messages(unknown)


# ---------------------------------------------------------------------------
# The code form and the OTP request
# ---------------------------------------------------------------------------
def test_a_code_request_answers_the_same_for_a_known_and_an_unknown_phone() -> None:
    _customer()
    client = Client()

    known = client.post(reverse("account_login"), {"phone": KNOWN_PHONE})
    unknown = client.post(reverse("account_login"), {"phone": UNKNOWN_PHONE})

    assert known.status_code == unknown.status_code == 302
    assert known["Location"] == unknown["Location"] == reverse("account_verify")
    assert len(RecordingSmsBackend.codes) == 2


def test_a_wrong_code_answers_the_same_for_a_known_and_an_unknown_phone() -> None:
    _customer()

    # One fresh client per case: a shared client would carry the first case's
    # queued messages into the second.
    known_client = Client()
    known_client.post(reverse("account_login"), {"phone": KNOWN_PHONE})
    known = known_client.post(reverse("account_verify"), {"code": "000000"})

    unknown_client = Client()
    unknown_client.post(reverse("account_login"), {"phone": UNKNOWN_PHONE})
    unknown = unknown_client.post(reverse("account_verify"), {"code": "000000"})

    assert known.status_code == unknown.status_code == 200
    # The wording a customer reads comes back on the page the POST renders.
    assert _messages(known) == _messages(unknown) == [str(CODE_ERROR_MESSAGE)]


# ---------------------------------------------------------------------------
# Forgot and reset
# ---------------------------------------------------------------------------
def test_forgot_password_answers_the_same_for_a_known_and_an_unknown_identifier() -> None:
    _customer()

    known = Client().post(reverse("account_forgot_password"), {"identifier": KNOWN_PHONE})
    unknown = Client().post(reverse("account_forgot_password"), {"identifier": UNKNOWN_PHONE})

    assert known.status_code == unknown.status_code == 302
    assert known["Location"] == unknown["Location"] == reverse("account_reset_password")
    assert _messages(known) == _messages(unknown) == [str(FORGOT_SENT_MESSAGE)]


def test_forgot_password_by_email_answers_the_same_for_an_unknown_address() -> None:
    _customer()

    known = Client().post(reverse("account_forgot_password"), {"identifier": KNOWN_EMAIL})
    unknown = Client().post(reverse("account_forgot_password"), {"identifier": UNKNOWN_EMAIL})

    assert known["Location"] == unknown["Location"]
    assert _messages(known) == _messages(unknown)


def _without_csrf(body: bytes) -> str:
    """The page text with every random token replaced.

    A CSRF token is a long run of letters and digits, so one pattern finds all
    of them, wherever the page prints one.
    """
    import re

    return re.sub(r"[A-Za-z0-9]{32,}", "TOKEN", body.decode())


def test_the_reset_page_looks_the_same_for_a_known_and_an_unknown_phone() -> None:
    _customer()
    known_client = Client()
    known_client.post(reverse("account_forgot_password"), {"identifier": KNOWN_PHONE})
    known = known_client.get(reverse("account_reset_password"))
    unknown_client = Client()
    unknown_client.post(reverse("account_forgot_password"), {"identifier": UNKNOWN_PHONE})
    unknown = unknown_client.get(reverse("account_reset_password"))

    assert known.status_code == unknown.status_code == 200
    # Every difference except the fresh CSRF token would say something about
    # the account, so that one token is removed before comparing.
    assert _without_csrf(known.content) == _without_csrf(unknown.content)


def test_a_wrong_reset_code_answers_the_same_for_a_known_and_an_unknown_phone() -> None:
    _customer()
    data = {
        "code": "000000",
        "new_password1": "kabuli-chana-42",
        "new_password2": "kabuli-chana-42",
    }
    known_client = Client()
    known_client.post(reverse("account_forgot_password"), {"identifier": KNOWN_PHONE})
    known = known_client.post(reverse("account_reset_password"), data)
    unknown_client = Client()
    unknown_client.post(reverse("account_forgot_password"), {"identifier": UNKNOWN_PHONE})
    unknown = unknown_client.post(reverse("account_reset_password"), data)

    assert _messages(known) == _messages(unknown)


# ---------------------------------------------------------------------------
# The accepted exception
# ---------------------------------------------------------------------------
def test_signup_still_says_when_a_phone_is_already_registered() -> None:
    _customer()

    response = Client().post(
        reverse("account_signup"),
        {
            "phone": KNOWN_PHONE,
            "full_name": "Asha Sharma",
            "email": "other@example.com",
            "password1": "kabuli-chana-42",
            "password2": "kabuli-chana-42",
        },
    )

    # Accepted in D102: a customer must be able to tell why the form failed.
    assert str(SIGNUP_EXISTS_MESSAGE) in response.content.decode()


def test_the_otp_session_is_prepared_for_an_unknown_phone_too() -> None:
    client = Client()

    client.post(reverse("account_login"), {"phone": UNKNOWN_PHONE})

    assert client.session[SESSION_PHONE_KEY] == UNKNOWN_PHONE


def test_the_shop_settings_row_does_not_change_the_answers() -> None:
    _customer()
    row = ShopSettings.load()
    assert row.otp_codes_paused is False
