"""The gate on raising a credit limit (D104).

Only a raise is gated, and the amount gated is the increase: that is the extra
money the shop is willing to lose. A lower limit, or the same one, runs as it
always did.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.accounts.models import User
from apps.core.approvals import ApprovalRequired, approve_request
from apps.core.models import ApprovalRequest, ShopSettings
from apps.credit.models import CreditAccount
from apps.credit.services import set_credit_limit
from apps.credit.tests.factories import CreditAccountFactory
from apps.orders.tests.staff_helpers import staff

pytestmark = pytest.mark.django_db


def _threshold(amount: str = "2000.00") -> None:
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(amount)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def test_a_raise_below_the_threshold_is_applied_at_once() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))

    set_credit_limit(account.user, Decimal("1500.00"), actor=staff(User.ROLE_MANAGER))

    account.refresh_from_db()
    assert account.credit_limit == Decimal("1500.00")
    assert ApprovalRequest.objects.get().state == ApprovalRequest.State.APPROVED


def test_the_amount_gated_is_the_increase_not_the_new_limit() -> None:
    _threshold()
    # A 2,500 limit is above the threshold, but the increase is 1,500, so the
    # raise runs without a second person (D104).
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))

    set_credit_limit(account.user, Decimal("2500.00"), actor=staff(User.ROLE_MANAGER))

    account.refresh_from_db()
    assert account.credit_limit == Decimal("2500.00")


def test_a_raise_of_the_threshold_itself_is_queued() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))

    with pytest.raises(ApprovalRequired) as caught:
        set_credit_limit(account.user, Decimal("3000.00"), actor=staff(User.ROLE_MANAGER))

    # 3,000 minus 1,000 is exactly the 2,000 threshold.
    assert caught.value.request.amount == Decimal("2000.00")
    assert caught.value.request.kind == ApprovalRequest.Kind.CREDIT_LIMIT
    assert caught.value.request.parameters["limit"] == "3000.00"
    account.refresh_from_db()
    assert account.credit_limit == Decimal("1000.00")


def test_lowering_a_limit_never_queues() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("9000.00"))

    set_credit_limit(account.user, Decimal("500.00"), actor=staff(User.ROLE_MANAGER))

    account.refresh_from_db()
    assert account.credit_limit == Decimal("500.00")
    assert ApprovalRequest.objects.count() == 0


def test_the_same_limit_never_queues() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("5000.00"))

    set_credit_limit(account.user, Decimal("5000.00"), actor=staff(User.ROLE_MANAGER))

    assert ApprovalRequest.objects.count() == 0


def test_approving_the_raise_applies_it() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))
    with pytest.raises(ApprovalRequired) as caught:
        set_credit_limit(account.user, Decimal("4000.00"), actor=staff(User.ROLE_MANAGER))

    approved = approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert approved.state == ApprovalRequest.State.APPROVED
    account.refresh_from_db()
    assert account.credit_limit == Decimal("4000.00")


def test_a_first_limit_on_a_customer_without_an_account_can_be_queued_and_approved() -> None:
    _threshold()
    account = CreditAccountFactory()
    # Remove the account row: a first limit is the case where the stored
    # parameters have no account id yet (D104).
    user = account.user
    account.delete()

    with pytest.raises(ApprovalRequired) as caught:
        set_credit_limit(user, Decimal("3000.00"), actor=staff(User.ROLE_MANAGER))

    assert caught.value.request.parameters["account_id"] is None
    assert caught.value.request.parameters["user_id"] == user.pk

    approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert CreditAccount.objects.get(user=user).credit_limit == Decimal("3000.00")


def test_no_actor_is_never_gated() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))

    set_credit_limit(account.user, Decimal("9000.00"), actor=None)

    account.refresh_from_db()
    assert account.credit_limit == Decimal("9000.00")
    assert ApprovalRequest.objects.count() == 0


def test_the_owner_acts_alone() -> None:
    _threshold()
    account = CreditAccountFactory(credit_limit=Decimal("1000.00"))

    set_credit_limit(account.user, Decimal("9000.00"), actor=staff(User.ROLE_OWNER))

    account.refresh_from_db()
    assert account.credit_limit == Decimal("9000.00")
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0
