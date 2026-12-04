"""The staff rights matrix: what each role may do, written down (D104).

The table below is deliberately hard-coded. A new ``Capability`` that nobody
adds a row for here fails this test, which is the whole point: the code and the
document (``docs/security_audit.md``, section "Staff rights") must agree.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.accounts.capabilities import (
    DEFAULTS,
    ROLE_DELIVERY,
    ROLE_MANAGER,
    ROLE_MEMBER,
    ROLE_OWNER,
    ROLE_PACKER,
    Capability,
    default_allowed,
    has_capability,
)
from apps.accounts.models import RoleCapability, User
from apps.accounts.tests.staff_helpers import make_staff
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# The expected default of every capability. OWNER and MANAGER hold every one;
# the packer keeps the three screens a packer presses; delivery keeps the cash
# screen; a member keeps nothing (D104).
EXPECTED_DEFAULTS: dict[str, frozenset[str]] = {
    Capability.VIEW_ORDERS: frozenset({ROLE_OWNER, ROLE_MANAGER, ROLE_PACKER}),
    Capability.START_PACKING: frozenset({ROLE_OWNER, ROLE_MANAGER, ROLE_PACKER}),
    Capability.SEND_OUT: frozenset({ROLE_OWNER, ROLE_MANAGER, ROLE_PACKER}),
    Capability.DELIVER_COD: frozenset({ROLE_OWNER, ROLE_MANAGER, ROLE_DELIVERY}),
    Capability.STAFF_CANCEL: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.RECORD_CREDIT_PAYMENT: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.VIEW_CREDIT_DUES: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.STOCK_WRITE: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.AUDIT_READ: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.EXPORT_CSV: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.VIEW_PAYMENTS: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.REFUND_PAYMENTS: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.VIEW_INVOICES: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.MANAGE_PROMOTIONS: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.VIEW_REPORTS: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.MANAGE_COST_PRICES: frozenset({ROLE_OWNER, ROLE_MANAGER}),
    Capability.APPROVE_SENSITIVE: frozenset({ROLE_OWNER, ROLE_MANAGER}),
}

ROLES = (ROLE_OWNER, ROLE_MANAGER, ROLE_PACKER, ROLE_DELIVERY, ROLE_MEMBER)


def _document() -> str:
    """The whole security audit text, read from the repository."""
    root = Path(__file__).resolve().parents[3]
    return (root / "docs" / "security_audit.md").read_text(encoding="utf-8")


def _staff_rights_section() -> str:
    """The text after the "Staff rights" heading, up to the next top heading."""
    text = _document()
    marker = text.lower().find("staff rights")
    assert marker != -1, "docs/security_audit.md has no 'Staff rights' section"
    rest = text[marker:]
    # Stop at the next heading of the same weight, so a capability named in a
    # later section cannot make this test pass by accident.
    for heading in ("\n## ", "\n### "):
        end = rest.find(heading)
        if end != -1:
            rest = rest[:end]
    return rest


# ---------------------------------------------------------------------------
# The table itself
# ---------------------------------------------------------------------------
def test_every_capability_has_a_row_in_the_expected_table() -> None:
    assert set(EXPECTED_DEFAULTS) == set(Capability.values)


def test_every_capability_has_a_default_for_every_role() -> None:
    for capability in Capability.values:
        for role in ROLES:
            # ``default_allowed`` must answer for every pair, never raise.
            assert isinstance(default_allowed(role, capability), bool)


def test_the_owner_defaults_to_every_capability() -> None:
    assert DEFAULTS[ROLE_OWNER] == frozenset(Capability.values)


def test_the_manager_defaults_to_every_capability() -> None:
    # The manager's "everything" is deliberate: a shop this size has one
    # manager who covers the owner's desk (D104, the report says so per row).
    assert DEFAULTS[ROLE_MANAGER] == frozenset(Capability.values)


def test_the_packer_holds_exactly_three_screens() -> None:
    assert DEFAULTS[ROLE_PACKER] == frozenset(
        {Capability.VIEW_ORDERS, Capability.START_PACKING, Capability.SEND_OUT}
    )


def test_the_delivery_user_holds_only_cash_on_delivery() -> None:
    assert DEFAULTS[ROLE_DELIVERY] == frozenset({Capability.DELIVER_COD})


def test_a_member_holds_nothing() -> None:
    assert DEFAULTS[ROLE_MEMBER] == frozenset()


def test_the_table_matches_default_allowed() -> None:
    for capability, roles in EXPECTED_DEFAULTS.items():
        for role in ROLES:
            assert default_allowed(role, capability) is (role in roles)


def test_a_role_the_table_does_not_know_holds_nothing() -> None:
    assert default_allowed("SOMEBODY", Capability.VIEW_ORDERS) is False


# ---------------------------------------------------------------------------
# The new capability
# ---------------------------------------------------------------------------
def test_approve_sensitive_is_a_manager_default() -> None:
    assert Capability.APPROVE_SENSITIVE in DEFAULTS[ROLE_MANAGER]


def test_approve_sensitive_is_not_a_packer_default() -> None:
    assert Capability.APPROVE_SENSITIVE not in DEFAULTS[ROLE_PACKER]


def test_approve_sensitive_is_not_a_delivery_default() -> None:
    assert Capability.APPROVE_SENSITIVE not in DEFAULTS[ROLE_DELIVERY]


def test_approve_sensitive_is_not_a_member_default() -> None:
    assert Capability.APPROVE_SENSITIVE not in DEFAULTS[ROLE_MEMBER]


def test_a_packer_holds_nothing_beyond_its_screens() -> None:
    allowed = {
        capability for capability in Capability.values if default_allowed(ROLE_PACKER, capability)
    }
    assert allowed == {
        Capability.VIEW_ORDERS,
        Capability.START_PACKING,
        Capability.SEND_OUT,
    }


# ---------------------------------------------------------------------------
# has_capability
# ---------------------------------------------------------------------------
def test_a_stored_row_can_grant_a_capability() -> None:
    user = make_staff(role=User.ROLE_PACKER)
    RoleCapability.objects.create(
        role=User.ROLE_PACKER, capability=Capability.STOCK_WRITE, allowed=True
    )

    assert has_capability(user, Capability.STOCK_WRITE) is True


def test_a_stored_row_can_remove_a_default() -> None:
    user = make_staff(role=User.ROLE_MANAGER)
    RoleCapability.objects.create(
        role=User.ROLE_MANAGER, capability=Capability.REFUND_PAYMENTS, allowed=False
    )

    assert has_capability(user, Capability.REFUND_PAYMENTS) is False


def test_the_owner_passes_even_with_a_stored_row_against_it() -> None:
    # The owner has no rows at all (the model constraint refuses one), and the
    # code answers True before any lookup (D104).
    owner = make_staff(role=User.ROLE_OWNER)

    assert has_capability(owner, Capability.APPROVE_SENSITIVE) is True


def test_a_superuser_passes_every_capability() -> None:
    staff = make_staff(role=User.ROLE_MEMBER, is_superuser=True)

    assert has_capability(staff, Capability.APPROVE_SENSITIVE) is True


def test_a_customer_has_no_capability() -> None:
    customer = UserFactory(is_staff=False)

    assert has_capability(customer, Capability.VIEW_ORDERS) is False


def test_an_inactive_staff_account_has_no_capability() -> None:
    staff = make_staff(role=User.ROLE_MANAGER, is_active=False)

    assert has_capability(staff, Capability.VIEW_ORDERS) is False


def test_a_member_holds_no_capability_at_all() -> None:
    member = make_staff(role=User.ROLE_MEMBER)

    for capability in Capability.values:
        assert has_capability(member, capability) is False


def test_an_unknown_capability_raises() -> None:
    with pytest.raises(ValueError):
        has_capability(make_staff(), "NOT_A_CAPABILITY")


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------
def test_the_audit_document_has_a_staff_rights_section() -> None:
    assert "staff rights" in _document().lower()


def test_the_document_names_every_capability_in_that_section() -> None:
    section = _staff_rights_section()

    missing = [capability for capability in Capability.values if capability not in section]

    assert missing == []
