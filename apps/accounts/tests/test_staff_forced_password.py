"""A staff password change that cannot be skipped (D103, Slice 59).

A staff account the owner creates starts with ``must_change_password``, and the
gate lets that account reach the password-change page and nothing else. The
change clears the flag, bumps the session counter so other sessions die, and
keeps the person signed in. The owner's reset and the server command live here
too, because they are the way back in when a phone is lost.
"""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib import admin
from django.contrib.auth.password_validation import validate_password
from django.contrib.messages.storage.session import SessionStorage
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.admin import UserAdmin
from apps.accounts.auth_presentation import PASSWORD_TOO_SHORT_FOR_STAFF_MESSAGE
from apps.accounts.models import User
from apps.accounts.staff_two_factor import (
    ENROL_WINDOW_HOURS,
    EVENT_FORBIDDEN,
    reset_staff_two_factor,
)
from apps.accounts.tests.staff_helpers import (
    PASSWORD,
    SHORT_PASSWORD,
    confirmed_device,
    make_staff,
    verified_client,
)
from apps.core.models import AuditLog, SecurityEvent
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CHANGE_URL = reverse("admin:password_change")
# Deliberately low entropy, like the other test passwords, so gitleaks' secret
# scan does not read it as an API key. It only has to differ from PASSWORD.
NEW_PASSWORD = "kabuli-chana-99"
ADD_URL = reverse("admin:accounts_user_add")


def _client(user: User, *, verified: bool = False) -> Client:
    if verified:
        return verified_client(user)
    client = Client()
    client.force_login(user)
    return client


def _change(client: Client, *, new_password: str = NEW_PASSWORD):
    return client.post(
        CHANGE_URL,
        {
            "old_password": PASSWORD,
            "new_password1": new_password,
            "new_password2": new_password,
        },
    )


def _action_request(actor: User):
    """A request the admin action can use, with a working message storage."""
    request = RequestFactory().post("/admin/accounts/user/")
    request.user = actor
    request.session = {}
    request._messages = SessionStorage(request)
    return request


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------
def test_a_pending_change_sends_every_page_to_the_password_form() -> None:
    staff = make_staff(must_change_password=True)

    response = _client(staff).get(reverse("admin:index"))

    assert response.status_code == 302
    assert response["Location"] == CHANGE_URL


def test_the_password_form_itself_is_allowed() -> None:
    staff = make_staff(must_change_password=True)

    response = _client(staff).get(CHANGE_URL)

    assert response.status_code == 200


def test_the_staff_screens_are_closed_until_the_change() -> None:
    staff = make_staff(must_change_password=True)

    response = _client(staff).get("/staff/")

    assert response.status_code == 302
    assert response["Location"] == CHANGE_URL


def test_the_change_wins_over_the_second_factor(settings) -> None:
    # With the second factor on and no device, the password change still comes
    # first: the owner's first password must not be usable for anything else.
    settings.STAFF_TWO_FACTOR_REQUIRED = True
    staff = make_staff(must_change_password=True)

    response = _client(staff).get(reverse("admin:index"))

    assert response["Location"] == CHANGE_URL


def test_a_customer_is_never_sent_to_the_staff_form() -> None:
    customer = UserFactory(must_change_password=True)

    response = _client(customer).get("/")

    assert response.status_code == 200


def test_a_verified_session_with_a_pending_change_is_sent_to_the_form() -> None:
    staff = make_staff(must_change_password=True)
    client = verified_client(staff)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 302
    assert response["Location"] == CHANGE_URL


# ---------------------------------------------------------------------------
# The change itself
# ---------------------------------------------------------------------------
def test_a_good_change_clears_the_flag() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    response = _change(client)
    staff.refresh_from_db()

    assert response.status_code == 302
    assert staff.must_change_password is False


def test_a_good_change_moves_the_session_counter() -> None:
    staff = make_staff(must_change_password=True)
    before = staff.session_epoch
    client = _client(staff)

    _change(client)
    staff.refresh_from_db()

    assert staff.session_epoch == before + 1


def test_a_good_change_keeps_the_person_signed_in() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    _change(client)

    assert client.get(reverse("admin:index")).status_code == 200


def test_a_good_change_sets_the_new_password() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    _change(client)
    staff.refresh_from_db()

    assert staff.check_password(NEW_PASSWORD) is True
    assert staff.check_password(PASSWORD) is False


