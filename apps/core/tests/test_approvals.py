"""The separation-of-duties gate and the approval life cycle (D104, Slice 59b).

The gate is one function. These tests prove its rules directly (the threshold,
the 24-hour sum, the owner acting alone, the non-staff carve-outs) and then
through a real service (``credit.services.record_payment``), so a screen, an
admin page or a task cannot quietly skip it.
"""

from __future__ import annotations

import concurrent.futures
import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from apps.accounts.capabilities import Capability
from apps.accounts.models import RoleCapability, User
from apps.core.approvals import (
    ApprovalError,
    ApprovalExpiredError,
    ApprovalPermissionError,
    ApprovalRequired,
    ApprovalStateError,
    approve_request,
    expire_requests,
    has_pending_approval,
    is_owner,
    needs_approval,
    pending_count,
    queue_request,
    recent_sensitive_total,
    reject_request,
    request_or_allow,
    threshold,
)
from apps.core.models import ApprovalRequest, AuditLog, SecurityEvent, ShopSettings
from apps.credit.models import CreditEntry
from apps.credit.services import record_payment
from apps.credit.tests.factories import CreditAccountFactory
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ZERO = Decimal("0.00")


def _owner() -> User:
    """An active staff OWNER: every capability, no approval needed."""
    return UserFactory(is_staff=True, role=User.ROLE_OWNER)


def _manager() -> User:
    """An active staff MANAGER: the default matrix gives it every capability."""
    return UserFactory(is_staff=True, role=User.ROLE_MANAGER)


def _packer() -> User:
    """An active staff PACKER: orders and packing only, and no approval right."""
    return UserFactory(is_staff=True, role=User.ROLE_PACKER)


def _account(balance: str = "5000.00", limit: str = "10000.00"):
    """A customer with a credit account and the balance the test needs."""
    customer = UserFactory()
    return CreditAccountFactory(
        user=customer,
        balance=Decimal(balance),
        credit_limit=Decimal(limit),
    )


def _set_threshold(value: str) -> None:
    """Store the shop's approval threshold."""
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(value)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def _pay(account, actor: User, amount: str = "1500.00", note: str = "") -> CreditEntry:
    """Record a credit payment through the real service, which is gated."""
    return record_payment(
        account.user,
        Decimal(amount),
        mode=CreditEntry.PaymentMode.CASH,
        entry_date=timezone.localdate(),
        note=note,
        actor=actor,
    )


def _queued(account, requester: User, amount: str = "2500.00") -> ApprovalRequest:
    """Ask for a payment that must wait, and return the stored request."""
    with pytest.raises(ApprovalRequired) as raised:
        _pay(account, requester, amount=amount)
    return raised.value.request


def _pending_payment_request(
    account,
    requester: User,
    *,
    amount: str = "1500.00",
    expires_at=None,
) -> ApprovalRequest:
    """A PENDING request built by hand, for the tests that need a fixed state."""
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
        note="collected",
        requester=requester,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        expires_at=expires_at or timezone.now() + timedelta(hours=48),
    )


# ---------------------------------------------------------------------------
# The threshold
# ---------------------------------------------------------------------------
def test_one_paisa_below_the_threshold_runs() -> None:
    account = _account()
    manager = _manager()

    request = request_or_allow(
        actor=manager,
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        amount=Decimal("1999.99"),
        capability=Capability.RECORD_CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=account.pk,
    )

    assert request is not None
    assert request.state == ApprovalRequest.State.APPROVED
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0


def test_exactly_at_the_threshold_queues() -> None:
    account = _account()

    with pytest.raises(ApprovalRequired) as raised:
        request_or_allow(
            actor=_manager(),
            kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
            amount=Decimal("2000.00"),
            capability=Capability.RECORD_CREDIT_PAYMENT,
            subject_type="credit.creditaccount",
            subject_id=account.pk,
        )

    assert raised.value.request.amount == Decimal("2000.00")


def test_one_paisa_above_the_threshold_queues() -> None:
    account = _account()

    with pytest.raises(ApprovalRequired):
        request_or_allow(
            actor=_manager(),
            kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
            amount=Decimal("2000.01"),
            capability=Capability.RECORD_CREDIT_PAYMENT,
            subject_type="credit.creditaccount",
            subject_id=account.pk,
        )


