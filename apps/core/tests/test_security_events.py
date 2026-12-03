"""The durable security trail and its read-only admin (D103, Slice 59).

A log line is rotated and lost; these rows are the owner-readable record of a
staff sign-in, a refusal and a change. Nothing personal is stored: ``detail`` is
a short reason or a capability name, and a value that looks like a phone, a code
or an email address is refused instead of stored.
"""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from apps.accounts.models import User
from apps.accounts.tests.staff_helpers import make_staff
from apps.core import security_log
from apps.core.admin import SecurityEventAdmin, may_read_security_events
from apps.core.models import SecurityEvent
from apps.core.security_log import (
    SecurityLogError,
    clean_detail,
    log_security_event,
    record_security_event,
)
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _admin(user: object) -> SecurityEventAdmin:
    request = RequestFactory().get("/admin/")
    request.user = user
    return SecurityEventAdmin(SecurityEvent, admin.site)


# ---------------------------------------------------------------------------
# The row and the line
# ---------------------------------------------------------------------------
def test_one_call_writes_the_line_and_the_row() -> None:
    line = record_security_event("staff_sign_in_ok", user=None, factor="code")

    assert line is not None
    assert line.startswith("event=staff_sign_in_ok")
    assert SecurityEvent.objects.filter(event="staff_sign_in_ok").count() == 1


def test_the_row_keeps_the_id_of_a_user_instance() -> None:
    staff = make_staff()

    record_security_event("staff_sign_in_ok", user=staff)

    assert SecurityEvent.objects.get(event="staff_sign_in_ok").user_id == staff.pk


def test_the_row_keeps_the_id_of_a_user_primary_key() -> None:
    staff = make_staff()

    record_security_event("staff_sign_in_ok", user=staff.pk)

    assert SecurityEvent.objects.get(event="staff_sign_in_ok").user_id == staff.pk


def test_a_missing_user_stores_no_account() -> None:
    record_security_event("staff_session_ended", user="-", reason="idle")

    assert SecurityEvent.objects.get(event="staff_session_ended").user_id is None


def test_an_invalid_event_name_writes_no_row() -> None:
    # In the test run the log helper raises instead of dropping the line, so
    # the suite catches a careless event name at once.
    with pytest.raises(SecurityLogError):
        record_security_event("Not A Name", user=None)

    assert SecurityEvent.objects.count() == 0


def test_a_refused_event_name_writes_no_row_in_production(monkeypatch) -> None:
    # Outside pytest the log helper drops a bad name instead of raising; the
    # row must stay unwritten too, so the two halves never disagree.
    monkeypatch.setattr(security_log, "_in_test_run", lambda: False)

    assert record_security_event("Not A Name", user=None) is None
    assert SecurityEvent.objects.count() == 0


def test_the_plain_line_helper_writes_no_row() -> None:
    # Slice 58's log tests call this directly; it must stay free of rows.
    line = log_security_event("staff_sign_in_ok", user="-")

    assert line is not None
    assert SecurityEvent.objects.count() == 0


def test_one_event_still_holds_no_personal_data() -> None:
    record_security_event("staff_sign_in_failed", user=None, detail="password")

    event = SecurityEvent.objects.get(event="staff_sign_in_failed")

    assert event.detail == "password"
    assert "@" not in event.detail
    assert not any(character.isdigit() for character in event.detail)


# ---------------------------------------------------------------------------
# The short reason
# ---------------------------------------------------------------------------
def test_a_reason_stays_short() -> None:
    assert len(clean_detail("idle")) == 4


def test_a_long_reason_is_cut_at_forty_characters() -> None:
    assert len(clean_detail("a" * 80)) == 40


def test_a_newline_is_replaced_by_a_space() -> None:
    assert clean_detail("one\ntwo") == "one two"


def test_a_carriage_return_is_replaced_by_a_space() -> None:
    assert clean_detail("one\rtwo") == "one two"


