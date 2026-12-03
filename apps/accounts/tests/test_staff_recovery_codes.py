"""The recovery-code page, and the codes it replaces (D103, Slice 59).

The page shows the ten codes once, only to a person whose session already
proved the second factor, and it makes ten new ones only after a fresh app
code. The old codes stop working at the same moment.
"""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken

from apps.accounts import staff_two_factor
from apps.accounts.staff_2fa_views import WRONG_CODE_MESSAGE
from apps.accounts.staff_login import STAFF_LOGIN_MAX_FAILURES, record_staff_login_failure
from apps.accounts.staff_two_factor import (
    EVENT_FAILED,
    EVENT_RECOVERY_REGENERATED,
    RECOVERY_CODE_COUNT,
)
from apps.accounts.tests.staff_helpers import (
    confirmed_device,
    current_token,
    make_staff,
    verified_client,
)
from apps.core.models import SecurityEvent
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CODES_URL = reverse("staff_2fa_recovery_codes")


@pytest.fixture(autouse=True)
def _second_factor_on(settings):
    settings.STAFF_TWO_FACTOR_REQUIRED = True


# ---------------------------------------------------------------------------
# Who may open it
# ---------------------------------------------------------------------------
def test_a_guest_is_sent_to_the_admin_login() -> None:
    response = Client().get(CODES_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))


def test_a_customer_gets_a_plain_404() -> None:
    client = Client()
    client.force_login(UserFactory())

    response = client.get(CODES_URL)

    assert response.status_code == 404


def test_a_password_only_session_is_sent_back_to_verify() -> None:
    user = make_staff()
    confirmed_device(user)
    client = Client()
    client.force_login(user)

    response = client.get(CODES_URL)

    assert response.status_code == 302
    assert response["Location"] == reverse("staff_2fa_verify")


def test_a_verified_session_sees_the_form() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.get(CODES_URL)

    assert response.status_code == 200
    assert b"code" in response.content
    assert response.context["first_time"] is False


def test_the_page_is_never_cached() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.get(CODES_URL)

    assert "no-store" in response["Cache-Control"]


def test_the_page_offers_the_way_back_to_the_admin() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.get(CODES_URL)

    assert reverse("admin:index").encode() in response.content


# ---------------------------------------------------------------------------
# Making ten new ones
# ---------------------------------------------------------------------------
def test_a_right_code_shows_ten_new_codes() -> None:
    user = make_staff()
    device = confirmed_device(user)
    client = verified_client(user, device)

    response = client.post(CODES_URL, {"code": current_token(device)})

    assert response.status_code == 200
    assert len(response.context["codes"]) == RECOVERY_CODE_COUNT
    for code in response.context["codes"]:
        assert code in response.content.decode()


def test_a_right_code_replaces_the_stored_codes() -> None:
    user = make_staff()
    device = confirmed_device(user)
    client = verified_client(user, device)

    client.post(CODES_URL, {"code": current_token(device)})

    stored = StaticToken.objects.filter(device__user=user)
    assert stored.count() == RECOVERY_CODE_COUNT
    assert StaticDevice.objects.filter(user=user).count() == 1


def test_the_old_codes_stop_working_after_a_new_set() -> None:
    user = make_staff()
    device = confirmed_device(user)
    old_codes = staff_two_factor.create_recovery_codes(user)
    client = verified_client(user, device)

    client.post(CODES_URL, {"code": current_token(device)})

    assert staff_two_factor.use_recovery_code(user, old_codes[0]) is False


def test_a_right_code_writes_the_event() -> None:
    user = make_staff()
    device = confirmed_device(user)
    client = verified_client(user, device)

    client.post(CODES_URL, {"code": current_token(device)})

    assert SecurityEvent.objects.filter(event=EVENT_RECOVERY_REGENERATED, user=user).count() == 1


def test_a_wrong_code_shows_the_neutral_sentence() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.post(CODES_URL, {"code": "000000"})

    assert response.status_code == 200
    assert str(WRONG_CODE_MESSAGE) in response.content.decode()
    assert response.context["codes"] is None


def test_a_wrong_code_keeps_the_old_codes() -> None:
    user = make_staff()
    device = confirmed_device(user)
    old_codes = staff_two_factor.create_recovery_codes(user)
    client = verified_client(user, device)

    client.post(CODES_URL, {"code": "000000"})

    assert staff_two_factor.use_recovery_code(user, old_codes[0]) is True


def test_a_wrong_code_writes_the_failed_event() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    client.post(CODES_URL, {"code": "000000"})

    assert SecurityEvent.objects.filter(event=EVENT_FAILED, user=user).count() == 1


def test_a_locked_account_cannot_make_new_codes() -> None:
    user = make_staff()
    device = confirmed_device(user)
    old_codes = staff_two_factor.create_recovery_codes(user)
    for _index in range(STAFF_LOGIN_MAX_FAILURES):
        record_staff_login_failure(user)
    client = verified_client(user, device)

    response = client.post(CODES_URL, {"code": current_token(device)})

    assert response.status_code == 200
    assert response.context["codes"] is None
    assert staff_two_factor.use_recovery_code(user, old_codes[0]) is True


def test_an_empty_post_makes_no_code() -> None:
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.post(CODES_URL, {})

    assert response.status_code == 200
    assert response.context["codes"] is None


def test_a_verified_session_still_sees_the_page_with_the_factor_off(settings) -> None:
    # The page asks for a verified session, not for the setting: an owner who
    # switched the factor off can still replace a set of codes.
    settings.STAFF_TWO_FACTOR_REQUIRED = False
    user = make_staff()
    confirmed_device(user)
    client = verified_client(user)

    response = client.get(CODES_URL)

    assert response.status_code == 200
