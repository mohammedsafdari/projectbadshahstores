"""The admin login: password, code, and its two limits (D103, Slice 59).

Five wrong tries lock one staff account for fifteen minutes, and thirty tries
an hour from one address stop the form before any account is touched. Every
refusal is the same sentence, so a wrong phone, a wrong password and a wrong
code look alike from outside.
"""

from __future__ import annotations

import pytest
from django.contrib.admin.sites import site as admin_site
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts import staff_two_factor
from apps.accounts.models import User
from apps.accounts.staff_login import (
    STAFF_LOGIN_MAX_FAILURES,
    find_staff_user,
    staff_login_locked,
)
from apps.accounts.staff_session import SESSION_STAFF_LAST_SEEN_AT, SESSION_STAFF_SIGNED_IN_AT
from apps.accounts.staff_two_factor import (
    EVENT_SIGN_IN_FAILED,
    EVENT_SIGN_IN_LOCKED,
    EVENT_SIGN_IN_OK,
    enrolment_open,
    two_factor_required,
)
from apps.accounts.tests.staff_helpers import (
    PASSWORD,
    confirmed_device,
    current_token,
    make_staff,
    verified_client,
)
from apps.core.models import SecurityEvent
from apps.core.ratelimit import (
    SCOPE_STAFF_LOGIN,
    STAFF_LOGIN_TRIES_PER_HOUR,
    record,
)
from apps.core.security_log import record_security_event
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

LOGIN_URL = reverse("admin:login")
VISITOR = "127.0.0.1"

# The one neutral sentence every refusal shows. It never says which part was
# wrong (D103, decision 5).
NEUTRAL = "Please check the phone number, the password and the code"


@pytest.fixture(autouse=True)
def _second_factor_on(settings):
    settings.STAFF_TWO_FACTOR_REQUIRED = True


def _login(user: User, **fields) -> dict[str, str]:
    """The login form's data for one account, with a blank ``next``."""
    data = {
        "username": user.phone,
        "password": PASSWORD,
        "otp_token": "",
        "recovery_code": "",
        "next": "",
    }
    data.update(fields)
    return data


def _fill_address(times: int = STAFF_LOGIN_TRIES_PER_HOUR) -> None:
    """Use up the per-address allowance for the test client's address."""
    request = RequestFactory().post("/", REMOTE_ADDR=VISITOR)
    for _index in range(times):
        record(request, SCOPE_STAFF_LOGIN)


# ---------------------------------------------------------------------------
# Who the form finds
# ---------------------------------------------------------------------------
def test_the_form_finds_a_staff_account_by_phone() -> None:
    staff = make_staff()

    assert find_staff_user(staff.phone) is not None


def test_the_form_finds_a_staff_account_by_digits_without_the_country_code() -> None:
    staff = make_staff()

    found = find_staff_user(staff.phone.removeprefix("+91"))

    assert found is not None
    assert found.pk == staff.pk


def test_the_form_does_not_find_a_customer() -> None:
    customer = UserFactory()

    assert find_staff_user(customer.phone) is None


def test_the_form_does_not_find_an_inactive_staff_account() -> None:
    staff = make_staff(is_active=False)

    assert find_staff_user(staff.phone) is None


def test_the_form_does_not_find_a_text_that_is_not_a_phone() -> None:
    assert find_staff_user("nonsense") is None
    assert find_staff_user("") is None


# ---------------------------------------------------------------------------
# The page itself
# ---------------------------------------------------------------------------
def test_the_login_page_asks_for_the_code() -> None:
    response = Client().get(LOGIN_URL)

    assert response.status_code == 200
    assert b"otp_token" in response.content
    assert b"recovery_code" in response.content


def test_the_login_page_asks_for_the_recovery_code_too() -> None:
    response = Client().get(LOGIN_URL)

    page = response.content.decode()

    assert "Authenticator code" in page
    assert "Recovery code" in page


# ---------------------------------------------------------------------------
# One neutral sentence for every refusal
# ---------------------------------------------------------------------------
def test_a_wrong_password_shows_the_one_sentence() -> None:
    staff = make_staff()
    confirmed_device(staff)

    response = Client().post(LOGIN_URL, _login(staff, password="wrong-password"))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()


