"""The per-IP limits the audit found missing (D102, Slice 58).

Each route family has its own scope and thirty tries an hour, so a customer
who mistypes a reset code never uses up the allowance for changing a password.
The counters live in the cache and always fail open, like every other limit.
"""

from __future__ import annotations

import pytest
from django.conf import settings as django_settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.auth_presentation import IP_LIMITED_MESSAGE
from apps.accounts.models import User
from apps.accounts.session_lifetime import SESSION_LAST_SEEN_AT, SESSION_SIGNED_IN_AT
from apps.accounts.step_up import SESSION_STEP_UP_AT, SESSION_STEP_UP_USER
from apps.core.ratelimit import (
    ACCOUNT_TRIES_PER_HOUR,
    SCOPE_ACCOUNT_EMAIL,
    SCOPE_ACCOUNT_PASSWORD,
    SCOPE_RESET,
    SCOPE_STEP_UP,
    SCOPE_VERIFY,
    SCOPE_VERIFY_CONTACT,
    is_limited,
    record,
)
from apps.core.route_access import ROUTES
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
PASSWORD = "kabuli-chana-42"
VISITOR = "127.0.0.1"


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


def _fill(scope: str, times: int = ACCOUNT_TRIES_PER_HOUR) -> None:
    """Use up one scope for the test client's address."""
    request = RequestFactory().post("/", REMOTE_ADDR=VISITOR)
    for _index in range(times):
        record(request, scope)


def _customer() -> User:
    user = UserFactory(phone=PHONE)
    user.set_password(PASSWORD)
    user.save(update_fields=["password", "updated_at"])
    return user


def _signed_in(user: User) -> Client:
    """A client with a session that has the proof and the two clocks."""
    client = Client()
    client.force_login(user)
    session = client.session
    session[SESSION_STEP_UP_AT] = __import__("time").time()
    session[SESSION_STEP_UP_USER] = user.pk
    session[SESSION_SIGNED_IN_AT] = __import__("time").time()
    session[SESSION_LAST_SEEN_AT] = __import__("time").time()
    session.save()
    return client


def _messages(response) -> list[str]:
    return [str(message) for message in get_messages(response.wsgi_request)]


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------
def test_the_limit_is_thirty_tries_an_hour() -> None:
    assert ACCOUNT_TRIES_PER_HOUR == 30


def test_every_new_scope_is_its_own_name() -> None:
    scopes = {
        SCOPE_RESET,
        SCOPE_VERIFY,
        SCOPE_VERIFY_CONTACT,
        SCOPE_ACCOUNT_PASSWORD,
        SCOPE_ACCOUNT_EMAIL,
        SCOPE_STEP_UP,
    }

    assert len(scopes) == 6


def test_the_inventory_names_the_new_scopes() -> None:
    assert SCOPE_RESET in ROUTES["account_reset_password"].limits
    assert SCOPE_VERIFY in ROUTES["account_verify"].limits
    assert SCOPE_ACCOUNT_PASSWORD in ROUTES["account_password"].limits
    assert SCOPE_ACCOUNT_EMAIL in ROUTES["account_email"].limits
    assert SCOPE_VERIFY_CONTACT in ROUTES["account_verify_phone"].limits
    assert SCOPE_STEP_UP in ROUTES["account_step_up"].limits


# ---------------------------------------------------------------------------
# Each route
# ---------------------------------------------------------------------------
def test_the_reset_page_stops_after_thirty_tries() -> None:
    _customer()
    client = Client()
    client.post(reverse("account_forgot_password"), {"identifier": PHONE})
    _fill(SCOPE_RESET)

    response = client.post(
        reverse("account_reset_password"),
        {"code": "000000", "new_password1": "new-kabuli-42", "new_password2": "new-kabuli-42"},
    )

    assert str(IP_LIMITED_MESSAGE) in _messages(response)


def test_the_verify_page_stops_after_thirty_tries() -> None:
    client = Client()
    client.post(reverse("account_login"), {"phone": PHONE})
    _fill(SCOPE_VERIFY)

    response = client.post(reverse("account_verify"), {"code": "000000"})

    assert response.status_code == 200
    assert str(IP_LIMITED_MESSAGE) in response.content.decode()


def test_the_phone_verification_page_stops_after_thirty_tries() -> None:
    user = _customer()
    # An unverified phone, so the page really has the two forms.
    user.phone_verified_at = None
    user.save(update_fields=["phone_verified_at", "updated_at"])
    client = _signed_in(user)
    _fill(SCOPE_VERIFY_CONTACT)

    response = client.post(reverse("account_verify_phone"), {"action": "send"})

    assert response.status_code == 302
    assert str(IP_LIMITED_MESSAGE) in _messages(response)
    # Nothing was sent: the limit comes first.
    assert RecordingSmsBackend.codes == []


def test_the_email_page_stops_after_thirty_tries() -> None:
    user = _customer()
    client = _signed_in(user)
    _fill(SCOPE_ACCOUNT_EMAIL)

    response = client.post(reverse("account_email"), {"email": "new@example.com"})

    assert str(IP_LIMITED_MESSAGE) in response.content.decode()


def test_the_password_page_stops_after_thirty_tries() -> None:
    user = _customer()
    client = _signed_in(user)
    _fill(SCOPE_ACCOUNT_PASSWORD)

    response = client.post(
        reverse("account_password"),
        {
            "current_password": PASSWORD,
            "new_password1": "new-kabuli-42",
            "new_password2": "new-kabuli-42",
        },
    )

    assert str(IP_LIMITED_MESSAGE) in response.content.decode()
    user.refresh_from_db(fields=["password"])
    assert user.check_password(PASSWORD)


def test_the_step_up_page_stops_after_thirty_tries() -> None:
    user = _customer()
    client = _signed_in(user)
    _fill(SCOPE_STEP_UP)

    response = client.post(reverse("account_step_up"), {"action": "send"})

    assert str(IP_LIMITED_MESSAGE) in response.content.decode()


# ---------------------------------------------------------------------------
# The scopes stay apart
# ---------------------------------------------------------------------------
def test_using_up_the_reset_scope_does_not_block_the_password_page() -> None:
    user = _customer()
    client = _signed_in(user)
    _fill(SCOPE_RESET)

    response = client.get(reverse("account_password"))

    assert response.status_code == 200
    assert str(IP_LIMITED_MESSAGE) not in response.content.decode()


def test_using_up_the_verify_scope_does_not_block_the_verify_phone_page() -> None:
    user = _customer()
    client = _signed_in(user)
    _fill(SCOPE_VERIFY)

    response = client.get(reverse("account_verify_phone"))

    assert response.status_code == 200


def test_a_limit_survives_a_second_request() -> None:
    _fill(SCOPE_RESET)
    request = RequestFactory().post("/", REMOTE_ADDR=VISITOR)

    assert is_limited(request, SCOPE_RESET, ACCOUNT_TRIES_PER_HOUR) is True
    assert is_limited(request, SCOPE_RESET, ACCOUNT_TRIES_PER_HOUR + 1) is False


def test_the_cookie_age_is_the_customer_idle_limit() -> None:
    # The limit and the session live in different places on purpose: a cache
    # flush must never sign a customer out.
    assert django_settings.SESSION_COOKIE_AGE == 30 * 24 * 60 * 60