def test_a_threshold_of_zero_queues_every_action() -> None:
    _set_threshold("0.00")
    account = _account()

    with pytest.raises(ApprovalRequired):
        request_or_allow(
            actor=_manager(),
            kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
            amount=Decimal("1.00"),
            capability=Capability.RECORD_CREDIT_PAYMENT,
            subject_type="credit.creditaccount",
            subject_id=account.pk,
        )


def test_the_threshold_comes_from_the_shop_settings() -> None:
    assert threshold() == Decimal("2000.00")

    _set_threshold("500.00")

    assert threshold() == Decimal("500.00")


def test_the_service_stores_the_queued_request_and_moves_no_money() -> None:
    account = _account(balance="5000.00")

    request = _queued(account, _manager(), amount="2500.00")

    assert request.pk is not None
    assert request.state == ApprovalRequest.State.PENDING
    assert request.capability == Capability.RECORD_CREDIT_PAYMENT
    assert request.subject_id == str(account.pk)
    assert request.note == "Credit payment"
    assert request.parameters["account_id"] == account.pk
    assert CreditEntry.objects.count() == 0
    account.refresh_from_db()
    assert account.balance == Decimal("5000.00")


def test_a_queued_request_expires_in_forty_eight_hours() -> None:
    request = _queued(_account(), _manager(), amount="2500.00")

    earliest = timezone.now() + timedelta(hours=47)
    latest = timezone.now() + timedelta(hours=49)

    assert earliest < request.expires_at < latest


# ---------------------------------------------------------------------------
# The 24-hour sum
# ---------------------------------------------------------------------------
def test_the_first_action_under_the_threshold_runs() -> None:
    account = _account(balance="9000.00")

    entry = _pay(account, _manager(), amount="1100.00")

    assert entry.amount == Decimal("-1100.00")


def test_the_second_action_that_reaches_the_daily_sum_queues() -> None:
    account = _account(balance="9000.00")
    manager = _manager()
    _pay(account, manager, amount="1100.00")

    with pytest.raises(ApprovalRequired):
        _pay(account, manager, amount="1100.00")

    assert has_pending_approval(ApprovalRequest.Kind.CREDIT_PAYMENT, account.pk) is True


def test_an_action_older_than_twenty_four_hours_is_forgotten() -> None:
    manager = _manager()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id="1",
        amount=Decimal("1900.00"),
        requester=manager,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        state=ApprovalRequest.State.APPROVED,
        decided_at=timezone.now() - timedelta(hours=25),
        executed_at=timezone.now() - timedelta(hours=25),
    )

    assert recent_sensitive_total(manager) == ZERO
    assert needs_approval(manager, Decimal("1900.00")) is False


def test_a_recent_row_does_count() -> None:
    manager = _manager()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id="1",
        amount=Decimal("1900.00"),
        requester=manager,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        state=ApprovalRequest.State.APPROVED,
        decided_at=timezone.now(),
        executed_at=timezone.now(),
    )

    assert recent_sensitive_total(manager) == Decimal("1900.00")
    assert needs_approval(manager, Decimal("200.00")) is True


def test_a_rejected_row_does_not_add_to_the_sum() -> None:
    manager = _manager()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id="1",
        amount=Decimal("1900.00"),
        requester=manager,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        state=ApprovalRequest.State.REJECTED,
        decided_at=timezone.now(),
    )

    assert recent_sensitive_total(manager) == ZERO


def test_a_failed_row_does_not_add_to_the_sum() -> None:
    manager = _manager()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id="1",
        amount=Decimal("1900.00"),
        requester=manager,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        state=ApprovalRequest.State.FAILED,
        decided_at=timezone.now(),
    )

    assert recent_sensitive_total(manager) == ZERO


# ---------------------------------------------------------------------------
# Who is gated and who is not
# ---------------------------------------------------------------------------
def test_the_owner_acts_alone() -> None:
    account = _account()

    assert (
        request_or_allow(
            actor=_owner(),
            kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
            amount=Decimal("9000.00"),
            capability=Capability.RECORD_CREDIT_PAYMENT,
            subject_type="credit.creditaccount",
            subject_id=account.pk,
        )
        is None
    )
    assert ApprovalRequest.objects.count() == 0


