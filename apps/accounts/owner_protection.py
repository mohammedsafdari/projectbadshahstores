"""Owner protection and the one path that changes a staff member's rights (D104).

A shop with one owner has a single point of failure: a mistyped click that
demotes them, deactivates them or removes their staff flag locks everybody out
of the admin for good. This module refuses the last owner's own removal, on
every path that can do it (the admin's save, a capability change, a service
call), writes ``owner_protection_refused`` and raises.

It also owns ``change_staff_rights``: the one function that changes a role,
``is_staff``, ``is_active`` or a capability. It is owner-only, writes one audit
row, bumps ``session_epoch`` so the person's open session stops working on its
next request, and writes ``staff_rights_changed``.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.db.models import Q, QuerySet

from apps.accounts.account_security import bump_session_epoch
from apps.accounts.capabilities import ROLE_OWNER
from apps.accounts.models import User
from apps.core.audit import record_change
from apps.core.security_log import record_security_event

# The two event names of this module (D104).
EVENT_OWNER_PROTECTION_REFUSED = "owner_protection_refused"
EVENT_STAFF_RIGHTS_CHANGED = "staff_rights_changed"

# The audit action of a rights change.
STAFF_RIGHTS_AUDIT = "STAFF_RIGHTS_CHANGED"

# The fields this module may change. A dict of attr -> column name would hide
# Django's own choices, so a tuple is enough.
RIGHTS_FIELDS: tuple[str, ...] = ("role", "is_staff", "is_active")


class OwnerProtectionError(ValueError):
    """The last active owner cannot be removed or locked out.

    ``reason`` is the short code the security event stores, so the trail says
    which change was refused without naming a person.
    """

    def __init__(self, message: str, *, reason: str = "last_owner") -> None:
        super().__init__(message)
        self.reason = reason


class StaffRightsError(ValueError):
    """This person may not change another staff member's rights."""


def active_owners() -> QuerySet[User]:
    """Every account that still counts as an owner right now.

    ``Q(...) | Q(...)`` is an OR; ``is_superuser`` counts as an owner because
    that is how Django's admin decides everything, and a superuser without the
    OWNER role would otherwise be an owner nobody could protect.
    """
    return User.objects.filter(is_active=True, is_staff=True).filter(
        Q(is_superuser=True) | Q(role=ROLE_OWNER)
    )


def is_last_owner(user: User) -> bool:
    """True when this account is the only active owner left."""
    if not (user.is_superuser or user.role == ROLE_OWNER):
        return False
    return active_owners().exclude(pk=user.pk).count() == 0


def _refuse(actor: User | None, user: User, reason: str) -> None:
    """Raise the refusal. The caller records the event after its transaction."""
    raise OwnerProtectionError(
        "The last owner cannot be deactivated, demoted or have staff access removed.",
        reason=reason,
    )


def record_refusal(actor: User | None, user: User, reason: str) -> None:
    """Write ``owner_protection_refused`` once, outside the refused change.

    It must run after the refused transaction has rolled back, or the event
    would disappear with it.
    """
    record_security_event(
        EVENT_OWNER_PROTECTION_REFUSED,
        user=actor if isinstance(actor, User) else user,
        # A short code, never a name or a phone: the event rule of D102.
        detail=reason,
        target=str(user.pk),
    )


def guard_last_owner(
    user: User,
    *,
    actor: User | None,
    deactivating: bool = False,
    demoting: bool = False,
    unstaffing: bool = False,
) -> None:
    """Refuse a change that would leave the shop with no owner (D104).

    Each flag names the change that is about to happen, so the caller reads like
    the screen it guards. A change that leaves another active owner alone is
    allowed, even when the account itself is an owner.
    """
    if not is_last_owner(user):
        return
    if deactivating:
        _refuse(actor, user, "deactivate")
    if demoting:
        _refuse(actor, user, "demote")
    if unstaffing:
        _refuse(actor, user, "unstaff")


