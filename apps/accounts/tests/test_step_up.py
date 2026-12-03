"""The recent proof before a sensitive change (D102, Slice 58).

Setting a first password, changing the password and changing the email need a
proof from the last fifteen minutes: the password typed at sign-in, or a code
to the phone on the one short confirm page. A stolen session that never signed
in cannot pass it.
"""

from __future__ import annotations

import logging
import time

import pytest
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.auth_presentation import IP_LIMITED_MESSAGE, STEP_UP_ERROR_MESSAGE
from apps.accounts.models import User
from apps.accounts.step_up import SESSION_STEP_UP_AT, SESSION_STEP_UP_USER, has_recent_proof
from apps.core.ratelimit import ACCOUNT_TRIES_PER_HOUR, SCOPE_STEP_UP, record
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
EMAIL = "asha@example.com"
PASSWORD = "kabuli-chana-42"
# The password the change tests move to. A plain made-up word, like the other
# test passwords in this project, so the secret scanner does not read it as a key.
SECOND_PASSWORD = "NewPass456"
STEP_UP_URL = reverse("account_step_up")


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


def _customer(*, password: str | None = PASSWORD) -> User:
    if password is None:
        # ``create_user`` without a password calls ``set_unusable_password``,
        # which is what an OTP-only customer really has.
        return User.objects.create_user(phone=PHONE, email=EMAIL)
    user = UserFactory(phone=PHONE, email=EMAIL)
    user.set_password(password)
    user.save(update_fields=["password", "updated_at"])
    return user


def _signed_in(user: User | None = None) -> tuple[Client, User]:
    """A real sign-in, which records the proof a customer really has."""
    user = user or _customer()
    client = Client()
    client.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )
    return client, user


def _without_proof(client: Client) -> None:
    """Forget the proof, the way a stolen session that never signed in has none."""
    session = client.session
    session.pop(SESSION_STEP_UP_AT, None)
    session.pop(SESSION_STEP_UP_USER, None)
    session.save()


def test_a_real_sign_in_records_the_proof() -> None:
    client, user = _signed_in()
    request = RequestFactory().get("/")
    request.session = client.session
    request.user = user

    assert has_recent_proof(request) is True


def test_a_password_change_without_a_proof_goes_to_the_confirm_page() -> None:
    client, _user = _signed_in()
    _without_proof(client)

    response = client.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    assert response.status_code == 302
    assert response["Location"].startswith(STEP_UP_URL)
    assert "next=/account/password/" in response["Location"]


def test_a_password_change_with_a_proof_is_saved() -> None:
    client, user = _signed_in()

    response = client.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    assert response.status_code == 302
    user.refresh_from_db(fields=["password"])
    assert user.check_password("new-kabuli-42")


def test_an_email_change_without_a_proof_goes_to_the_confirm_page() -> None:
    client, _user = _signed_in()
    _without_proof(client)

    response = client.post(
        reverse("account_email"),
        {"email": "new@example.com", "current_password": PASSWORD},
    )

    assert response.status_code == 302
    assert response["Location"].startswith(STEP_UP_URL)


def test_an_otp_only_customer_needs_a_proof_to_set_a_first_password() -> None:
    user = _customer(password=None)
    client = Client()
    client.force_login(user)

    response = client.post(
        reverse("account_password"),
        {"new_password1": "new-kabuli-42", "new_password2": "new-kabuli-42"},
    )

    assert response.status_code == 302
    assert response["Location"].startswith(STEP_UP_URL)
    user.refresh_from_db(fields=["password"])
    assert user.has_usable_password() is False


def test_the_confirm_page_sends_a_code_to_the_account_phone() -> None:
    client, _user = _signed_in()
    _without_proof(client)

    client.post(STEP_UP_URL, {"action": "send", "next": ""})

    assert len(RecordingSmsBackend.codes) == 1
    assert RecordingSmsBackend.codes[0][0] == PHONE


