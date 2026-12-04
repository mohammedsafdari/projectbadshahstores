"""The Django admin gives a non-owner nothing (D104).

Every staff account here is signed in with ``force_login`` and has no Django
model permission at all, which is the normal state of a staff account in this
project: the capability matrix is the gate, not the permission table. The only
models a non-owner may open are the inventory screens in
``NON_OWNER_ADMIN_MODELS``.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib import admin
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.accounts.admin_access import (
    NON_OWNER_ADMIN_MODELS,
    OwnerOnlyAdminMixin,
    is_owner_user,
    may_open_admin_model,
)
from apps.accounts.models import RoleCapability, User
from apps.accounts.tests.staff_helpers import make_staff
from apps.core.models import ApprovalRequest, AuditLog, SecurityEvent, ShopSettings
from apps.credit.models import CreditAccount
from apps.credit.tests.factories import CreditAccountFactory
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

NON_OWNER_ROLES = (User.ROLE_MANAGER, User.ROLE_PACKER, User.ROLE_DELIVERY, User.ROLE_MEMBER)

# The ten owner-only lists of this project.
#
# ``Permission`` has no admin screen at all in Django (there is no
# ``admin:auth_permission_changelist``), so it cannot be listed here. ``Group``
# is Django's own screen: it is refused to every non-owner through Django's
# model permissions, and an owner without ``is_superuser`` is refused too, which
# is stricter than this slice asks for and is left alone. Both are proved by
# ``test_a_non_owner_cannot_open_the_group_screen`` and
# ``test_a_superuser_reaches_the_group_screen`` below.
OWNER_ONLY_LISTS = (
    "admin:accounts_user_changelist",
    "admin:accounts_rolecapability_changelist",
    "admin:core_securityevent_changelist",
    "admin:core_auditlog_changelist",
    "admin:core_shopsettings_changelist",
    "admin:credit_creditaccount_changelist",
    "admin:credit_creditentry_changelist",
    "admin:payments_payment_changelist",
    "admin:payments_refund_changelist",
    "admin:core_approvalrequest_changelist",
)

GROUP_LIST = "admin:auth_group_changelist"


def _client(user: User) -> Client:
    """A signed-in client for this staff account."""
    client = Client()
    client.force_login(user)
    return client


def _staff(role: str) -> User:
    """A staff account with this role and no Django model permissions."""
    return make_staff(role=role)


def _approval_request() -> ApprovalRequest:
    """One saved request, so the change URL of that model can be tried."""
    return ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id="1",
        amount=Decimal("5000.00"),
        note="test",
        requester=make_staff(role=User.ROLE_MANAGER),
        capability="RECORD_CREDIT_PAYMENT",
        expires_at=timezone.now() + timedelta(hours=48),
    )


def _objects_for_change_urls() -> dict[str, int]:
    """The pk of one row per model whose change page this test can build.

    Payment and Refund are left out: their factories need a full order, and
    their list and add URLs already prove the gate.
    """
    account: CreditAccount = CreditAccountFactory()
    event = SecurityEvent.objects.create(event="staff_sign_in_ok")
    audit = AuditLog.objects.create(action="TEST", target_type="accounts.user", target_id="1")
    approval = _approval_request()
    staff = make_staff(role=User.ROLE_OWNER)
    settings_row = ShopSettings.load()
    return {
        "admin:accounts_user_change": staff.pk,
        "admin:core_securityevent_change": event.pk,
        "admin:core_auditlog_change": audit.pk,
        "admin:core_shopsettings_change": settings_row.pk,
        "admin:credit_creditaccount_change": account.pk,
        "admin:core_approvalrequest_change": approval.pk,
    }


# ---------------------------------------------------------------------------
# Every non-owner role against every owner-only list
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role", NON_OWNER_ROLES)
@pytest.mark.parametrize("url_name", (*OWNER_ONLY_LISTS, GROUP_LIST))
def test_a_non_owner_cannot_open_an_owner_only_list(role: str, url_name: str) -> None:
    response = _client(_staff(role)).get(reverse(url_name))

    assert response.status_code != 200
    assert response.status_code == 403


def test_a_non_owner_cannot_open_the_group_screen() -> None:
    for role in NON_OWNER_ROLES:
        assert _client(_staff(role)).get(reverse(GROUP_LIST)).status_code == 403


def test_a_superuser_reaches_the_group_screen() -> None:
    superuser = make_staff(role=User.ROLE_MEMBER, is_superuser=True)

    assert _client(superuser).get(reverse(GROUP_LIST)).status_code == 200


@pytest.mark.parametrize("role", NON_OWNER_ROLES)
def test_every_registered_model_answers_as_the_short_list_says(role: str) -> None:
    """Walk every registered model, so a new admin cannot slip in unlisted.

    A manager holds every capability, so it is the strongest non-owner: it must
    open exactly the models named in ``NON_OWNER_ADMIN_MODELS`` and nothing else.
    The other roles hold no capability those models ask for and see none.
    """
    client = _client(_staff(role))
    wrong: list[tuple[str, str, int]] = []

    for model in admin.site._registry:
        pair = (model._meta.app_label, model._meta.model_name)
        response = client.get(reverse(f"admin:{pair[0]}_{pair[1]}_changelist"))
        listed = role == User.ROLE_MANAGER and pair in NON_OWNER_ADMIN_MODELS
        expected = 200 if listed else 403
        if response.status_code != expected:
            wrong.append((*pair, response.status_code))

    assert sorted(wrong) == []


@pytest.mark.parametrize("role", NON_OWNER_ROLES)
def test_the_admin_index_names_no_owner_only_model(role: str) -> None:
    html = _client(_staff(role)).get(reverse("admin:index")).content.decode()

    for url_name in (*OWNER_ONLY_LISTS, GROUP_LIST):
        assert reverse(url_name) not in html


@pytest.mark.parametrize("role", NON_OWNER_ROLES)
def test_a_non_owner_cannot_open_the_user_add_page(role: str) -> None:
    response = _client(_staff(role)).get(reverse("admin:accounts_user_add"))

    assert response.status_code == 403


@pytest.mark.parametrize("role", NON_OWNER_ROLES)
def test_a_non_owner_cannot_open_a_change_page(role: str) -> None:
    client = _client(_staff(role))

    for url_name, pk in _objects_for_change_urls().items():
        response = client.get(reverse(url_name, args=[pk]))
        assert response.status_code == 403, url_name


@pytest.mark.parametrize("role", NON_OWNER_ROLES)
def test_a_non_owner_cannot_post_a_rights_change(role: str) -> None:
    # A POST to the user page is refused at the module permission, before the
    # form is even read.
    target = make_staff(role=User.ROLE_PACKER)
    response = _client(_staff(role)).post(
        reverse("admin:accounts_user_change", args=[target.pk]),
        {"phone": target.phone, "role": User.ROLE_PACKER, "is_staff": "on", "is_active": "on"},
    )

    assert response.status_code == 403
    target.refresh_from_db()
    assert target.is_active is True


# ---------------------------------------------------------------------------
# The owner still reaches the admin
# ---------------------------------------------------------------------------
def test_a_superuser_reaches_the_index_and_the_user_list() -> None:
    superuser = make_staff(role=User.ROLE_MEMBER, is_superuser=True)
    client = _client(superuser)

    assert client.get(reverse("admin:index")).status_code == 200
    assert client.get(reverse("admin:accounts_user_changelist")).status_code == 200


def test_an_owner_without_superuser_reaches_the_user_list() -> None:
    owner = make_staff(role=User.ROLE_OWNER)

    assert _client(owner).get(reverse("admin:accounts_user_changelist")).status_code == 200


def test_the_owner_reaches_every_owner_only_list() -> None:
    owner = make_staff(role=User.ROLE_OWNER)
    client = _client(owner)

    for url_name in OWNER_ONLY_LISTS:
        # ShopSettings redirects to its one row, so 200 or 302 both mean yes.
        assert client.get(reverse(url_name)).status_code in (200, 302), url_name


# ---------------------------------------------------------------------------
# The short allowed list
# ---------------------------------------------------------------------------
def test_the_allowed_list_names_only_the_delegated_screens() -> None:
    # Four apps a manager may delegate through the admin, and nothing else: the
    # user, capability, security, audit, settings, credit, payment and approval
    # models are never on it (D104).
    assert {app_label for app_label, _model in NON_OWNER_ADMIN_MODELS} == {
        "catalog",
        "inventory",
        "payments",
        "promotions",
    }
    assert ("payments", "refund") not in NON_OWNER_ADMIN_MODELS
    assert ("payments", "payment") not in NON_OWNER_ADMIN_MODELS
    assert ("accounts", "user") not in NON_OWNER_ADMIN_MODELS


def test_a_manager_may_open_the_stock_screen() -> None:
    # A manager holds STOCK_WRITE by default, and the stock screens are on the
    # short allowed list (D104).
    response = _client(_staff(User.ROLE_MANAGER)).get(
        reverse("admin:inventory_stockitem_changelist")
    )

    assert response.status_code == 200


def test_a_member_cannot_open_the_stock_screen() -> None:
    response = _client(_staff(User.ROLE_MEMBER)).get(
        reverse("admin:inventory_stockitem_changelist")
    )

    assert response.status_code == 403


def test_a_non_owner_may_not_open_a_model_off_the_list() -> None:
    staff = _staff(User.ROLE_MANAGER)

    assert may_open_admin_model(staff, "payments", "refund") is False
    assert may_open_admin_model(staff, "core", "approvalrequest") is False
    assert may_open_admin_model(staff, "inventory", "stockitem") is True
    assert may_open_admin_model(make_staff(role=User.ROLE_OWNER), "payments", "refund") is True


def test_the_owner_helper_refuses_a_customer() -> None:
    assert is_owner_user(UserFactory(is_staff=False)) is False
    assert is_owner_user(None) is False


# ---------------------------------------------------------------------------
# The mixin and the registered admins
# ---------------------------------------------------------------------------
def test_the_mixin_refuses_every_permission_for_a_non_owner() -> None:
    request = RequestFactory().get("/admin/")
    request.user = _staff(User.ROLE_MANAGER)
    mixin = OwnerOnlyAdminMixin()

    assert mixin.has_module_permission(request) is False
    assert mixin.has_view_permission(request) is False
    assert mixin.has_add_permission(request) is False
    assert mixin.has_change_permission(request) is False
    assert mixin.has_delete_permission(request) is False


def test_the_mixin_allows_every_permission_for_the_owner() -> None:
    request = RequestFactory().get("/admin/")
    request.user = make_staff(role=User.ROLE_OWNER)
    mixin = OwnerOnlyAdminMixin()

    assert mixin.has_module_permission(request) is True
    assert mixin.has_view_permission(request) is True
    assert mixin.has_add_permission(request) is True
    assert mixin.has_change_permission(request) is True
    assert mixin.has_delete_permission(request) is True


def test_every_owner_only_model_is_registered() -> None:
    for model in (User, RoleCapability, SecurityEvent, AuditLog, ShopSettings, ApprovalRequest):
        assert admin.site.is_registered(model) is True


def test_the_approval_queue_is_read_only_even_for_the_owner() -> None:
    # Decisions belong on the staff Approvals page, where the action runs inside
    # the approver's request; the admin is the history (D104).
    request = RequestFactory().get("/admin/")
    request.user = make_staff(role=User.ROLE_OWNER)
    model_admin = admin.site._registry[ApprovalRequest]

    assert model_admin.has_view_permission(request) is True
    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request) is False
    assert model_admin.has_delete_permission(request) is False


def test_the_capability_matrix_page_still_opens_for_the_owner() -> None:
    response = _client(make_staff(role=User.ROLE_OWNER)).get(
        reverse("admin:accounts_rolecapability_matrix")
    )

    assert response.status_code == 200
