"""The two login-step pages: verify a code, or enrol an app (D103, Slice 59).

Both pages are the only ones a staff member reaches with a password alone, so
each test also pins what a guest, a customer and an already-verified person
gets. ``STAFF_TWO_FACTOR_REQUIRED`` is switched on here with the settings
fixture, because the test settings keep it off for the older suite.
"""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts import staff_two_factor
from apps.accounts.models import User
from apps.accounts.staff_2fa_views import CLOSED_WINDOW_MESSAGE, WRONG_CODE_MESSAGE
from apps.accounts.staff_login import (
    STAFF_LOGIN_MAX_FAILURES,
    record_staff_login_failure,
    staff_login_locked,
)
from apps.accounts.staff_session import (
    SESSION_STAFF_LAST_SEEN_AT,
    SESSION_STAFF_SIGNED_IN_AT,
    STAFF_IDLE_SECONDS,
)
from apps.accounts.staff_two_factor import (
    EVENT_ENROLLED,
    EVENT_FAILED,
    EVENT_VERIFIED,
    RECOVERY_CODE_COUNT,
    enrolment_open,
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

VERIFY_URL = reverse("staff_2fa_verify")
ENROL_URL = reverse("staff_2fa_enrol")


@pytest.fixture(autouse=True)
def _second_factor_on(settings):
    settings.STAFF_TWO_FACTOR_REQUIRED = True


def _unverified_client(user: User) -> Client:
    """A signed-in staff client that has proved only its password."""
    client = Client()
    client.force_login(user)
    return client


# ---------------------------------------------------------------------------
# Who may open the two pages
# ---------------------------------------------------------------------------
def test_a_guest_is_sent_to_the_admin_login_from_verify() -> None:
    response = Client().get(VERIFY_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))


def test_a_guest_is_sent_to_the_admin_login_from_enrolment() -> None:
    response = Client().get(ENROL_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))


def test_a_customer_gets_a_plain_404_from_verify() -> None:
    client = Client()
    client.force_login(UserFactory())

    response = client.get(VERIFY_URL)

    assert response.status_code == 404


def test_a_customer_gets_a_plain_404_from_enrolment() -> None:
    client = Client()
    client.force_login(UserFactory())

    response = client.get(ENROL_URL)

    assert response.status_code == 404


def test_a_verified_staff_member_is_sent_on_from_verify() -> None:
    user = make_staff()
    client = verified_client(user)

    response = client.get(VERIFY_URL)

    assert response.status_code == 302
    assert response["Location"] == reverse("admin:index")


def test_a_verified_staff_member_is_sent_back_to_verify_from_enrolment() -> None:
    user = make_staff()
    client = verified_client(user)

    response = client.get(ENROL_URL)

    assert response.status_code == 302
    assert response["Location"] == VERIFY_URL


# ---------------------------------------------------------------------------
# The verify page
# ---------------------------------------------------------------------------
def test_the_verify_page_asks_for_the_code() -> None:
    user = make_staff()
    confirmed_device(user)

    response = _unverified_client(user).get(VERIFY_URL)

    assert response.status_code == 200
    assert b"otp_token" in response.content
    assert b"recovery_code" in response.content


def test_the_verify_page_is_never_cached() -> None:
    user = make_staff()
    confirmed_device(user)

    response = _unverified_client(user).get(VERIFY_URL)

    assert "no-store" in response["Cache-Control"]


def test_a_staff_member_with_no_device_is_sent_to_enrolment() -> None:
    user = make_staff()

    response = _unverified_client(user).get(VERIFY_URL)

    assert response.status_code == 302
    assert response["Location"] == ENROL_URL


def test_a_wrong_code_keeps_the_person_on_the_page() -> None:
    user = make_staff()
    confirmed_device(user)

    response = _unverified_client(user).post(VERIFY_URL, {"otp_token": "000000"})

    assert response.status_code == 200
    assert str(WRONG_CODE_MESSAGE) in response.content.decode()
    assert SecurityEvent.objects.filter(event=EVENT_FAILED, user=user).count() == 1


def test_a_wrong_code_is_counted_against_the_account() -> None:
    user = make_staff()
    confirmed_device(user)

    _unverified_client(user).post(VERIFY_URL, {"otp_token": "000000"})

    assert staff_login_locked(user) is False
    _unverified_client(user).post(VERIFY_URL, {"otp_token": "000001"})
    _unverified_client(user).post(VERIFY_URL, {"otp_token": "000002"})
    _unverified_client(user).post(VERIFY_URL, {"otp_token": "000003"})
    _unverified_client(user).post(VERIFY_URL, {"otp_token": "000004"})

    assert staff_login_locked(user) is True