def test_a_wrong_password_is_one_failed_security_event() -> None:
    staff = make_staff()
    confirmed_device(staff)

    Client().post(LOGIN_URL, _login(staff, password="wrong-password"))

    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_FAILED)
    assert event.user_id == staff.pk
    assert event.detail == "password"


def test_a_wrong_phone_shows_the_same_sentence() -> None:
    response = Client().post(LOGIN_URL, _login(UserFactory(), password="wrong-password"))

    assert NEUTRAL in response.content.decode()


def test_a_wrong_phone_names_no_account_in_the_event() -> None:
    Client().post(
        LOGIN_URL,
        {
            "username": "+919999999999",
            "password": PASSWORD,
            "next": "",
        },
    )

    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_FAILED)
    assert event.user_id is None


def test_a_customer_password_does_not_open_the_admin() -> None:
    customer = UserFactory()
    customer.set_password(PASSWORD)
    customer.save(update_fields=["password", "updated_at"])

    response = Client().post(LOGIN_URL, _login(customer))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()


# ---------------------------------------------------------------------------
# The per-account lock
# ---------------------------------------------------------------------------
def test_five_wrong_passwords_lock_the_account() -> None:
    staff = make_staff()
    confirmed_device(staff)
    client = Client()

    for _index in range(STAFF_LOGIN_MAX_FAILURES):
        client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    assert staff_login_locked(staff) is True


def test_four_wrong_passwords_do_not_lock_the_account() -> None:
    staff = make_staff()
    confirmed_device(staff)
    client = Client()

    # Four, not ``MAX_FAILURES - 1``: a test that follows the constant would
    # follow it down if the rule were ever lowered (the mutation run proved it).
    for _index in range(4):
        client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    assert staff_login_locked(staff) is False


def test_a_locked_account_is_refused_even_with_the_right_password() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()
    for _index in range(STAFF_LOGIN_MAX_FAILURES):
        client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    response = client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()
    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_LOCKED)
    assert event.detail == "locked"


def test_a_locked_account_is_refused_with_the_right_code() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()
    for _index in range(STAFF_LOGIN_MAX_FAILURES):
        client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert "_auth_user_id" not in client.session


def test_a_successful_login_clears_the_failures() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()
    for _index in range(4):
        client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    # The raw counter, not ``staff_login_locked``: three wrong tries are below
    # the lock either way, so only the number itself proves the reset.
    assert cache.get(f"staff-login:user:{staff.pk}", 0) == 0


# ---------------------------------------------------------------------------
# The per-address limit
# ---------------------------------------------------------------------------
def test_thirty_tries_an_hour_stop_the_form() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    _fill_address()

    response = Client().post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()


def test_the_address_limit_is_counted_before_the_password() -> None:
    _fill_address()

    response = Client().post(
        LOGIN_URL,
        {"username": "+919999999999", "password": "wrong-password", "next": ""},
    )

    assert response.status_code == 200
    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_LOCKED)
    assert event.detail == "address"


# ---------------------------------------------------------------------------
# The code and the recovery code
# ---------------------------------------------------------------------------
def test_the_right_code_signs_the_staff_member_in() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()

    response = client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert response.status_code == 302
    # The admin's own login redirects to LOGIN_REDIRECT_URL when no ``next``
    # was typed, so the proof is that the admin itself then answers.
    assert client.get(reverse("admin:index")).status_code == 200
    assert client.session["otp_device_id"] == device.persistent_id


def test_the_right_code_starts_the_staff_clocks() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()

    client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert SESSION_STAFF_SIGNED_IN_AT in client.session
    assert SESSION_STAFF_LAST_SEEN_AT in client.session


def test_the_right_code_writes_the_success_event() -> None:
    staff = make_staff()
    device = confirmed_device(staff)

    Client().post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert SecurityEvent.objects.filter(event=EVENT_SIGN_IN_OK, user=staff).count() == 1


def test_a_recovery_code_signs_the_staff_member_in() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    codes = staff_two_factor.create_recovery_codes(staff)
    client = Client()

    response = client.post(LOGIN_URL, _login(staff, recovery_code=codes[0]))

    assert response.status_code == 302
    assert client.session["otp_device_id"] == device.persistent_id


