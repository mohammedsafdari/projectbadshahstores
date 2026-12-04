"""The gate on marking a refund paid by hand (D104).

Paying money back outside the gateway is the easiest place to hide a theft, so
at or above the shop's threshold it needs a second person. Below it, the same
service marks the refund as before.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.utils import timezone

from apps.accounts.capabilities import Capability
from apps.accounts.models import User
from apps.core.approvals import ApprovalRequired, approve_request, request_or_allow
from apps.core.models import ApprovalRequest, ShopSettings
from apps.orders.tests.staff_helpers import staff
from apps.payments.models import Refund
from apps.payments.refunds import mark_refunded_by_hand
from apps.payments.tests.factories import RefundFactory

pytestmark = pytest.mark.django_db


def _threshold(amount: str = "2000.00") -> None:
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(amount)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def _failed_refund(amount: str = "2500.00") -> Refund:
    """A refund the provider refused, so a person may record it by hand."""
    return RefundFactory(status=Refund.Status.FAILED, amount=Decimal(amount))


def test_a_by_hand_refund_below_the_threshold_is_recorded_at_once() -> None:
    _threshold()
    refund = _failed_refund("500.00")
    manager = staff(User.ROLE_MANAGER)

    result = mark_refunded_by_hand(
        refund.pk,
        actor=manager,
        note="Paid in cash at the counter",
        now=timezone.now(),
    )

    assert result.status == Refund.Status.PROCESSED
    assert result.marked_by == manager
    assert ApprovalRequest.objects.get().state == ApprovalRequest.State.APPROVED


def test_a_by_hand_refund_at_the_threshold_is_queued() -> None:
    _threshold()
    refund = _failed_refund("2000.00")
    manager = staff(User.ROLE_MANAGER)

    with pytest.raises(ApprovalRequired) as caught:
        mark_refunded_by_hand(
            refund.pk,
            actor=manager,
            note="Paid by bank transfer",
            now=timezone.now(),
        )

    assert caught.value.request.kind == ApprovalRequest.Kind.REFUND_BY_HAND
    assert caught.value.request.amount == Decimal("2000.00")
    refund.refresh_from_db()
    assert refund.status == Refund.Status.FAILED
    assert refund.marked_by is None


def test_the_queued_by_hand_refund_carries_the_note_as_its_reason() -> None:
    _threshold()
    refund = _failed_refund()

    with pytest.raises(ApprovalRequired):
        mark_refunded_by_hand(
            refund.pk,
            actor=staff(User.ROLE_MANAGER),
            note="Paid by bank transfer",
            now=timezone.now(),
        )

    row = ApprovalRequest.objects.get()
    assert row.note == "Paid by bank transfer"
    assert row.parameters["refund_id"] == refund.pk
    assert row.subject_type == "payments.refund"


def test_approving_a_by_hand_refund_records_it_once() -> None:
    _threshold()
    refund = _failed_refund("2500.00")
    manager = staff(User.ROLE_MANAGER)
    with pytest.raises(ApprovalRequired) as caught:
        mark_refunded_by_hand(
            refund.pk,
            actor=manager,
            note="Paid by bank transfer",
            now=timezone.now(),
        )

    approved = approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert approved.state == ApprovalRequest.State.APPROVED
    refund.refresh_from_db()
    assert refund.status == Refund.Status.PROCESSED
    assert refund.marked_by == manager
    assert refund.marked_note == "Paid by bank transfer"


def test_no_actor_is_never_gated() -> None:
    _threshold()
    refund = _failed_refund("2500.00")

    # ``mark_refunded_by_hand`` always has an actor (a person pressed the
    # button), so the "no actor" rule is proved on the gate itself: a gateway
    # callback or a server command passes no actor and is not gated (D104).
    decision = request_or_allow(
        actor=None,
        kind=ApprovalRequest.Kind.REFUND_BY_HAND,
        amount=Decimal("2500.00"),
        capability=Capability.REFUND_PAYMENTS,
        subject_type="payments.refund",
        subject_id=refund.pk,
        parameters={"refund_id": refund.pk},
        note="Recorded from the server",
        now=timezone.now(),
    )

    assert decision is None
    assert ApprovalRequest.objects.count() == 0


def test_the_owner_acts_alone() -> None:
    _threshold()
    refund = _failed_refund("2500.00")

    result = mark_refunded_by_hand(
        refund.pk,
        actor=staff(User.ROLE_OWNER),
        note="Paid by bank transfer",
        now=timezone.now(),
    )

    assert result.status == Refund.Status.PROCESSED
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0
