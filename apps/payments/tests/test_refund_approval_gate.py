"""The separation-of-duties gate on starting an online refund (D104).

A staff cancellation that would refund money at or above the shop's threshold
must queue an approval instead, create no refund, and leave the payment exactly
as it was. The reconcile task must not do by itself what a person has not yet
approved.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.core.approvals import ApprovalRequired, approve_request, has_pending_approval
from apps.core.models import ApprovalRequest, ShopSettings
from apps.orders.models import Order
from apps.orders.tests.factories import OrderFactory
from apps.orders.tests.staff_helpers import staff
from apps.payments.gateway import REFUND_PROCESSED, GatewayRefund
from apps.payments.models import Refund
from apps.payments.refunds import ensure_refund, reconcile_refunds, retry_refund
from apps.payments.tests.factories import CapturedPaymentFactory, RefundFactory
from apps.payments.tests.helpers import NOW

pytestmark = pytest.mark.django_db

CUSTOMER_ONLINE = {
    "payment_method": Order.PaymentMethod.ONLINE,
    "amount_due_on_delivery": Decimal("0.00"),
}


class _RecordingGateway:
    """A provider that answers every refund as processed, and counts the calls."""

    name = "recording"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Decimal, str]] = []

    def create_refund(self, gateway_payment_id: str, amount: Decimal, idempotency_key: str):
        self.calls.append((gateway_payment_id, amount, idempotency_key))
        return GatewayRefund(
            gateway_refund_id="rfnd_1",
            gateway_payment_id=gateway_payment_id,
            kind=REFUND_PROCESSED,
            amount=amount,
            safe={},
        )


def _threshold(amount: str = "2000.00") -> None:
    """Pin the shop's approval threshold for this test (D104)."""
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(amount)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def _payment(amount: str = "2500.00"):
    # The order's money must add up: the split check wants the grand total to
    # equal the item total plus the fee, and the cash part to be what the
    # online part leaves over.
    order = OrderFactory(
        status=Order.Status.CANCELLED,
        cancelled_at=NOW,
        refund_fee_percent=Decimal("0.00"),
        item_total=Decimal(amount),
        delivery_fee=Decimal("0.00"),
        grand_total=Decimal(amount),
        credit_applied=Decimal("0.00"),
        online_amount=Decimal(amount),
        **CUSTOMER_ONLINE,
    )
    return CapturedPaymentFactory(order=order, amount=Decimal(amount))


def test_a_refund_below_the_threshold_is_created_at_once() -> None:
    _threshold()
    payment = _payment("500.00")
    manager = staff(User.ROLE_MANAGER)

    refund = ensure_refund(payment, kind=Refund.Kind.SHOP_CANCEL, now=NOW, actor=manager)

    assert refund.amount == Decimal("500.00")
    assert Refund.objects.filter(payment=payment).count() == 1
    assert has_pending_approval(ApprovalRequest.Kind.REFUND, payment.pk) is False
    # Below the threshold the action runs; the row is the record the 24-hour sum
    # reads later.
    assert ApprovalRequest.objects.get(kind=ApprovalRequest.Kind.REFUND).state == (
        ApprovalRequest.State.APPROVED
    )


def test_a_refund_at_the_threshold_is_queued_and_creates_no_refund() -> None:
    _threshold()
    payment = _payment("2000.00")
    manager = staff(User.ROLE_MANAGER)

    with pytest.raises(ApprovalRequired) as caught:
        ensure_refund(payment, kind=Refund.Kind.SHOP_CANCEL, now=NOW, actor=manager)

    assert caught.value.request.amount == Decimal("2000.00")
    assert caught.value.request.kind == ApprovalRequest.Kind.REFUND
    assert Refund.objects.filter(payment=payment).count() == 0
    payment.refresh_from_db()
    assert payment.needs_refund is False


def test_a_refund_above_the_threshold_queues_one_request_with_the_payment_id() -> None:
    _threshold()
    payment = _payment("2500.00")

    with pytest.raises(ApprovalRequired):
        ensure_refund(
            payment,
            kind=Refund.Kind.SHOP_CANCEL,
            now=NOW,
            actor=staff(User.ROLE_MANAGER),
        )

    row = ApprovalRequest.objects.get(state=ApprovalRequest.State.PENDING)
    assert row.parameters["payment_id"] == payment.pk
    assert row.parameters["refund_kind"] == Refund.Kind.SHOP_CANCEL
    assert row.subject_type == "payments.payment"
    assert row.subject_id == str(payment.pk)


def test_the_owner_acts_alone_and_leaves_no_queue() -> None:
    _threshold()
    payment = _payment("2500.00")

    refund = ensure_refund(
        payment,
        kind=Refund.Kind.SHOP_CANCEL,
        now=NOW,
        actor=staff(User.ROLE_OWNER),
    )

    assert refund.amount == Decimal("2500.00")
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0