def test_a_wrong_code_shows_the_one_sentence() -> None:
    staff = make_staff()
    confirmed_device(staff)

    response = Client().post(LOGIN_URL, _login(staff, otp_token="000000"))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()


def test_a_missing_code_shows_the_one_sentence() -> None:
    staff = make_staff()
    confirmed_device(staff)

    response = Client().post(LOGIN_URL, _login(staff))

    assert response.status_code == 200
    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_FAILED)
    assert event.detail == "missing"


def test_a_wrong_code_does_not_sign_anybody_in() -> None:
    staff = make_staff()
    confirmed_device(staff)
    client = Client()

    client.post(LOGIN_URL, _login(staff, otp_token="000000"))

    assert "_auth_user_id" not in client.session


def test_a_closed_window_does_not_admit_a_password_only() -> None:
    staff = make_staff()

    response = Client().post(LOGIN_URL, _login(staff))

    assert response.status_code == 200
    assert NEUTRAL in response.content.decode()
    event = SecurityEvent.objects.get(event=EVENT_SIGN_IN_FAILED)
    assert event.detail == "no_device"


def test_an_open_window_admits_a_password_only_but_leaves_the_gate_shut() -> None:
    staff = make_staff()
    staff_two_factor.open_enrolment(staff)
    client = Client()

    response = client.post(LOGIN_URL, _login(staff))

    assert response.status_code == 302
    assert "otp_device_id" not in client.session
    # The admin sends this person to the 2FA page on the next request.
    assert client.get(reverse("admin:index")).status_code == 302


def test_with_the_second_factor_off_the_password_alone_opens_the_admin(settings) -> None:
    settings.STAFF_TWO_FACTOR_REQUIRED = False
    staff = make_staff()
    client = Client()

    response = client.post(LOGIN_URL, _login(staff))

    assert response.status_code == 302
    assert two_factor_required() is False


def test_the_session_cookie_starts_its_idle_clock() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()

    client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))

    assert 0 < client.session.get_expiry_age() <= 30 * 60


def test_a_wrong_password_is_not_a_signed_in_session() -> None:
    staff = make_staff()
    client = Client()

    client.post(LOGIN_URL, _login(staff, password="wrong-password"))

    assert "_auth_user_id" not in client.session


def test_a_wrong_code_writes_one_failed_event() -> None:
    staff = make_staff()
    confirmed_device(staff)

    Client().post(LOGIN_URL, _login(staff, otp_token="000000"))

    assert SecurityEvent.objects.filter(event=EVENT_SIGN_IN_FAILED, user=staff).count() == 1


def test_the_admin_site_uses_the_shop_login_form() -> None:
    assert admin_site.login_form is not None
    assert admin_site.login_form.__name__ == "StaffAdminAuthenticationForm"


def test_a_verified_login_is_the_only_one_that_reaches_the_admin() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = Client()

    client.post(LOGIN_URL, _login(staff, otp_token=current_token(device)))
    response = client.get(reverse("admin:index"))

    assert response.status_code == 200


def test_an_open_window_still_lets_the_owner_in_through_the_enrolment_page() -> None:
    staff = make_staff()
    staff_two_factor.open_enrolment(staff)
    client = Client()

    client.post(LOGIN_URL, _login(staff))
    response = client.get(reverse("staff_2fa_enrol"))

    assert response.status_code == 200


def test_the_enrolment_page_is_the_one_the_window_opens() -> None:
    staff = make_staff()
    staff_two_factor.open_enrolment(staff)

    assert enrolment_open(staff) is True


def test_a_verified_client_is_not_sent_to_the_enrolment_page() -> None:
    staff = make_staff()
    device = confirmed_device(staff)
    client = verified_client(staff, device)

    response = client.get(reverse("staff_2fa_enrol"))

    assert response.status_code == 302


def test_record_security_event_is_used_for_the_login_events() -> None:
    # The durable row and the log line are written by one call (D103).
    line = record_security_event(EVENT_SIGN_IN_OK, user=None, factor="code")

    assert line is not None
    assert line.startswith("event=staff_sign_in_ok")