def test_a_locked_account_cannot_verify_even_with_a_right_code() -> None:
    user = make_staff()
    device = confirmed_device(user)
    for _index in range(STAFF_LOGIN_MAX_FAILURES):
        record_staff_login_failure(user)

    response = _unverified_client(user).post(VERIFY_URL, {"otp_token": current_token(device)})

    assert response.status_code == 200
    assert b"Too many wrong tries" in response.content


def test_a_right_code_signs_the_second_factor_in() -> None:
    user = make_staff()
    device = confirmed_device(user)

    response = _unverified_client(user).post(VERIFY_URL, {"otp_token": current_token(device)})

    assert response.status_code == 302
    assert response["Location"] == reverse("admin:index")
    assert SecurityEvent.objects.filter(event=EVENT_VERIFIED, user=user).count() == 1


def test_a_right_code_starts_the_staff_clocks() -> None:
    user = make_staff()
    device = confirmed_device(user)
    client = _unverified_client(user)

    client.post(VERIFY_URL, {"otp_token": current_token(device)})

    session = client.session
    assert SESSION_STAFF_SIGNED_IN_AT in session
    assert SESSION_STAFF_LAST_SEEN_AT in session


def test_a_right_code_opens_the_admin() -> None:
    user = make_staff()
    device = confirmed_device(user)
    client = _unverified_client(user)

    client.post(VERIFY_URL, {"otp_token": current_token(device)})

    assert client.get(reverse("admin:index")).status_code == 200


def test_a_recovery_code_also_signs_in() -> None:
    user = make_staff()
    device = confirmed_device(user)
    codes = staff_two_factor.create_recovery_codes(user)

    response = _unverified_client(user).post(VERIFY_URL, {"recovery_code": codes[0]})

    assert response.status_code == 302
    event = SecurityEvent.objects.get(event=EVENT_VERIFIED, user=user)
    assert event.detail == ""
    assert device.confirmed is True


def test_a_recovery_code_is_spent_by_the_page() -> None:
    user = make_staff()
    confirmed_device(user)
    codes = staff_two_factor.create_recovery_codes(user)

    _unverified_client(user).post(VERIFY_URL, {"recovery_code": codes[0]})

    assert staff_two_factor.use_recovery_code(user, codes[0]) is False


def test_a_used_recovery_code_is_refused_the_second_time() -> None:
    user = make_staff()
    confirmed_device(user)
    codes = staff_two_factor.create_recovery_codes(user)
    client = _unverified_client(user)
    client.post(VERIFY_URL, {"recovery_code": codes[0]})

    response = _unverified_client(user).post(VERIFY_URL, {"recovery_code": codes[0]})

    assert response.status_code == 200
    assert str(WRONG_CODE_MESSAGE) in response.content.decode()


def test_an_empty_post_does_not_sign_in() -> None:
    user = make_staff()
    confirmed_device(user)

    response = _unverified_client(user).post(VERIFY_URL, {})

    assert response.status_code == 200


def test_the_verify_page_honours_a_local_next() -> None:
    user = make_staff()
    device = confirmed_device(user)

    response = _unverified_client(user).post(
        VERIFY_URL,
        {"otp_token": current_token(device), "next": "/staff/orders/"},
    )

    assert response["Location"] == "/staff/orders/"


def test_the_verify_page_refuses_a_next_on_another_host() -> None:
    user = make_staff()
    device = confirmed_device(user)

    response = _unverified_client(user).post(
        VERIFY_URL,
        {"otp_token": current_token(device), "next": "https://evil.example/"},
    )

    assert response["Location"] == reverse("admin:index")


def test_the_verify_page_refuses_a_protocol_relative_next() -> None:
    user = make_staff()
    device = confirmed_device(user)

    response = _unverified_client(user).post(
        VERIFY_URL,
        {"otp_token": current_token(device), "next": "//evil.example/"},
    )

    assert response["Location"] == reverse("admin:index")


def test_the_verify_page_keeps_a_safe_next_in_the_form() -> None:
    user = make_staff()
    confirmed_device(user)

    response = _unverified_client(user).get(f"{VERIFY_URL}?next=/staff/orders/")

    assert b'value="/staff/orders/"' in response.content


def test_with_the_second_factor_off_the_verify_page_steps_aside(settings) -> None:
    settings.STAFF_TWO_FACTOR_REQUIRED = False
    user = make_staff()

    response = _unverified_client(user).get(VERIFY_URL)

    assert response.status_code == 302
    assert response["Location"] == reverse("admin:index")