def test_the_owner_leaves_a_sensitive_action_event() -> None:
    # A large balance, so the payment itself succeeds and only the event is
    # under test.
    account = _account(balance="20000.00", limit="20000.00")

    _pay(account, _owner(), amount="9000.00")

    assert SecurityEvent.objects.filter(event="sensitive_action_owner").count() == 1
    assert CreditEntry.objects.count() == 1


def test_the_owner_leaves_one_audit_row() -> None:
    account = _account(balance="20000.00", limit="20000.00")

    _pay(account, _owner(), amount="9000.00")

    rows = AuditLog.objects.filter(action="SENSITIVE_ACTION")
    assert rows.count() == 1
    assert rows.get().target_id == str(account.pk)


def test_no_actor_is_not_gated() -> None:
    account = _account()

    result = request_or_allow(
        actor=None,
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        amount=Decimal("9000.00"),
        capability=Capability.RECORD_CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=account.pk,
    )

    assert result is None
    assert ApprovalRequest.objects.count() == 0
    assert AuditLog.objects.count() == 0


def test_a_customer_actor_is_not_gated() -> None:
    account = _account()

    result = request_or_allow(
        actor=UserFactory(),
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        amount=Decimal("9000.00"),
        capability=Capability.RECORD_CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=account.pk,
    )

    assert result is None
    assert ApprovalRequest.objects.count() == 0


def test_an_actor_without_the_capability_is_refused() -> None:
    account = _account()

    with pytest.raises(ApprovalPermissionError):
        request_or_allow(
            actor=_packer(),
            kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
            amount=Decimal("10.00"),
            capability=Capability.RECORD_CREDIT_PAYMENT,
            subject_type="credit.creditaccount",
            subject_id=account.pk,
        )


def test_is_owner_answers_for_each_kind_of_account() -> None:
    assert is_owner(_owner()) is True
    assert is_owner(UserFactory(is_staff=True, is_superuser=True, role=User.ROLE_MEMBER)) is True
    assert is_owner(_manager()) is False
    assert is_owner(UserFactory()) is False
    assert is_owner(None) is False


# ---------------------------------------------------------------------------
# Approving
# ---------------------------------------------------------------------------
def test_approving_runs_the_action_once() -> None:
    account = _account(balance="5000.00")
    requester = _manager()
    approver = _manager()
    request = _pending_payment_request(account, requester)

    decided = approve_request(request.pk, approver=approver)

    assert decided.state == ApprovalRequest.State.APPROVED
    assert decided.decider_id == approver.pk
    assert decided.decided_at is not None
    assert decided.executed_at is not None
    assert CreditEntry.objects.count() == 1
    account.refresh_from_db()
    assert account.balance == Decimal("3500.00")


def test_the_audit_row_of_an_approval_names_both_people() -> None:
    account = _account(balance="5000.00")
    requester = _manager()
    approver = _manager()
    request = _pending_payment_request(account, requester)

    approve_request(request.pk, approver=approver)

    row = AuditLog.objects.get(action="SENSITIVE_ACTION")
    assert row.actor_id == approver.pk
    assert row.changes["approved_by"] == [None, approver.pk]
    assert row.changes["requested_by"] == [None, requester.pk]
    assert str(requester.pk) in row.note
    assert str(approver.pk) in row.note


def test_a_requester_cannot_approve_their_own_request() -> None:
    account = _account()
    requester = _manager()
    request = _pending_payment_request(account, requester)

    with pytest.raises(ApprovalPermissionError):
        approve_request(request.pk, approver=requester)

    request.refresh_from_db()
    assert request.state == ApprovalRequest.State.PENDING
    assert SecurityEvent.objects.filter(event="approval_self_refused").count() == 1


def test_an_approver_without_approve_sensitive_cannot_approve() -> None:
    request = _pending_payment_request(_account(), _manager())

    with pytest.raises(ApprovalPermissionError):
        approve_request(request.pk, approver=_packer())


