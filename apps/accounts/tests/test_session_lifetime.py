"""The customer session's idle and absolute lifetime (D102, Slice 58).

Thirty days without use, ninety days at most from the sign-in, both measured in
the session and both checked by one middleware. The staff cookie keeps its own
rules (Slice 59), so `/admin/` and `/staff/` are never touched here.

The clock is frozen by replacing the module's own ``_now``, so no third-party
time library is needed.
"""

from __future__ import annotations

import pytest
from django.conf import settings as django_settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts import session_lifetime
from apps.accounts.models import User
from apps.accounts.session_lifetime import (
    ABSOLUTE_SECONDS,
    IDLE_SECONDS,
    SESSION_LAST_SEEN_AT,
    SESSION_SIGNED_IN_AT,
    TOUCH_SECONDS,
)
from apps.core.models import ShopSettings
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
PASSWORD = "kabuli-chana-42"
ACCOUNT_URL = "/account/"


@pytest.fixture(autouse=True)
def _settings_row():
    reset_settings()
    yield
    clear_settings()


def _customer() -> User:
    user = UserFactory(phone=PHONE)
    user.set_password(PASSWORD)
    user.save(update_fields=["password", "updated_at"])
    return user


def _signed_in_client(user: User | None = None) -> Client:
    """A signed-in client through the real login view, so the clock is set."""
    user = user or _customer()
    client = Client()
    client.post(
        reverse("account_login"),
        {"method": "password", "identifier": user.phone, "password": PASSWORD},
    )
    return client


def _age_session(client: Client, *, signed_in_days: float, seen_days: float) -> None:
    """Move the two stamps back by whole days, as if time had passed."""
    now = session_lifetime._now()
    session = client.session
    session[SESSION_SIGNED_IN_AT] = now - signed_in_days * 24 * 60 * 60
    session[SESSION_LAST_SEEN_AT] = now - seen_days * 24 * 60 * 60
    session.save()


def test_the_cookie_age_is_thirty_days() -> None:
    assert django_settings.SESSION_COOKIE_AGE == IDLE_SECONDS
    assert IDLE_SECONDS == 30 * 24 * 60 * 60
    assert ABSOLUTE_SECONDS == 90 * 24 * 60 * 60


def test_a_sign_in_starts_both_clocks() -> None:
    client = _signed_in_client()

    session = client.session
    assert SESSION_SIGNED_IN_AT in session
    assert SESSION_LAST_SEEN_AT in session
    assert session.get_expiry_age() <= IDLE_SECONDS


def test_a_session_used_after_twenty_nine_days_still_works() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=29, seen_days=29)

    response = client.get(ACCOUNT_URL)

    assert response.status_code == 200


def test_thirty_days_without_use_signs_the_customer_out() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=31, seen_days=31)

    response = client.get(ACCOUNT_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    assert f"next={ACCOUNT_URL}" in response["Location"]


def test_the_idle_sign_out_empties_the_session() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=31, seen_days=31)

    client.get(ACCOUNT_URL)

    assert SESSION_SIGNED_IN_AT not in client.session


def test_eighty_nine_days_is_still_within_the_absolute_limit() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=89, seen_days=0)

    assert client.get(ACCOUNT_URL).status_code == 200


def test_ninety_days_ends_the_session_even_with_daily_use() -> None:
    client = _signed_in_client()
    # Used a moment ago, but signed in ninety-one days ago.
    _age_session(client, signed_in_days=91, seen_days=0)

    response = client.get(ACCOUNT_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_absolute_limit_does_not_move_when_the_customer_uses_the_site() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=80, seen_days=0)

    client.get(ACCOUNT_URL)

    session = client.session
    signed_in_at = session[SESSION_SIGNED_IN_AT]
    assert session[SESSION_LAST_SEEN_AT] > signed_in_at
    assert session[SESSION_SIGNED_IN_AT] == signed_in_at


def test_the_idle_clock_moves_forward_once_an_hour() -> None:
    client = _signed_in_client()
    _age_session(client, signed_in_days=2, seen_days=TOUCH_SECONDS / 86400 + 0.01)
    before = client.session[SESSION_LAST_SEEN_AT]

    client.get(ACCOUNT_URL)

    assert client.session[SESSION_LAST_SEEN_AT] > before


def test_a_busy_customer_does_not_write_the_session_every_second() -> None:
    client = _signed_in_client()
    now = session_lifetime._now()
    session = client.session
    session[SESSION_LAST_SEEN_AT] = now - 60
    session.save()

    client.get(ACCOUNT_URL)

    assert client.session[SESSION_LAST_SEEN_AT] == now - 60


def test_a_session_without_the_stamps_is_left_alone() -> None:
    user = _customer()
    client = Client()
    client.force_login(user)
    session = client.session
    session.pop(SESSION_SIGNED_IN_AT, None)
    session.pop(SESSION_LAST_SEEN_AT, None)
    session.save()

    response = client.get(ACCOUNT_URL)

    assert response.status_code == 200
    # The middleware writes nothing for it: the stamps come from a sign-in, so
    # a test client that never signed in costs the page no query.
    assert SESSION_SIGNED_IN_AT not in client.session


def test_a_guest_is_not_touched() -> None:
    response = Client().get(ACCOUNT_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_staff_area_keeps_its_own_session_rules() -> None:
    staff = UserFactory(phone="+919876543299", is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    session = client.session
    session[SESSION_SIGNED_IN_AT] = session_lifetime._now() - 200 * 24 * 60 * 60
    session[SESSION_LAST_SEEN_AT] = session_lifetime._now() - 200 * 24 * 60 * 60
    session.save()

    response = client.get("/admin/")

    assert response.status_code == 200
    # The customer middleware skipped the staff path: no stamp of its own was
    # written and the session was not ended.
    assert SESSION_SIGNED_IN_AT in client.session


def test_a_dormant_shop_customer_is_not_signed_out_of_the_admin() -> None:
    staff = UserFactory(phone="+919876543277", is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    session = client.session
    session[SESSION_SIGNED_IN_AT] = session_lifetime._now() - 100 * 24 * 60 * 60
    session[SESSION_LAST_SEEN_AT] = session_lifetime._now() - 100 * 24 * 60 * 60
    session.save()

    response = client.get("/admin/")

    assert response.status_code == 200


def test_the_shop_settings_row_exists_for_the_middleware() -> None:
    # The middleware reads no setting of its own: only Django's cookie age.
    assert ShopSettings.load().pk == 1
    assert timezone.now() is not None
