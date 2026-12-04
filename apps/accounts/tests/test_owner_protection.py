"""Owner protection and the one path that changes staff rights (D104).

The shop may be run by one person, so the last active owner must never lose
their own access by a click. These tests try every path: the service, the admin
change form and the admin's "reset two-factor" action.
"""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.admin import UserAdmin
from apps.accounts.models import User
from apps.accounts.owner_protection import (
    EVENT_OWNER_PROTECTION_REFUSED,
    EVENT_STAFF_RIGHTS_CHANGED,
    STAFF_RIGHTS_AUDIT,
    OwnerProtectionError,
    StaffRightsError,
    active_owners,
    change_staff_rights,
    guard_last_owner,
    guard_owner_device_reset,
    is_last_owner,
)
from apps.accounts.tests.staff_helpers import make_staff
from apps.core.models import AuditLog, SecurityEvent

pytestmark = pytest.mark.django_db


def _owner(**fields) -> User:
    """One saved active owner account."""
    return make_staff(role=User.ROLE_OWNER, **fields)


def _staff(role: str = User.ROLE_PACKER) -> User:
    """One saved staff account that is not an owner."""
    return make_staff(role=role)


# ---------------------------------------------------------------------------
# Who is the last owner
# ---------------------------------------------------------------------------
def test_a_single_owner_is_the_last_owner() -> None:
    owner = _owner()

    assert is_last_owner(owner) is True


def test_a_second_owner_means_nobody_is_the_last() -> None:
    first = _owner()
    second = _owner()

    assert is_last_owner(first) is False
    assert is_last_owner(second) is False


def test_a_superuser_counts_as_an_owner() -> None:
    superuser = make_staff(role=User.ROLE_MEMBER, is_superuser=True)
    _owner()

    # ``active_owners`` counts both, so the owner role and the superuser flag
    # protect the same shop (D104).
    assert active_owners().count() == 2
    assert is_last_owner(superuser) is False


def test_a_packer_is_never_an_owner() -> None:
    assert is_last_owner(_staff(User.ROLE_PACKER)) is False


def test_an_inactive_owner_does_not_count() -> None:
    owner = _owner()
    other = _owner()
    other.is_active = False
    other.save(update_fields=["is_active", "updated_at"])

    assert is_last_owner(owner) is True


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------
def test_the_last_owner_cannot_be_deactivated() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        change_staff_rights(owner, owner, is_active=False)

    owner.refresh_from_db()
    assert owner.is_active is True


def test_the_last_owner_cannot_be_demoted() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        change_staff_rights(owner, owner, role=User.ROLE_MANAGER)

    owner.refresh_from_db()
    assert owner.role == User.ROLE_OWNER


def test_the_last_owner_cannot_lose_staff_access() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        change_staff_rights(owner, owner, is_staff=False)

    owner.refresh_from_db()
    assert owner.is_staff is True


def test_the_refusal_writes_one_event() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        change_staff_rights(owner, owner, is_active=False)

    events = SecurityEvent.objects.filter(event=EVENT_OWNER_PROTECTION_REFUSED)
    assert events.count() == 1


def test_the_refusal_keeps_the_reason_short_and_free_of_personal_data() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        change_staff_rights(owner, owner, is_active=False)

    event = SecurityEvent.objects.get(event=EVENT_OWNER_PROTECTION_REFUSED)
    assert event.detail == "deactivate"
    assert "@" not in event.detail


def test_a_second_owner_can_be_demoted() -> None:
    actor = _owner()
    target = _owner()

    assert change_staff_rights(actor, target, role=User.ROLE_MANAGER) is True

    target.refresh_from_db()
    assert target.role == User.ROLE_MANAGER


def test_a_second_owner_can_be_deactivated() -> None:
    actor = _owner()
    target = _owner()

    assert change_staff_rights(actor, target, is_active=False) is True


def test_a_packer_can_be_deactivated() -> None:
    actor = _owner()
    target = _staff(User.ROLE_PACKER)

    assert change_staff_rights(actor, target, is_active=False) is True


def test_the_guard_helper_refuses_each_change_by_name() -> None:
    owner = _owner()

    for flags in ({"deactivating": True}, {"demoting": True}, {"unstaffing": True}):
        with pytest.raises(OwnerProtectionError):
            guard_last_owner(owner, actor=owner, **flags)


# ---------------------------------------------------------------------------
# Who may change rights
# ---------------------------------------------------------------------------
def test_a_non_owner_cannot_change_rights() -> None:
    manager = _staff(User.ROLE_MANAGER)
    target = _staff(User.ROLE_PACKER)

    with pytest.raises(StaffRightsError):
        change_staff_rights(manager, target, is_active=False)


