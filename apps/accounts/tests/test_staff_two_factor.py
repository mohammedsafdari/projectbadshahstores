"""The staff second-factor rules, without any page (D103, Slice 59).

Everything here calls ``apps.accounts.staff_two_factor`` directly: the window,
the devices, the ten recovery codes, the reset and the durable events. The
pages themselves are in ``test_staff_enrolment.py`` and
``test_staff_recovery_codes.py``, and the admin login in
``test_staff_login_limits.py``.
"""

from __future__ import annotations

import importlib
from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.utils import timezone
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts import staff_two_factor
from apps.accounts.models import User
from apps.accounts.staff_two_factor import (
    AUDIT_RESET_ACTION,
    ENROL_WINDOW_HOURS,
    EVENT_ENROLLED,
    EVENT_RECOVERY_REGENERATED,
    EVENT_RESET,
    EXISTING_STAFF_WINDOW_HOURS,
    RECOVERY_CODE_COUNT,
    close_enrolment,
    confirm_device,
    confirmed_totp_device,
    create_recovery_codes,
    enrolment_deadline,
    enrolment_open,
    has_confirmed_device,
    is_verified,
    open_enrolment,
    pending_totp_device,
    reset_staff_two_factor,
    start_enrolment,
    two_factor_required,
    use_recovery_code,
    verify_second_factor,
    verify_totp,
)
from apps.accounts.tests.staff_helpers import (
    confirmed_device,
    current_token,
    make_staff,
    pending_device,
)
from apps.core.models import AuditLog, SecurityEvent
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db