def test_a_capability_name_is_kept() -> None:
    assert clean_detail("VIEW_ORDERS") == "VIEW_ORDERS"


def test_a_run_of_six_digits_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        clean_detail("code 123456")


def test_an_email_address_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        clean_detail("asha@example.com")


def test_five_digits_are_not_a_code() -> None:
    assert clean_detail("12345") == "12345"


def test_an_empty_reason_is_empty() -> None:
    assert clean_detail(None) == ""
    assert clean_detail("") == ""


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------
def test_the_row_is_printed_by_its_event_and_time() -> None:
    event = SecurityEvent.objects.create(event="staff_sign_in_ok")

    assert str(event).startswith("staff_sign_in_ok at ")


def test_the_newest_row_is_first() -> None:
    SecurityEvent.objects.create(event="staff_sign_in_failed")
    newest = SecurityEvent.objects.create(event="staff_sign_in_ok")

    assert SecurityEvent.objects.first().pk == newest.pk


def test_a_reason_is_empty_by_default() -> None:
    event = SecurityEvent.objects.create(event="admin_probe")

    assert event.detail == ""


def test_an_event_survives_the_account_being_removed() -> None:
    staff = make_staff()
    record_security_event("staff_forbidden", user=staff)

    staff.delete()

    event = SecurityEvent.objects.get(event="staff_forbidden")
    assert event.user_id is None


def test_the_account_keeps_its_events_in_reverse_name() -> None:
    staff = make_staff()
    record_security_event("staff_sign_in_ok", user=staff)

    assert [event.event for event in staff.security_events.all()] == ["staff_sign_in_ok"]


# ---------------------------------------------------------------------------
# Who may read the trail
# ---------------------------------------------------------------------------
def test_the_owner_may_read_the_trail() -> None:
    assert may_read_security_events(make_staff()) is True


def test_a_superuser_may_read_the_trail() -> None:
    assert may_read_security_events(make_staff(is_superuser=True)) is True


def test_a_member_of_staff_may_not_read_the_trail() -> None:
    assert may_read_security_events(make_staff(role=User.ROLE_MEMBER)) is False


def test_a_customer_may_not_read_the_trail() -> None:
    assert may_read_security_events(UserFactory()) is False


def test_a_missing_request_user_may_not_read_the_trail() -> None:
    assert may_read_security_events(AnonymousUser()) is False
    assert may_read_security_events(None) is False


def test_the_admin_lists_the_trail_read_only() -> None:
    admin_instance = _admin(make_staff())

    assert admin_instance.has_add_permission(RequestFactory().get("/")) is False
    assert admin_instance.has_change_permission(RequestFactory().get("/")) is False
    assert admin_instance.has_delete_permission(RequestFactory().get("/")) is False


def test_the_owner_may_view_the_trail() -> None:
    owner = make_staff()
    request = RequestFactory().get("/admin/")
    request.user = owner

    assert _admin(owner).has_view_permission(request) is True


def test_a_member_of_staff_cannot_view_the_trail() -> None:
    member = make_staff(role=User.ROLE_MEMBER)
    request = RequestFactory().get("/admin/")
    request.user = member

    assert _admin(member).has_view_permission(request) is False


def test_a_member_of_staff_cannot_see_the_module() -> None:
    member = make_staff(role=User.ROLE_MEMBER)
    request = RequestFactory().get("/admin/")
    request.user = member

    assert _admin(member).has_module_permission(request) is False


def test_the_trail_is_registered_in_the_admin() -> None:
    assert admin.site.is_registered(SecurityEvent) is True


def test_the_row_is_indexed_by_its_event_and_date() -> None:
    names = [index.name for index in SecurityEvent._meta.indexes]

    assert "core_security_event_idx" in names


def test_the_reason_column_is_forty_long() -> None:
    field = SecurityEvent._meta.get_field("detail")

    assert field.max_length == 40