def test_approving_the_request_creates_the_refund_once() -> None:
    _threshold()
    payment = _payment("2500.00")
    manager = staff(User.ROLE_MANAGER)
    with pytest.raises(ApprovalRequired) as caught:
        ensure_refund(payment, kind=Refund.Kind.SHOP_CANCEL, now=NOW, actor=manager)

    # The same clock as the request, or the 48-hour window looks expired.
    approved = approve_request(
        caught.value.request.pk,
        approver=staff(User.ROLE_OWNER),
        now=NOW,
    )

    assert approved.state == ApprovalRequest.State.APPROVED
    assert approved.executed_at is not None
    refund = Refund.objects.get(payment=payment)
    assert refund.amount == Decimal("2500.00")
    assert refund.status == Refund.Status.REQUESTED


def test_a_changed_refund_amount_marks_the_request_failed_and_moves_nothing() -> None:
    _threshold()
    payment = _payment("2500.00")
    manager = staff(User.ROLE_MANAGER)
    with pytest.raises(ApprovalRequired) as caught:
        ensure_refund(payment, kind=Refund.Kind.SHOP_CANCEL, now=NOW, actor=manager)

    # The money shrinks between asking and approving (a line removed, a fee
    # change): the approval was for Rs 2,500 and no longer covers this refund.
    order = payment.order
    order.item_total = Decimal("2400.00")
    order.grand_total = Decimal("2400.00")
    order.online_amount = Decimal("2400.00")
    order.save(update_fields=["item_total", "grand_total", "online_amount", "updated_at"])
    payment.amount = Decimal("2400.00")
    payment.save(update_fields=["amount", "updated_at"])

    failed = approve_request(
        caught.value.request.pk,
        approver=staff(User.ROLE_OWNER),
        now=NOW,
    )

    assert failed.state == ApprovalRequest.State.FAILED
    assert "amount" in failed.failure_reason.lower()
    assert Refund.objects.filter(payment=payment).count() == 0


def test_no_actor_is_never_gated() -> None:
    _threshold()
    payment = _payment("2500.00")

    refund = ensure_refund(payment, kind=Refund.Kind.SHOP_CANCEL, now=NOW)

    assert refund.amount == Decimal("2500.00")
    assert ApprovalRequest.objects.count() == 0


def test_the_reconcile_task_leaves_a_queued_refund_alone() -> None:
    _threshold()
    payment = _payment("2500.00")
    payment.needs_refund = True
    payment.save(update_fields=["needs_refund", "updated_at"])
    with pytest.raises(ApprovalRequired):
        ensure_refund(
            payment,
            kind=Refund.Kind.SHOP_CANCEL,
            now=NOW,
            actor=staff(User.ROLE_MANAGER),
        )

    # A late capture the webhook could not turn into a sale is exactly what the
    # reconcile task sweeps; the queue row must win (D104).
    later = timezone.now() + timedelta(hours=2)
    reconcile_refunds(now=later)

    assert Refund.objects.filter(payment=payment).count() == 0
    assert has_pending_approval(ApprovalRequest.Kind.REFUND, payment.pk) is True


def test_a_retry_above_the_threshold_queues_a_request() -> None:
    _threshold()
    payment = _payment("2500.00")
    refund = RefundFactory(
        payment=payment,
        kind=Refund.Kind.SHOP_CANCEL,
        status=Refund.Status.FAILED,
        amount=Decimal("2500.00"),
    )
    gateway = _RecordingGateway()

    with pytest.raises(ApprovalRequired):
        retry_refund(refund.pk, actor=staff(User.ROLE_MANAGER), gateway=gateway)

    # Nothing was sent to the provider and the refund is still failed: the
    # approval must happen first (D104).
    assert gateway.calls == []
    refund.refresh_from_db()
    assert refund.status == Refund.Status.FAILED
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 1


def test_a_retry_of_an_approved_refund_is_not_a_new_request() -> None:
    _threshold()
    payment = _payment("2500.00")
    refund = RefundFactory(
        payment=payment,
        kind=Refund.Kind.SHOP_CANCEL,
        status=Refund.Status.FAILED,
        amount=Decimal("2500.00"),
    )
    # The approval a second person already gave for this payment and amount.
    executed = timezone.now()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.REFUND,
        subject_type="payments.payment",
        subject_id=str(payment.pk),
        amount=Decimal("2500.00"),
        parameters={"payment_id": payment.pk, "refund_kind": Refund.Kind.SHOP_CANCEL},
        note="Refund started",
        requester=staff(User.ROLE_MANAGER),
        capability="REFUND_PAYMENTS",
        state=ApprovalRequest.State.APPROVED,
        decider=staff(User.ROLE_OWNER),
        decided_at=executed,
        executed_at=executed,
        expires_at=executed + timedelta(hours=48),
    )
    gateway = _RecordingGateway()

    retry_refund(refund.pk, actor=staff(User.ROLE_MANAGER), gateway=gateway)

    assert ApprovalRequest.objects.count() == 1
    assert len(gateway.calls) == 1