def guard_owner_device_reset(*, actor: User | None, user: User) -> None:
    """Refuse an owner's own device reset when it would lock them out (D104).

    Only the last owner resetting *themselves* is refused: somebody else can
    always reset them, and an owner with a colleague is never stuck.
    """
    if actor is not None and actor.pk == user.pk and is_last_owner(user):
        _refuse(actor, user, "self_reset")


def require_owner(actor: object) -> User:
    """Only an active owner (or superuser) may change staff rights."""
    if not isinstance(actor, User):
        raise StaffRightsError("Only the owner can change staff rights.")
    if not actor.is_active or not actor.is_staff:
        raise StaffRightsError("Only the owner can change staff rights.")
    if not (actor.is_superuser or actor.role == ROLE_OWNER):
        raise StaffRightsError("Only the owner can change staff rights.")
    return actor


def change_staff_rights(
    actor: object,
    user: User,
    *,
    role: str | None = None,
    is_staff: bool | None = None,
    is_active: bool | None = None,
    note: str = "",
) -> bool:
    """Change one staff member's role or flags; return True when anything moved.

    Only the owner may call it. The last owner is protected, the audit row is
    written in the same transaction, and the person's sessions end because
    ``session_epoch`` is part of the session hash (D102). An unchanged submit
    writes nothing at all.
    """
    editor = require_owner(actor)
    try:
        return _change_locked(
            editor, user, role=role, is_staff=is_staff, is_active=is_active, note=note
        )
    except OwnerProtectionError as error:
        # The refusal rolled its own transaction back; record it now, then let
        # the caller turn it into a 403 (D104).
        record_refusal(editor, user, error.reason)
        raise


def _change_locked(
    editor: User,
    user: User,
    *,
    role: str | None,
    is_staff: bool | None,
    is_active: bool | None,
    note: str,
) -> bool:
    """The locked half of ``change_staff_rights`` (D104)."""
    with transaction.atomic():
        # Lock the person being edited, so two owner tabs cannot interleave.
        locked = User.objects.select_for_update().get(pk=user.pk)

        # ``dict[str, Any]`` is written out because the three values have three
        # different types (str, bool, bool) and mypy would widen them to object.
        old: dict[str, Any] = {
            "role": locked.role,
            "is_staff": locked.is_staff,
            "is_active": locked.is_active,
        }
        new: dict[str, Any] = dict(old)
        if role is not None:
            # ROLE_CHOICES is a list of (value, label) pairs, so the values are
            # read out of it first; ``in`` on the pairs would never match.
            if role not in {value for value, _label in User.ROLE_CHOICES}:
                raise StaffRightsError("Unknown role.")
            new["role"] = role
        if is_staff is not None:
            new["is_staff"] = bool(is_staff)
        if is_active is not None:
            new["is_active"] = bool(is_active)

        if new == old:
            return False

        guard_last_owner(
            locked,
            actor=editor,
            deactivating=old["is_active"] and not new["is_active"],
            demoting=old["role"] == ROLE_OWNER and new["role"] != ROLE_OWNER,
            unstaffing=old["is_staff"] and not new["is_staff"],
        )

        locked.role = new["role"]
        locked.is_staff = new["is_staff"]
        locked.is_active = new["is_active"]
        locked.save(update_fields=[*RIGHTS_FIELDS, "updated_at"])

        # ``bump_session_epoch`` is a queryset update, so the row in memory is
        # refreshed by that function itself.
        bump_session_epoch(locked)

        record_change(
            actor=editor,
            action=STAFF_RIGHTS_AUDIT,
            target=locked,
            old=old,
            new=new,
            note=note or "Staff rights (owner)",
        )
        record_security_event(
            EVENT_STAFF_RIGHTS_CHANGED,
            user=locked,
            detail=",".join(sorted(field for field in RIGHTS_FIELDS if old[field] != new[field]))[
                :40
            ],
            actor=str(editor.pk),
        )
    return True