def test_an_anonymous_actor_cannot_change_rights() -> None:
    target = _staff(User.ROLE_PACKER)

    with pytest.raises(StaffRightsError):
        change_staff_rights(None, target, is_active=False)


def test_an_unknown_role_is_refused() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)

    with pytest.raises(StaffRightsError):
        change_staff_rights(owner, target, role="SUPERVISOR")


# ---------------------------------------------------------------------------
# What a change leaves behind
# ---------------------------------------------------------------------------
def test_a_rights_change_bumps_the_session_counter() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)
    before = target.session_epoch

    change_staff_rights(owner, target, role=User.ROLE_DELIVERY)
    target.refresh_from_db()

    assert target.session_epoch == before + 1


def test_a_rights_change_moves_updated_at() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)
    before = target.updated_at

    change_staff_rights(owner, target, role=User.ROLE_DELIVERY)
    target.refresh_from_db()

    assert target.updated_at > before


def test_a_rights_change_writes_one_audit_row() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)

    change_staff_rights(owner, target, role=User.ROLE_DELIVERY)

    rows = AuditLog.objects.filter(action=STAFF_RIGHTS_AUDIT)
    assert rows.count() == 1
    assert rows.get().actor_id == owner.pk
    assert rows.get().target_id == str(target.pk)


def test_a_rights_change_writes_one_event() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)

    change_staff_rights(owner, target, is_active=False)

    event = SecurityEvent.objects.get(event=EVENT_STAFF_RIGHTS_CHANGED, user=target)
    assert event.detail == "is_active"


def test_an_unchanged_call_writes_nothing() -> None:
    owner = _owner()
    target = _staff(User.ROLE_PACKER)

    assert change_staff_rights(owner, target, role=User.ROLE_PACKER) is False
    assert AuditLog.objects.filter(action=STAFF_RIGHTS_AUDIT).count() == 0
    assert SecurityEvent.objects.filter(event=EVENT_STAFF_RIGHTS_CHANGED).count() == 0


def test_a_deactivated_staff_member_loses_their_open_session() -> None:
    owner = _owner()
    packer = _staff(User.ROLE_PACKER)
    client = Client()
    client.force_login(packer)

    assert client.get(reverse("staff_order_list")).status_code == 200

    change_staff_rights(owner, packer, is_active=False)

    # The session hash carries the counter, so Django flushes the session and
    # the next request is a login redirect (D102, D104).
    response = client.get(reverse("staff_order_list"))
    assert response.status_code == 302
    assert "login" in response["Location"]


# ---------------------------------------------------------------------------
# The admin paths
# ---------------------------------------------------------------------------
def test_the_admin_refuses_the_last_owner_deactivating_themselves() -> None:
    owner = _owner()
    client = Client()
    client.force_login(owner)

    response = client.post(
        reverse("admin:accounts_user_change", args=[owner.pk]),
        {
            "phone": owner.phone,
            "full_name": owner.full_name,
            "email": owner.email or "",
            "role": User.ROLE_OWNER,
            "is_staff": "on",
            "must_change_password": "",
        },
    )

    assert response.status_code == 403
    owner.refresh_from_db()
    assert owner.is_active is True
    assert SecurityEvent.objects.filter(event=EVENT_OWNER_PROTECTION_REFUSED).count() == 1


def test_the_admin_reset_refuses_the_last_owner_resetting_themselves() -> None:
    owner = _owner()
    request = RequestFactory().post("/admin/accounts/user/")
    request.user = owner
    # The messages framework needs a session and a storage; a plain dict is
    # enough for SessionStorage, and FallbackStorage is what the admin uses.
    request.session = {}  # type: ignore[attr-defined]
    request._messages = FallbackStorage(request)  # type: ignore[attr-defined]

    UserAdmin(User, admin.site).reset_two_factor(
        request,
        User.objects.filter(pk=owner.pk),
    )

    owner.refresh_from_db()
    assert owner.two_factor_enrol_until is None
    assert (
        SecurityEvent.objects.filter(
            event=EVENT_OWNER_PROTECTION_REFUSED, detail="self_reset"
        ).count()
        == 1
    )


def test_an_owner_with_a_colleague_may_reset_their_own_devices() -> None:
    owner = _owner()
    _owner()

    # No exception: a second owner means no lock-out.
    guard_owner_device_reset(actor=owner, user=owner)


def test_the_last_owner_may_not_reset_their_own_devices() -> None:
    owner = _owner()

    with pytest.raises(OwnerProtectionError):
        guard_owner_device_reset(actor=owner, user=owner)