def test_the_right_code_records_the_proof_and_returns_to_the_page() -> None:
    client, _user = _signed_in()
    _without_proof(client)
    client.post(STEP_UP_URL, {"action": "send", "next": "/account/password/"})
    code = RecordingSmsBackend.codes[0][1]

    response = client.post(
        STEP_UP_URL,
        {"action": "confirm", "code": code, "next": "/account/password/"},
    )

    assert response.status_code == 302
    assert response["Location"] == "/account/password/"
    session = client.session
    assert session[SESSION_STEP_UP_AT] is not None


def test_a_wrong_code_shows_the_one_error_and_records_nothing() -> None:
    client, _user = _signed_in()
    _without_proof(client)
    client.post(STEP_UP_URL, {"action": "send", "next": ""})

    response = client.post(STEP_UP_URL, {"action": "confirm", "code": "000000", "next": ""})

    assert response.status_code == 200
    assert str(STEP_UP_ERROR_MESSAGE) in response.content.decode()
    assert SESSION_STEP_UP_AT not in client.session


def test_a_proof_older_than_fifteen_minutes_is_refused() -> None:
    client, user = _signed_in()
    session = client.session
    session[SESSION_STEP_UP_AT] = time.time() - 16 * 60
    session[SESSION_STEP_UP_USER] = user.pk
    session.save()
    request = RequestFactory().get("/")
    request.session = client.session
    request.user = user

    assert has_recent_proof(request) is False


def test_a_proof_belongs_to_one_account() -> None:
    client, user = _signed_in()
    other = UserFactory(phone="+919876543299")
    # The proof was made for ``user``; a session now claiming to be ``other``
    # must not inherit it.
    session = client.session
    session[SESSION_STEP_UP_USER] = user.pk
    session.save()
    request = RequestFactory().get("/")
    request.session = client.session
    request.user = other

    assert has_recent_proof(request) is False


def test_a_passed_proof_is_written_in_a_security_line(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")
    client, user = _signed_in()
    _without_proof(client)
    client.post(STEP_UP_URL, {"action": "send", "next": ""})

    client.post(
        STEP_UP_URL,
        {"action": "confirm", "code": RecordingSmsBackend.codes[0][1], "next": ""},
    )

    assert f"event=step_up_passed user={user.pk}" in caplog.text


def test_a_failed_proof_is_written_in_a_security_line(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")
    client, user = _signed_in()
    _without_proof(client)
    client.post(STEP_UP_URL, {"action": "send", "next": ""})

    client.post(STEP_UP_URL, {"action": "confirm", "code": "000000", "next": ""})

    assert f"event=step_up_failed user={user.pk}" in caplog.text


def test_an_open_redirect_in_next_is_refused() -> None:
    client, _user = _signed_in()
    _without_proof(client)

    response = client.post(
        STEP_UP_URL,
        {"action": "confirm", "code": "000000", "next": "https://evil.example/"},
    )

    assert response.status_code == 200
    # The page prints no link to the other site and the form carries no next.
    assert "evil.example" not in response.content.decode()


def test_the_confirm_page_is_limited_per_address() -> None:
    client, _user = _signed_in()
    _without_proof(client)
    request = RequestFactory().post("/", REMOTE_ADDR="127.0.0.1")
    for _index in range(ACCOUNT_TRIES_PER_HOUR):
        record(request, SCOPE_STEP_UP)

    response = client.post(STEP_UP_URL, {"action": "confirm", "code": "000000"})

    assert str(IP_LIMITED_MESSAGE) in response.content.decode()


def test_the_proof_is_used_up_by_a_password_change() -> None:
    client, _user = _signed_in()
    client.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    response = client.post(
        reverse("account_password"),
        {
            "current_password": "new-kabuli-42",
            "new_password1": SECOND_PASSWORD,
            "new_password2": SECOND_PASSWORD,
        },
    )

    assert response.status_code == 302
    assert response["Location"].startswith(STEP_UP_URL)


def test_the_account_page_explains_the_button() -> None:
    client, _user = _signed_in()

    body = client.get(reverse("account_home")).content.decode()

    assert "Sign out of all other devices" in body