class _Checker:
    """A stand-in for ``request.user`` that answers ``is_verified``."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer

    def is_verified(self) -> bool:
        return self.answer


# ---------------------------------------------------------------------------
# The numbers and the switched-off setting
# ---------------------------------------------------------------------------
def test_a_new_account_gets_twenty_four_hours() -> None:
    assert ENROL_WINDOW_HOURS == 24


def test_the_existing_staff_window_is_seventy_two_hours() -> None:
    assert EXISTING_STAFF_WINDOW_HOURS == 72


def test_there_are_ten_recovery_codes() -> None:
    assert RECOVERY_CODE_COUNT == 10


def test_the_second_factor_is_off_in_the_test_run() -> None:
    # Test settings switch it off so the thousands of force_login tests work
    # (D103, decision 10); each page test turns it on again.
    assert two_factor_required() is False


def test_the_second_factor_is_on_when_the_setting_says_so(settings) -> None:
    settings.STAFF_TWO_FACTOR_REQUIRED = True

    assert two_factor_required() is True


def test_a_missing_setting_means_the_second_factor_is_required(settings) -> None:
    del settings.STAFF_TWO_FACTOR_REQUIRED

    assert two_factor_required() is True


# ---------------------------------------------------------------------------
# is_verified on an object that never saw the middleware
# ---------------------------------------------------------------------------
def test_a_plain_object_is_not_verified() -> None:
    assert is_verified(object()) is False


def test_an_object_that_answers_false_is_not_verified() -> None:
    assert is_verified(_Checker(False)) is False


def test_an_object_that_answers_true_is_verified() -> None:
    assert is_verified(_Checker(True)) is True


def test_none_is_not_verified() -> None:
    assert is_verified(None) is False


# ---------------------------------------------------------------------------
# Which device counts
# ---------------------------------------------------------------------------
def test_an_account_with_no_device_has_none() -> None:
    user = make_staff()

    assert confirmed_totp_device(user) is None
    assert has_confirmed_device(user) is False


def test_a_pending_device_is_not_a_confirmed_device() -> None:
    user = make_staff()
    pending_device(user)

    assert confirmed_totp_device(user) is None
    assert has_confirmed_device(user) is False


def test_a_confirmed_device_is_found() -> None:
    user = make_staff()
    device = confirmed_device(user)

    assert confirmed_totp_device(user).pk == device.pk
    assert has_confirmed_device(user) is True


# ---------------------------------------------------------------------------
# The enrolment window
# ---------------------------------------------------------------------------
def test_the_window_is_closed_when_the_column_is_null() -> None:
    user = make_staff()

    assert user.two_factor_enrol_until is None
    assert enrolment_open(user) is False


def test_the_window_is_open_before_its_end() -> None:
    user = make_staff()
    until = open_enrolment(user)

    assert enrolment_open(user, now=until - timedelta(minutes=1)) is True


def test_the_window_is_closed_at_its_exact_end() -> None:
    user = make_staff()
    until = open_enrolment(user)

    assert enrolment_open(user, now=until) is False


def test_the_window_is_closed_after_its_end() -> None:
    user = make_staff()
    user.two_factor_enrol_until = timezone.now() - timedelta(seconds=1)
    user.save(update_fields=["two_factor_enrol_until", "updated_at"])

    assert enrolment_open(user) is False


def test_opening_the_window_moves_updated_at() -> None:
    user = make_staff()
    before = user.updated_at

    open_enrolment(user)
    user.refresh_from_db()

    assert user.updated_at > before


def test_opening_the_window_can_take_another_number_of_hours() -> None:
    user = make_staff()
    before = timezone.now()

    open_enrolment(user, hours=48)
    user.refresh_from_db()

    assert timedelta(hours=47, minutes=59) < user.two_factor_enrol_until - before
    # One second of slack: the deadline is computed a moment after ``before``.
    assert user.two_factor_enrol_until - before <= timedelta(hours=48, seconds=1)


def test_the_deadline_helper_answers_the_same_moment() -> None:
    before = timezone.now()

    deadline = enrolment_deadline(hours=24)

    assert timedelta(hours=23, minutes=59) < deadline - before
    assert deadline - before <= timedelta(hours=24, seconds=1)


def test_closing_the_window_clears_it_and_moves_updated_at() -> None:
    user = make_staff()
    open_enrolment(user)
    before = user.updated_at

    close_enrolment(user)
    user.refresh_from_db()

    assert user.two_factor_enrol_until is None
    assert user.updated_at > before


def test_closing_a_closed_window_saves_nothing() -> None:
    user = make_staff()
    before = user.updated_at

    close_enrolment(user)
    user.refresh_from_db()

    assert user.updated_at == before


# ---------------------------------------------------------------------------
# Enrolment: the pending device and the confirmation
# ---------------------------------------------------------------------------
def test_starting_enrolment_makes_an_unconfirmed_device() -> None:
    user = make_staff()

    device = start_enrolment(user)

    # The library's own default is confirmed=True, so this is the line that
    # keeps a never-enrolled device from opening the admin (D103).
    assert device.confirmed is False
    assert device.user_id == user.pk


def test_starting_enrolment_twice_keeps_one_device() -> None:
    user = make_staff()

    first = start_enrolment(user)
    second = start_enrolment(user)

    assert first.pk == second.pk
    assert TOTPDevice.objects.filter(user=user).count() == 1


def test_the_pending_device_is_the_one_the_page_shows() -> None:
    user = make_staff()
    device = pending_device(user)

    assert pending_totp_device(user).pk == device.pk


def test_a_confirmed_device_is_not_pending() -> None:
    user = make_staff()
    confirmed_device(user)

    assert pending_totp_device(user) is None


def test_a_wrong_code_does_not_confirm_the_device() -> None:
    user = make_staff()
    device = start_enrolment(user)

    assert confirm_device(user, device, "000000") is None
    device.refresh_from_db()
    assert device.confirmed is False


def test_a_right_code_confirms_the_device_and_closes_the_window() -> None:
    user = make_staff()
    open_enrolment(user)
    device = start_enrolment(user)

    codes = confirm_device(user, device, current_token(device))

    device.refresh_from_db()
    user.refresh_from_db()
    assert codes is not None
    assert len(codes) == RECOVERY_CODE_COUNT
    assert device.confirmed is True
    assert user.two_factor_enrol_until is None


def test_confirming_writes_the_ten_recovery_codes() -> None:
    user = make_staff()
    device = start_enrolment(user)

    codes = confirm_device(user, device, current_token(device))

    stored = StaticToken.objects.filter(device__user=user)
    assert set(stored.values_list("token", flat=True)) == set(codes)
    assert stored.count() == RECOVERY_CODE_COUNT


def test_the_recovery_codes_are_all_different() -> None:
    user = make_staff()
    device = start_enrolment(user)

    codes = confirm_device(user, device, current_token(device))

    assert len(set(codes)) == RECOVERY_CODE_COUNT


# ---------------------------------------------------------------------------
# The authenticator code
# ---------------------------------------------------------------------------
def test_a_fresh_code_verifies() -> None:
    user = make_staff()
    device = confirmed_device(user)

    assert verify_totp(user, current_token(device)) is True


def test_a_wrong_code_does_not_verify() -> None:
    user = make_staff()
    confirmed_device(user)

    assert verify_totp(user, "000000") is False


def test_an_unconfirmed_device_cannot_verify() -> None:
    user = make_staff()
    device = pending_device(user)

    assert verify_totp(user, current_token(device)) is False


def test_an_empty_code_does_not_verify() -> None:
    user = make_staff()
    confirmed_device(user)

    assert verify_totp(user, "") is False


# ---------------------------------------------------------------------------
# The recovery codes
# ---------------------------------------------------------------------------
def test_a_recovery_code_works_once() -> None:
    user = make_staff()
    device = start_enrolment(user)
    codes = confirm_device(user, device, current_token(device))

    assert use_recovery_code(user, codes[0]) is True
    assert use_recovery_code(user, codes[0]) is False


def test_a_recovery_code_of_another_account_does_not_work() -> None:
    owner = make_staff()
    stranger = make_staff()
    device = start_enrolment(owner)
    codes = confirm_device(owner, device, current_token(device))

    assert use_recovery_code(stranger, codes[0]) is False


def test_an_empty_recovery_code_does_not_work() -> None:
    user = make_staff()
    device = start_enrolment(user)
    confirm_device(user, device, current_token(device))

    assert use_recovery_code(user, "") is False
    assert use_recovery_code(user, "   ") is False


def test_a_recovery_code_is_trimmed_before_the_lookup() -> None:
    user = make_staff()
    device = start_enrolment(user)
    codes = confirm_device(user, device, current_token(device))

    assert use_recovery_code(user, f"  {codes[1]}  ") is True


def test_generating_codes_again_deletes_the_old_ones() -> None:
    user = make_staff()
    device = start_enrolment(user)
    old_codes = confirm_device(user, device, current_token(device))

    new_codes = create_recovery_codes(user)

    assert set(old_codes).isdisjoint(new_codes)
    assert use_recovery_code(user, old_codes[0]) is False
    assert use_recovery_code(user, new_codes[0]) is True


def test_generating_codes_again_leaves_one_static_device() -> None:
    user = make_staff()
    create_recovery_codes(user)
    create_recovery_codes(user)

    assert StaticDevice.objects.filter(user=user).count() == 1


# ---------------------------------------------------------------------------
# Either factor is enough
# ---------------------------------------------------------------------------
def test_a_recovery_code_opens_the_second_factor() -> None:
    user = make_staff()
    device = start_enrolment(user)
    codes = confirm_device(user, device, current_token(device))

    assert verify_second_factor(user, recovery_code=codes[0]) is True


def test_an_app_code_opens_the_second_factor() -> None:
    user = make_staff()
    device = confirmed_device(user)

    assert verify_second_factor(user, token=current_token(device)) is True


def test_a_recovery_code_is_tried_before_an_app_code() -> None:
    user = make_staff()
    confirmed_device(user)

    # A wrong recovery code is refused even when a good app code is typed too,
    # because the person chose the recovery path.
    assert verify_second_factor(user, token="123456", recovery_code="nope") is False


def test_no_factor_is_no_proof() -> None:
    user = make_staff()
    confirmed_device(user)

    assert verify_second_factor(user) is False


# ---------------------------------------------------------------------------
# The reset
# ---------------------------------------------------------------------------
def test_a_reset_removes_both_kinds_of_device() -> None:
    user = make_staff()
    device = confirmed_device(user)
    create_recovery_codes(user)

    assert reset_staff_two_factor(actor=None, user=user) is True

    assert TOTPDevice.objects.filter(user=user).count() == 0
    assert StaticDevice.objects.filter(user=user).count() == 0
    assert device.pk is not None


def test_a_reset_opens_a_fresh_window() -> None:
    user = make_staff()

    reset_staff_two_factor(actor=None, user=user)
    user.refresh_from_db()

    assert user.two_factor_enrol_until is not None
    assert enrolment_open(user) is True


def test_a_reset_honours_the_hours_it_is_given() -> None:
    user = make_staff()
    before = timezone.now()

    reset_staff_two_factor(actor=None, user=user, hours=48)
    user.refresh_from_db()

    assert user.two_factor_enrol_until - before > timedelta(hours=47, minutes=59)


def test_a_reset_clears_the_forced_password_change() -> None:
    user = make_staff(must_change_password=True)

    reset_staff_two_factor(actor=None, user=user)
    user.refresh_from_db()

    assert user.must_change_password is False


def test_a_reset_moves_the_session_counter() -> None:
    user = make_staff()
    before = user.session_epoch

    reset_staff_two_factor(actor=None, user=user)
    user.refresh_from_db()

    assert user.session_epoch == before + 1


def test_a_reset_writes_one_audit_row() -> None:
    owner = make_staff()
    user = make_staff()
    confirmed_device(user)

    reset_staff_two_factor(actor=owner, user=user)

    row = AuditLog.objects.get(action=AUDIT_RESET_ACTION, target_id=str(user.pk))
    assert row.actor_id == owner.pk
    assert "two_factor_enrol_until" in row.changes
    assert row.note == "devices removed: 1"


def test_a_reset_by_the_command_names_no_actor() -> None:
    user = make_staff()
    confirmed_device(user)

    reset_staff_two_factor(actor=None, user=user)

    row = AuditLog.objects.get(action=AUDIT_RESET_ACTION, target_id=str(user.pk))
    assert row.actor_id is None


def test_a_reset_writes_one_security_event() -> None:
    owner = make_staff()
    user = make_staff()

    reset_staff_two_factor(actor=owner, user=user, hours=24)

    event = SecurityEvent.objects.get(event=EVENT_RESET, user=user)
    assert event.detail == ""
    assert SecurityEvent.objects.filter(event=EVENT_RESET).count() == 1


def test_a_reset_writes_no_secret_into_the_event() -> None:
    user = make_staff()

    reset_staff_two_factor(actor=None, user=user)

    event = SecurityEvent.objects.get(event=EVENT_RESET)
    assert event.detail == ""
    assert len(event.detail) <= 40


# ---------------------------------------------------------------------------
# The names the events and the audit use
# ---------------------------------------------------------------------------
def test_the_event_names_stay_short_and_lower_case() -> None:
    names = [
        staff_two_factor.EVENT_SIGN_IN_OK,
        staff_two_factor.EVENT_SIGN_IN_FAILED,
        staff_two_factor.EVENT_SIGN_IN_LOCKED,
        EVENT_ENROLLED,
        staff_two_factor.EVENT_VERIFIED,
        staff_two_factor.EVENT_FAILED,
        staff_two_factor.EVENT_RECOVERY_USED,
        EVENT_RECOVERY_REGENERATED,
        EVENT_RESET,
        staff_two_factor.EVENT_SESSION_ENDED,
        staff_two_factor.EVENT_FORBIDDEN,
        staff_two_factor.EVENT_PASSWORD_CHANGED,
        staff_two_factor.EVENT_ADMIN_PROBE,
        staff_two_factor.EVENT_EXPORT,
        staff_two_factor.EVENT_COST_UPLOAD,
    ]

    for name in names:
        assert name.islower()
        assert len(name) <= 48
        assert " " not in name


def test_the_audit_action_fits_the_column() -> None:
    assert len(AUDIT_RESET_ACTION) <= 40


# ---------------------------------------------------------------------------
# The migration's 72-hour data step
# ---------------------------------------------------------------------------
def _data_step():
    """The accounts migration that adds the two staff fields (by file name)."""
    return importlib.import_module(
        "apps.accounts.migrations.0013_user_must_change_password_and_more"
    )


def test_the_data_step_gives_existing_staff_a_window() -> None:
    staff = UserFactory(is_staff=True, role=User.ROLE_OWNER)
    before = timezone.now()

    _data_step().open_existing_staff_window(django_apps, None)
    staff.refresh_from_db()

    assert staff.two_factor_enrol_until is not None
    hours = (staff.two_factor_enrol_until - before).total_seconds() / 3600
    assert 71.9 < hours <= 72.01


def test_the_data_step_leaves_customers_alone() -> None:
    customer = UserFactory()

    _data_step().open_existing_staff_window(django_apps, None)
    customer.refresh_from_db()

    assert customer.two_factor_enrol_until is None


def test_the_data_step_reverse_closes_every_window() -> None:
    staff = UserFactory(is_staff=True, role=User.ROLE_OWNER)
    open_enrolment(staff)

    _data_step().close_every_window(django_apps, None)
    staff.refresh_from_db()

    assert staff.two_factor_enrol_until is None