def test_an_approver_without_the_action_capability_cannot_approve() -> None:
    # A delivery account is granted the approval right only, not the right to
    # record a credit payment, so it may not approve one.
    RoleCapability.objects.create(
        role=User.ROLE_DELIVERY,
        capability=Capability.APPROVE_SENSITIVE,
        allowed=True,
    )
    approver = UserFactory(is_staff=True, role=User.ROLE_DELIVERY)
    request = _pending_payment_request(_account(), _manager())

    with pytest.raises(ApprovalPermissionError):
        approve_request(request.pk, approver=approver)


def test_an_already_decided_request_cannot_run_again() -> None:
    account = _account(balance="9000.00")
    request = _pending_payment_request(account, _manager(), amount="1500.00")
    approve_request(request.pk, approver=_manager())

    with pytest.raises(ApprovalStateError):
        approve_request(request.pk, approver=_manager())

    assert CreditEntry.objects.count() == 1


def test_an_expired_request_cannot_be_approved() -> None:
    account = _account()
    request = _pending_payment_request(
        account,
        _manager(),
        expires_at=timezone.now() - timedelta(minutes=1),
    )

    with pytest.raises(ApprovalExpiredError):
        approve_request(request.pk, approver=_manager())

    request.refresh_from_db()
    assert request.state == ApprovalRequest.State.EXPIRED
    assert SecurityEvent.objects.filter(event="approval_expired").count() == 1
    assert CreditEntry.objects.count() == 0


def test_a_failed_recheck_marks_the_request_failed_and_moves_nothing() -> None:
    account = _account(balance="5000.00")
    request = _pending_payment_request(account, _manager(), amount="1500.00")
    # The customer pays most of the balance another way, so the approved
    # payment is now larger than what is owed; the service refuses it.
    account.balance = Decimal("500.00")
    account.save(update_fields=["balance", "updated_at"])

    decided = approve_request(request.pk, approver=_manager())

    assert decided.state == ApprovalRequest.State.FAILED
    assert decided.failure_reason != ""
    assert CreditEntry.objects.count() == 0
    account.refresh_from_db()
    assert account.balance == Decimal("500.00")
    assert SecurityEvent.objects.filter(event="approval_failed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_approvers_run_the_action_once() -> None:
    requester = _manager()
    approver = _manager()
    account = _account(balance="5000.00")
    request = _pending_payment_request(account, requester)
    barrier = threading.Barrier(2)

    def worker() -> tuple[str, object]:
        try:
            # Both threads wait here, then call at the same moment.
            barrier.wait(timeout=10)
            return ("ok", approve_request(request.pk, approver=approver).state)
        except ApprovalError as error:
            return ("error", error)
        finally:
            connection.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(worker), pool.submit(worker)]]

    assert [kind for kind, _value in results].count("ok") == 1
    assert CreditEntry.objects.filter(account=account).count() == 1
    assert SecurityEvent.objects.filter(event="approval_approved").count() == 1
    request.refresh_from_db()
    assert request.state == ApprovalRequest.State.APPROVED


# ---------------------------------------------------------------------------
# Rejecting and expiring
# ---------------------------------------------------------------------------
def test_a_rejection_needs_a_reason() -> None:
    request = _pending_payment_request(_account(), _manager())

    with pytest.raises(ApprovalError):
        reject_request(request.pk, approver=_manager(), reason="   ")

    request.refresh_from_db()
    assert request.state == ApprovalRequest.State.PENDING


def test_a_rejection_moves_nothing() -> None:
    account = _account()
    request = _pending_payment_request(account, _manager())

    decided = reject_request(request.pk, approver=_manager(), reason="wrong amount")

    assert decided.state == ApprovalRequest.State.REJECTED
    assert decided.failure_reason == "wrong amount"
    assert decided.decided_at is not None
    assert CreditEntry.objects.count() == 0
    assert SecurityEvent.objects.filter(event="approval_rejected").count() == 1