def test_a_good_change_opens_the_staff_screens() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    _change(client)

    assert client.get("/staff/orders/").status_code == 200


def test_a_good_change_writes_one_event() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    _change(client)

    assert SecurityEvent.objects.filter(event="staff_password_changed", user=staff).count() == 1


def test_a_good_change_after_a_forced_one_writes_the_forced_event() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    _change(client)

    assert SecurityEvent.objects.filter(event="staff_forced_password_done", user=staff).count() == 1


def test_a_wrong_old_password_changes_nothing() -> None:
    staff = make_staff(must_change_password=True)
    client = _client(staff)

    response = client.post(
        CHANGE_URL,
        {
            "old_password": "not-the-password",
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        },
    )
    staff.refresh_from_db()

    assert response.status_code == 200
    assert staff.must_change_password is True
    assert staff.check_password(PASSWORD) is True


def test_a_second_change_writes_only_the_plain_event() -> None:
    staff = make_staff(must_change_password=False)
    client = _client(staff)

    _change(client)

    assert SecurityEvent.objects.filter(event="staff_password_changed", user=staff).count() == 1


# ---------------------------------------------------------------------------
# The longer staff password
# ---------------------------------------------------------------------------
def test_eleven_characters_are_refused_for_a_staff_account() -> None:
    staff = make_staff()

    with pytest.raises(ValidationError) as caught:
        validate_password("Turnip-2026", user=staff)

    assert str(PASSWORD_TOO_SHORT_FOR_STAFF_MESSAGE) in str(caught.value)


def test_twelve_characters_are_accepted_for_a_staff_account() -> None:
    staff = make_staff()

    validate_password("Turnip-20265", user=staff)


def test_ten_characters_are_still_enough_for_a_customer() -> None:
    customer = UserFactory()

    validate_password(SHORT_PASSWORD + "xy", user=customer)


def test_nine_characters_are_refused_for_a_customer() -> None:
    customer = UserFactory()

    with pytest.raises(ValidationError):
        validate_password("nine-char", user=customer)


# ---------------------------------------------------------------------------
# A staff account the owner creates
# ---------------------------------------------------------------------------
def _superuser() -> User:
    return make_staff(is_superuser=True)


def _add_staff(client: Client, phone: str = "9876500777") -> None:
    response = client.post(
        ADD_URL,
        {
            "phone": phone,
            "password1": "StaffSecret12345",
            "password2": "StaffSecret12345",
            "full_name": "New Staff",
            "role": User.ROLE_MEMBER,
            "is_active": "on",
            "is_staff": "on",
        },
        follow=False,
    )
    assert response.status_code == 302, response.context["adminform"].form.errors


def test_a_new_staff_account_must_change_its_password() -> None:
    client = Client()
    client.force_login(_superuser())
    before = timezone.now()

    _add_staff(client)

    created = User.objects.get(phone="+919876500777")
    assert created.must_change_password is True
    hours = (created.two_factor_enrol_until - before).total_seconds() / 3600
    assert 23.9 < hours <= ENROL_WINDOW_HOURS + 0.01


def test_a_new_customer_account_gets_no_staff_window() -> None:
    client = Client()
    client.force_login(_superuser())

    response = client.post(
        ADD_URL,
        {
            "phone": "9876500778",
            "password1": "CustomerSecret1",
            "password2": "CustomerSecret1",
            "full_name": "New Customer",
            "role": User.ROLE_MEMBER,
            "is_active": "on",
        },
    )

    assert response.status_code == 302
    created = User.objects.get(phone="+919876500778")
    assert created.must_change_password is False
    assert created.two_factor_enrol_until is None


# ---------------------------------------------------------------------------
# The owner's reset action
# ---------------------------------------------------------------------------
def test_the_owner_can_reset_a_staff_member() -> None:
    owner = _superuser()
    staff = make_staff()
    confirmed_device(staff)
    admin_instance = UserAdmin(User, admin.site)
    request = _action_request(owner)

    admin_instance.reset_two_factor(request, User.objects.filter(pk=staff.pk))

    assert TOTPDevice.objects.filter(user=staff).count() == 0
    assert AuditLog.objects.filter(action="STAFF_2FA_RESET", target_id=str(staff.pk)).count() == 1


