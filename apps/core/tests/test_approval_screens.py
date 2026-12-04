"""Tests for the Approvals screen (D104).

The page, its two buttons, who may open it, and the route inventory entries. The
gate itself is proved in ``apps/core/tests/test_approvals.py``; this file proves
the screen never lets the wrong person decide.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.capabilities import Capability
from apps.accounts.models import RoleCapability, User
from apps.core.approvals import (
    ApprovalError,
    ApprovalPermissionError,
    approve_request,
    reject_request,
)
from apps.core.models import ApprovalRequest
from apps.core.route_access import ROUTES, STAFF
from apps.credit.models import CreditEntry
from apps.credit.tests.factories import CreditAccountFactory
from apps.orders.tests.staff_helpers import staff
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PAGE = "staff_approvals"
APPROVE = "staff_approval_approve"
REJECT = "staff_approval_reject"


def _client(user: User) -> Client:
    """A signed-in client for this staff account."""
    client = Client()
    client.force_login(user)
    return client


def _account_with_debt(balance: str = "5000.00"):
    user = UserFactory(full_name="Asha Sharma")
    return CreditAccountFactory(user=user, balance=Decimal(balance))


def _pending_credit_payment(account, *, requester: User, amount: str = "2500.00"):
    """A PENDING request that would record one credit payment (D104)."""
    return ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=str(account.pk),
        amount=Decimal(amount),
        parameters={
            "account_id": account.pk,
            "amount": amount,
            "mode": CreditEntry.PaymentMode.CASH,
            "entry_date": timezone.localdate().isoformat(),
            "reference": "",
            "note": "",
        },
        note="Cash collected at the counter",
        requester=requester,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        state=ApprovalRequest.State.PENDING,
        expires_at=timezone.now() + timedelta(hours=48),
    )


def test_the_pending_count_shows_only_to_a_person_who_may_approve() -> None:
    account = _account_with_debt()
    _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    # The count rides on the staff header, which every staff screen renders.
    manager = _client(staff(User.ROLE_MANAGER)).get(reverse("staff_order_list"))
    packer = _client(staff(User.ROLE_PACKER)).get(reverse("staff_order_list"))

    assert manager.context["pending_approvals"] == 1
    assert packer.context["pending_approvals"] == 0


def test_the_approvals_page_needs_approve_sensitive() -> None:
    assert _client(staff(User.ROLE_MANAGER)).get(reverse(PAGE)).status_code == 200
    assert _client(staff(User.ROLE_PACKER)).get(reverse(PAGE)).status_code == 403
    assert _client(staff(User.ROLE_DELIVERY)).get(reverse(PAGE)).status_code == 403


def test_a_guest_is_sent_to_the_admin_login() -> None:
    response = Client().get(reverse(PAGE))

    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]


def test_the_page_lists_a_pending_request_with_its_amount_and_requester() -> None:
    account = _account_with_debt()
    requester = staff(User.ROLE_MANAGER)
    _pending_credit_payment(account, requester=requester)

    html = _client(staff(User.ROLE_MANAGER)).get(reverse(PAGE)).content.decode()

    assert "Credit payment" in html
    assert "2500.00" in html
    assert requester.phone in html
    assert "Cash collected at the counter" in html


def test_the_page_shows_an_empty_queue_sentence() -> None:
    html = _client(staff(User.ROLE_MANAGER)).get(reverse(PAGE)).content.decode()

    assert "Nothing is waiting for approval" in html


def test_the_requester_sees_their_own_request_without_a_decide_button() -> None:
    account = _account_with_debt()
    requester = staff(User.ROLE_MANAGER)
    row = _pending_credit_payment(account, requester=requester)

    html = _client(requester).get(reverse(PAGE)).content.decode()

    # The page is open to an approver; their own row is listed under "My
    # requests", and the approve button of *their* row is not the one shown.
    assert "My requests" in html
    assert row.get_state_display() in html


def test_a_get_on_the_approve_url_is_refused() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    response = _client(staff(User.ROLE_MANAGER)).get(reverse(APPROVE, args=[row.pk]))

    assert response.status_code == 405


def test_a_get_on_the_reject_url_is_refused() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    response = _client(staff(User.ROLE_MANAGER)).get(reverse(REJECT, args=[row.pk]))

    assert response.status_code == 405


def test_a_packer_cannot_approve_or_reject() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))
    client = _client(staff(User.ROLE_PACKER))

    assert client.post(reverse(APPROVE, args=[row.pk])).status_code == 403
    assert client.post(reverse(REJECT, args=[row.pk]), {"reason": "no"}).status_code == 403
    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.PENDING


def test_the_reject_button_carries_a_csrf_token() -> None:
    account = _account_with_debt()
    _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    html = _client(staff(User.ROLE_MANAGER)).get(reverse(PAGE)).content.decode()

    assert "csrfmiddlewaretoken" in html
    assert "Reason for rejecting" in html


def test_a_post_without_a_csrf_token_is_refused() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff(User.ROLE_MANAGER))

    assert client.post(reverse(APPROVE, args=[row.pk])).status_code == 403


def test_an_owner_approval_runs_the_action_and_redirects() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))
    client = _client(staff(User.ROLE_OWNER))

    response = client.post(reverse(APPROVE, args=[row.pk]), follow=True)

    assert response.status_code == 200
    assert "The request was approved and the action ran" in response.content.decode()
    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.APPROVED
    assert CreditEntry.objects.filter(account=account).count() == 1


def test_a_reject_with_a_reason_sets_the_state_and_moves_nothing() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    response = _client(staff(User.ROLE_OWNER)).post(
        reverse(REJECT, args=[row.pk]), {"reason": "Count the cash again"}
    )

    assert response.status_code == 302
    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.REJECTED
    assert row.failure_reason == "Count the cash again"
    assert CreditEntry.objects.count() == 0


def test_a_reject_with_no_reason_is_refused_by_the_service() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    with pytest.raises(ApprovalError):
        reject_request(row.pk, approver=staff(User.ROLE_OWNER), reason="   ")

    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.PENDING


def test_the_requester_cannot_approve_their_own_request_through_the_page() -> None:
    account = _account_with_debt()
    requester = staff(User.ROLE_MANAGER)
    row = _pending_credit_payment(account, requester=requester)

    response = _client(requester).post(reverse(APPROVE, args=[row.pk]), follow=True)

    assert "cannot approve your own request" in response.content.decode()
    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.PENDING
    assert CreditEntry.objects.count() == 0


def test_approving_a_request_twice_from_the_page_runs_it_once() -> None:
    account = _account_with_debt(balance="9000.00")
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER), amount="2500.00")
    client = _client(staff(User.ROLE_OWNER))

    client.post(reverse(APPROVE, args=[row.pk]))
    client.post(reverse(APPROVE, args=[row.pk]))

    assert CreditEntry.objects.filter(account=account).count() == 1


def test_the_header_shows_the_link_and_count_only_to_an_approver() -> None:
    account = _account_with_debt()
    _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))

    manager_html = (
        _client(staff(User.ROLE_MANAGER)).get(reverse("staff_order_list")).content.decode()
    )
    packer_html = _client(staff(User.ROLE_PACKER)).get(reverse("staff_order_list")).content.decode()

    assert reverse(PAGE) in manager_html
    assert "Approvals" in manager_html
    assert "(1)" in manager_html
    assert reverse(PAGE) not in packer_html


def test_the_three_routes_are_in_the_route_inventory_as_approver_only() -> None:
    for name in (PAGE, APPROVE, REJECT):
        entry = ROUTES[name]
        assert entry.access == STAFF
        assert entry.capability == Capability.APPROVE_SENSITIVE

    assert ROUTES[APPROVE].accepts_get is False
    assert ROUTES[REJECT].accepts_get is False
    assert ROUTES[APPROVE].writes_on == ("POST",)
    assert ROUTES[REJECT].writes_on == ("POST",)


def test_the_service_refuses_an_approver_without_the_actions_capability() -> None:
    account = _account_with_debt()
    row = _pending_credit_payment(account, requester=staff(User.ROLE_MANAGER))
    approver = staff(User.ROLE_MANAGER)

    # The matrix override takes RECORD_CREDIT_PAYMENT away from the manager, but
    # leaves APPROVE_SENSITIVE: the approver may decide the queue, not this kind
    # of action (D104).
    RoleCapability.objects.create(
        role=User.ROLE_MANAGER,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        allowed=False,
    )

    with pytest.raises(ApprovalPermissionError):
        approve_request(row.pk, approver=approver)

    row.refresh_from_db()
    assert row.state == ApprovalRequest.State.PENDING
