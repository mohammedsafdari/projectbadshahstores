"""The gate on recording a credit payment (D104).

A payment reduces what a customer owes, so it moves money just as a refund does.
At or above the shop's threshold a second person approves it, and nothing is
written until they do.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.approvals import ApprovalRequired, ApprovalStateError, approve_request
from apps.core.models import ApprovalRequest, ShopSettings
from apps.credit.models import CreditEntry
from apps.credit.services import record_payment
from apps.credit.tests.factories import CreditAccountFactory
from apps.orders.tests.staff_helpers import staff

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()


def _threshold(amount: str = "2000.00") -> None:
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(amount)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def _pay(user, amount: str, *, actor) -> CreditEntry:
    return record_payment(
        user,
        Decimal(amount),
        mode=CreditEntry.PaymentMode.CASH,
        entry_date=TODAY,
        actor=actor,
    )


def test_a_payment_below_the_threshold_is_recorded_at_once() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))

    entry = _pay(account.user, "1500.00", actor=staff(User.ROLE_MANAGER))

    assert entry.amount == Decimal("-1500.00")
    account.refresh_from_db()
    assert account.balance == Decimal("3500.00")
    assert ApprovalRequest.objects.get().state == ApprovalRequest.State.APPROVED


def test_a_payment_at_the_threshold_is_queued_and_writes_nothing() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))

    with pytest.raises(ApprovalRequired) as caught:
        _pay(account.user, "2000.00", actor=staff(User.ROLE_MANAGER))

    assert caught.value.request.amount == Decimal("2000.00")
    assert caught.value.request.kind == ApprovalRequest.Kind.CREDIT_PAYMENT
    assert CreditEntry.objects.count() == 0
    account.refresh_from_db()
    assert account.balance == Decimal("5000.00")


def test_a_payment_above_the_threshold_queues_one_request() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))

    with pytest.raises(ApprovalRequired):
        _pay(account.user, "2500.00", actor=staff(User.ROLE_MANAGER))

    row = ApprovalRequest.objects.get(state=ApprovalRequest.State.PENDING)
    assert row.parameters["account_id"] == account.pk
    assert row.parameters["amount"] == "2500.00"
    assert row.parameters["mode"] == CreditEntry.PaymentMode.CASH


def test_approving_the_payment_records_it_once() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))
    with pytest.raises(ApprovalRequired) as caught:
        _pay(account.user, "2500.00", actor=staff(User.ROLE_MANAGER))

    approved = approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert approved.state == ApprovalRequest.State.APPROVED
    assert CreditEntry.objects.filter(account=account).count() == 1
    account.refresh_from_db()
    assert account.balance == Decimal("2500.00")


def test_the_second_approval_of_the_same_payment_does_not_run_it_again() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))
    with pytest.raises(ApprovalRequired) as caught:
        _pay(account.user, "2500.00", actor=staff(User.ROLE_MANAGER))
    approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    # A second approver clicking the same row: the state check refuses it, and
    # the balance only moved once.
    with pytest.raises(ApprovalStateError):
        approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert CreditEntry.objects.filter(account=account).count() == 1
    account.refresh_from_db()
    assert account.balance == Decimal("2500.00")


def test_a_threshold_of_zero_queues_every_payment() -> None:
    _threshold("0.00")
    account = CreditAccountFactory(balance=Decimal("500.00"))

    with pytest.raises(ApprovalRequired):
        _pay(account.user, "100.00", actor=staff(User.ROLE_MANAGER))

    assert CreditEntry.objects.count() == 0


def test_no_actor_is_never_gated() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))

    entry = _pay(account.user, "2500.00", actor=None)

    assert entry.amount == Decimal("-2500.00")
    assert ApprovalRequest.objects.count() == 0


def test_the_owner_acts_alone() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))

    _pay(account.user, "2500.00", actor=staff(User.ROLE_OWNER))

    assert CreditEntry.objects.count() == 1
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0


def test_the_staff_payment_form_shows_the_queued_sentence() -> None:
    _threshold()
    account = CreditAccountFactory(balance=Decimal("5000.00"))
    client = Client()
    client.force_login(staff(User.ROLE_MANAGER))

    response = client.post(
        reverse("staff_record_credit_payment", args=[account.pk]),
        {
            "amount": "2500.00",
            "mode": CreditEntry.PaymentMode.CASH,
            "entry_date": TODAY.isoformat(),
            "reference": "",
            "note": "",
            "confirm": "1",
        },
    )

    assert response.status_code == 200
    assert "needs a second person" in response.content.decode()
    assert CreditEntry.objects.count() == 0
    assert ApprovalRequest.objects.count() == 1