def test_the_reset_action_tells_the_owner_it_happened() -> None:
    owner = _superuser()
    staff = make_staff()
    admin_instance = UserAdmin(User, admin.site)
    request = _action_request(owner)

    admin_instance.reset_two_factor(request, User.objects.filter(pk=staff.pk))

    assert [str(message) for message in request._messages] == [
        "Reset two-factor authentication for 1 account(s)."
    ]


def test_a_member_cannot_reset_anybody() -> None:
    member = make_staff(role=User.ROLE_MEMBER)
    staff = make_staff()
    device = confirmed_device(staff)
    admin_instance = UserAdmin(User, admin.site)
    request = _action_request(member)

    admin_instance.reset_two_factor(request, User.objects.filter(pk=staff.pk))

    assert TOTPDevice.objects.filter(pk=device.pk).exists()
    assert "Only the owner" in str(next(iter(request._messages)))


def test_a_customer_row_is_skipped_by_the_reset_action() -> None:
    owner = _superuser()
    customer = UserFactory()
    admin_instance = UserAdmin(User, admin.site)
    request = _action_request(owner)

    admin_instance.reset_two_factor(request, User.objects.filter(pk=customer.pk))

    customer.refresh_from_db()
    assert customer.two_factor_enrol_until is None
    assert str(next(iter(request._messages))) == "Reset two-factor authentication for 0 account(s)."


# ---------------------------------------------------------------------------
# The server command
# ---------------------------------------------------------------------------
def test_the_command_resets_a_locked_out_staff_member() -> None:
    staff = make_staff()
    confirmed_device(staff)

    call_command("reset_staff_2fa", staff.phone, stdout=StringIO())

    assert TOTPDevice.objects.filter(user=staff).count() == 0
    staff.refresh_from_db()
    assert staff.two_factor_enrol_until is not None


def test_the_command_takes_its_own_window() -> None:
    staff = make_staff()
    before = timezone.now()

    call_command("reset_staff_2fa", staff.phone, "--hours", "48", stdout=StringIO())

    staff.refresh_from_db()
    assert staff.two_factor_enrol_until - before > timedelta(hours=47, minutes=59)


def test_the_command_refuses_an_unknown_phone() -> None:
    with pytest.raises(CommandError):
        call_command("reset_staff_2fa", "+919999999999", stdout=StringIO())


def test_the_command_refuses_zero_hours() -> None:
    staff = make_staff()

    with pytest.raises(CommandError):
        call_command("reset_staff_2fa", staff.phone, "--hours", "0", stdout=StringIO())


def test_the_command_never_prints_the_phone() -> None:
    staff = make_staff()
    out = StringIO()

    call_command("reset_staff_2fa", staff.phone, stdout=out)

    assert staff.phone not in out.getvalue()
    assert staff.phone.removeprefix("+91") not in out.getvalue()


def test_the_command_names_the_account_by_its_name() -> None:
    staff = make_staff(full_name="Asha Sharma")
    out = StringIO()

    call_command("reset_staff_2fa", staff.phone, stdout=out)

    assert "Asha Sharma" in out.getvalue()


def test_the_command_writes_the_audit_row_and_the_event() -> None:
    staff = make_staff()

    call_command("reset_staff_2fa", staff.phone, stdout=StringIO())

    assert AuditLog.objects.filter(action="STAFF_2FA_RESET", target_id=str(staff.pk)).exists()
    assert SecurityEvent.objects.filter(event="staff_2fa_reset", user=staff).exists()


def test_a_reset_returns_true() -> None:
    staff = make_staff()

    assert reset_staff_two_factor(actor=None, user=staff) is True


def test_a_csv_export_writes_one_event() -> None:
    staff = make_staff()
    client = _client(staff)

    response = client.get(reverse("reports_sales_csv"))

    assert response.status_code == 200
    event = SecurityEvent.objects.get(event="staff_export")
    assert event.user_id == staff.pk


def test_a_forbidden_screen_names_the_capability_only() -> None:
    # The 403 of a staff screen writes one event with the capability's name,
    # never the page or the account (D103).
    member = make_staff(role=User.ROLE_MEMBER)
    client = _client(member)

    response = client.get(reverse("staff_order_list"))

    assert response.status_code == 403
    event = SecurityEvent.objects.get(event=EVENT_FORBIDDEN)
    assert event.user_id == member.pk
    assert event.detail == "VIEW_ORDERS"
