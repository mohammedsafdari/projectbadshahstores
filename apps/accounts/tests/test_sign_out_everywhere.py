"""Signing out every other device of one customer (D102, Slice 58).

The per-user counter is part of the session hash, so bumping it ends every
other session at once while the session that bumped it stays signed in.
"""

from __future__ import annotations

import logging

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.account_notices import EVENT_SIGNED_OUT_EVERYWHERE
from apps.accounts.auth_presentation import SIGNED_OUT_EVERYWHERE_MESSAGE
from apps.accounts.models import User
from apps.accounts.passwords import REASON_OK, authenticate_customer_password
from apps.notifications.models import NotificationLog
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
EMAIL = "asha@example.com"
PASSWORD = "kabuli-chana-42"
URL = reverse("account_sign_out_everywhere")


@pytest.fixture(autouse=True)
def _environment(settings):
    reset_settings()
    cache.clear()
    settings.SMS_BACKEND = "apps.notifications.tests.recording.RecordingSmsBackend"
    yield
    cache.clear()
    clear_settings()


def _customer() -> User:
    user = UserFactory(phone=PHONE, email=EMAIL)
    user.set_password(PASSWORD)
    user.save(update_fields=["password", "updated_at"])
    return user


def _signed_in() -> tuple[Client, User]:
    """One signed-in browser for this customer."""
    user = _customer()
    client = Client()
    client.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )
    return client, user


def test_the_button_signs_out_every_other_browser() -> None:
    first, _user = _signed_in()
    second = Client()
    second.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )

    first.post(URL)

    response = second.get(reverse("account_home"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_browser_that_pressed_the_button_stays_signed_in() -> None:
    first, _user = _signed_in()

    first.post(URL)

    assert first.get(reverse("account_home")).status_code == 200


def test_the_counter_moves_by_one() -> None:
    first, user = _signed_in()

    first.post(URL)

    user.refresh_from_db(fields=["session_epoch"])
    assert user.session_epoch == 1


def test_a_second_press_works_again() -> None:
    first, user = _signed_in()

    first.post(URL)
    first.post(URL)

    user.refresh_from_db(fields=["session_epoch"])
    assert user.session_epoch == 2


def test_the_action_is_post_only() -> None:
    first, _user = _signed_in()

    assert first.get(URL).status_code == 405


def test_a_guest_is_sent_to_the_login() -> None:
    response = Client().post(URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_customer_is_told_what_happened() -> None:
    first, _user = _signed_in()

    response = first.post(URL)

    stored = [str(message) for message in get_messages(response.wsgi_request)]
    assert str(SIGNED_OUT_EVERYWHERE_MESSAGE) in stored


def test_a_security_line_is_written(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")
    first, user = _signed_in()

    first.post(URL)

    assert f"event=sign_out_everywhere user={user.pk}" in caplog.text
    assert PHONE not in caplog.text


def test_a_notice_is_written_to_the_send_log() -> None:
    first, _user = _signed_in()

    first.post(URL)

    row = NotificationLog.objects.get(purpose=NotificationLog.Purpose.ACCOUNT)
    assert row.event == EVENT_SIGNED_OUT_EVERYWHERE
    assert row.recipient_hint == "a***@example.com"


def test_a_password_change_signs_out_the_other_browser() -> None:
    first, _user = _signed_in()
    second = Client()
    second.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )

    first.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    assert first.get(reverse("account_home")).status_code == 200
    assert second.get(reverse("account_home")).status_code == 302


def test_a_password_reset_signs_out_every_browser() -> None:
    _customer()
    browser = Client()
    browser.post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": PASSWORD},
    )

    from apps.accounts.models import OtpChallenge
    from apps.accounts.otp import request_code
    from apps.accounts.password_reset import confirm_password_reset

    kept: list[str] = []
    request_code(
        PHONE,
        purpose=OtpChallenge.Purpose.PASSWORD_RESET,
        send=kept.append,
    )
    outcome = confirm_password_reset(
        phone=PHONE,
        channel="phone",
        code=kept[0],
        new_password="new-kabuli-42",
    )

    assert outcome.ok is True
    assert browser.get(reverse("account_home")).status_code == 302


def test_the_new_password_still_logs_in() -> None:
    first, _user = _signed_in()
    first.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    result = authenticate_customer_password(PHONE, "new-kabuli-42")

    assert result.reason == REASON_OK