def test_expire_requests_marks_only_past_due_requests() -> None:
    account = _account()
    old = _pending_payment_request(
        account,
        _manager(),
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    young = _pending_payment_request(account, _manager())

    assert expire_requests() == 1

    old.refresh_from_db()
    young.refresh_from_db()
    assert old.state == ApprovalRequest.State.EXPIRED
    assert young.state == ApprovalRequest.State.PENDING


def test_the_nightly_expiry_writes_one_event_per_request() -> None:
    _pending_payment_request(
        _account(),
        _manager(),
        expires_at=timezone.now() - timedelta(hours=1),
    )

    expire_requests()

    assert SecurityEvent.objects.filter(event="approval_expired").count() == 1


def test_expire_requests_leaves_a_decided_row_alone() -> None:
    account = _account()
    request = _pending_payment_request(
        account,
        _manager(),
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    request.state = ApprovalRequest.State.APPROVED
    request.save(update_fields=["state", "updated_at"])

    assert expire_requests() == 0
    request.refresh_from_db()
    assert request.state == ApprovalRequest.State.APPROVED


def test_pending_count_counts_only_waiting_requests() -> None:
    account = _account()
    _pending_payment_request(account, _manager())
    decided = _pending_payment_request(account, _manager())
    reject_request(decided.pk, approver=_manager(), reason="no")

    assert pending_count() == 1


# ---------------------------------------------------------------------------
# A retry and the owner email
# ---------------------------------------------------------------------------
def test_a_retry_of_an_approved_refund_is_not_a_new_request() -> None:
    # Only a refund is a retry of the same money (D104). A second credit
    # payment is a new action and must count towards the 24-hour sum, so the
    # subject here is a payment, not an account.
    requester = _manager()
    ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.REFUND,
        subject_type="payments.payment",
        subject_id="77",
        amount=Decimal("2500.00"),
        requester=requester,
        capability=Capability.REFUND_PAYMENTS,
        state=ApprovalRequest.State.APPROVED,
        decided_at=timezone.now(),
        executed_at=timezone.now(),
    )

    result = request_or_allow(
        actor=requester,
        kind=ApprovalRequest.Kind.REFUND,
        amount=Decimal("2500.00"),
        capability=Capability.REFUND_PAYMENTS,
        subject_type="payments.payment",
        subject_id=77,
    )

    assert result is None
    assert ApprovalRequest.objects.count() == 1


def test_the_queued_request_emails_the_owner_without_customer_data(
    django_capture_on_commit_callbacks,
) -> None:
    cache.clear()
    row = ShopSettings.load()
    row.email = "owner@example.com"
    row.save(update_fields=["email", "updated_at"])
    account = _account()
    requester = _manager()

    with django_capture_on_commit_callbacks(execute=True):
        _queued(account, requester, amount="2500.00")

    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    assert account.user.phone not in body
    assert account.user.full_name not in body
    # The requester's own phone is customer data too: the mail names nobody.
    assert requester.phone not in body
    assert "2500.00" in body


def test_the_owner_email_is_sent_once_in_ten_minutes(django_capture_on_commit_callbacks) -> None:
    cache.clear()
    row = ShopSettings.load()
    row.email = "owner@example.com"
    row.save(update_fields=["email", "updated_at"])

    with django_capture_on_commit_callbacks(execute=True):
        _queued(_account(), _manager(), amount="2500.00")
        _queued(_account(), _manager(), amount="2600.00")

    assert len(mail.outbox) == 1


@pytest.mark.skip(
    reason=(
        "Staff cannot place orders yet: place_order is only called from the customer "
        "checkout, so there is no staff-placed order to test (D104). When a staff order "
        "screen is added, give Order a nullable placed_by, set it wherever staff create "
        "an order, and refuse a refund or a cash collection by that same account."
    )
)
def test_a_staff_placed_order_cannot_be_refunded_by_the_placer() -> None:
    """The placed-by rule waits for a staff order screen (point 8 of Slice 59b)."""


def test_the_threshold_defaults_to_two_thousand_rupees() -> None:
    # Slice 59b's one invented business number; the owner can change it (D104).
    assert ShopSettings.load().sensitive_action_threshold == Decimal("2000.00")


def test_queue_request_returns_the_saved_row() -> None:
    account = _account()
    built = ApprovalRequest(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=str(account.pk),
        amount=Decimal("2500.00"),
        parameters={"account_id": account.pk},
        note="collected",
        requester=_manager(),
        capability=Capability.RECORD_CREDIT_PAYMENT,
        expires_at=timezone.now() + timedelta(hours=48),
    )

    saved = queue_request(built)

    assert saved.pk is not None
    assert SecurityEvent.objects.filter(event="approval_requested").count() == 1