# ---------------------------------------------------------------------------
# The enrolment page
# ---------------------------------------------------------------------------
def test_enrolment_shows_a_secret_and_a_qr_code() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)

    response = _unverified_client(user).get(ENROL_URL)

    assert response.status_code == 200
    assert b"<svg" in response.content
    device = TOTPDevice.objects.get(user=user)
    assert response.context["secret"] == device.key
    assert device.confirmed is False


def test_enrolment_is_never_cached() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)

    response = _unverified_client(user).get(ENROL_URL)

    assert "no-store" in response["Cache-Control"]


def test_enrolment_reuses_the_pending_device_on_a_reload() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    client = _unverified_client(user)

    client.get(ENROL_URL)
    client.get(ENROL_URL)

    assert TOTPDevice.objects.filter(user=user).count() == 1


def test_a_closed_window_shows_the_ask_the_owner_message() -> None:
    user = make_staff()

    response = _unverified_client(user).get(ENROL_URL)

    assert response.status_code == 200
    assert str(CLOSED_WINDOW_MESSAGE) in response.content.decode()
    assert TOTPDevice.objects.filter(user=user).count() == 0


def test_a_closed_window_ignores_a_post() -> None:
    user = make_staff()

    response = _unverified_client(user).post(ENROL_URL, {"code": "123456"})

    assert response.status_code == 200
    assert TOTPDevice.objects.filter(user=user).count() == 0


def test_a_wrong_enrolment_code_keeps_the_pending_device() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    client = _unverified_client(user)
    device = staff_two_factor.start_enrolment(user)

    response = client.post(ENROL_URL, {"code": "000000"})

    assert response.status_code == 200
    assert str(WRONG_CODE_MESSAGE) in response.content.decode()
    device.refresh_from_db()
    assert device.confirmed is False
    assert SecurityEvent.objects.filter(event=EVENT_FAILED, user=user).count() == 1


def test_a_right_enrolment_code_shows_the_ten_codes() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    device = staff_two_factor.start_enrolment(user)

    response = _unverified_client(user).post(ENROL_URL, {"code": current_token(device)})

    assert response.status_code == 200
    assert len(response.context["codes"]) == RECOVERY_CODE_COUNT
    for code in response.context["codes"]:
        assert code in response.content.decode()


def test_a_right_enrolment_code_confirms_the_device() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    device = staff_two_factor.start_enrolment(user)

    _unverified_client(user).post(ENROL_URL, {"code": current_token(device)})

    device.refresh_from_db()
    user.refresh_from_db()
    assert device.confirmed is True
    assert user.two_factor_enrol_until is None
    assert enrolment_open(user) is False


def test_a_right_enrolment_code_writes_the_event_and_the_clocks() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    device = staff_two_factor.start_enrolment(user)
    client = _unverified_client(user)

    client.post(ENROL_URL, {"code": current_token(device)})

    assert SecurityEvent.objects.filter(event=EVENT_ENROLLED, user=user).count() == 1
    assert client.session[SESSION_STAFF_SIGNED_IN_AT]


def test_enrolment_opens_the_admin_once_it_is_done() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    device = staff_two_factor.start_enrolment(user)
    client = _unverified_client(user)

    client.post(ENROL_URL, {"code": current_token(device)})

    assert client.get(reverse("admin:index")).status_code == 200


def test_the_session_cookie_expires_with_the_idle_limit() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    device = staff_two_factor.start_enrolment(user)
    client = _unverified_client(user)

    client.post(ENROL_URL, {"code": current_token(device)})

    assert 0 < client.session.get_expiry_age() <= STAFF_IDLE_SECONDS


def test_an_already_confirmed_account_cannot_re_enrol() -> None:
    user = make_staff()
    staff_two_factor.open_enrolment(user)
    confirmed_device(user)

    response = _unverified_client(user).post(ENROL_URL, {"code": "123456"})

    assert response.status_code == 302
    assert response["Location"] == VERIFY_URL


def test_enrolment_does_not_open_for_a_customer() -> None:
    client = Client()
    client.force_login(UserFactory())

    response = client.post(ENROL_URL, {"code": "123456"})

    assert response.status_code == 404


def test_a_signed_in_unverified_session_carries_no_staff_clock_yet() -> None:
    # The gate's own redirect does not start the clocks: only a proved factor
    # does, which is what keeps the twelve-hour window honest (D103).
    user = make_staff()
    confirmed_device(user)
    client = _unverified_client(user)

    client.get(VERIFY_URL)

    assert SESSION_STAFF_SIGNED_IN_AT not in client.session
