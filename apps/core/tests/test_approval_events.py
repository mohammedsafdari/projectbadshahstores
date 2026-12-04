"""The security events a sensitive action and its approval leave (D104).

One row per event, readable by the owner, and never a phone number, an email
address or an order's contents. The event name is the only thing a test has to
match, so the owner's list groups them.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.accounts.capabilities import Capability
from apps.accounts.models import User
from apps.core.approvals import (
    ApprovalPermissionError,
    ApprovalRequired,
    approve_request,
    expire_requests,
    reject_request,
)
from apps.core.models import ApprovalRequest, SecurityEvent
from apps.core.security_log import SecurityLogError, record_security_event
from apps.credit.models import CreditEntry
from apps.credit.services import record_payment
from apps.credit.tests.factories import CreditAccountFactory
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _manager() -> User:
    return UserFactory(is_staff=True, role=User.ROLE_MANAGER)


def _owner() -> User:
    return UserFactory(is_staff=True, role=User.ROLE_OWNER)


def _account(balance: str = "5000.00"):
    return CreditAccountFactory(
        user=UserFactory(),
        balance=Decimal(balance),
        credit_limit=Decimal("10000.00"),
    )


def _pay(account, actor: User, amount: str) -> CreditEntry:
    return record_payment(
        account.user,
        Decimal(amount),
        mode=CreditEntry.PaymentMode.CASH,
        entry_date=timezone.localdate(),
        actor=actor,
    )


def _queue(account, requester: User, amount: str = "2500.00") -> ApprovalRequest:
    with pytest.raises(ApprovalRequired) as raised:
        _pay(account, requester, amount)
    return raised.value.request


def _pending(account, requester: User) -> ApprovalRequest:
    return ApprovalRequest.objects.create(
        kind=ApprovalRequest.Kind.CREDIT_PAYMENT,
        subject_type="credit.creditaccount",
        subject_id=str(account.pk),
        amount=Decimal("1500.00"),
        parameters={
            "account_id": account.pk,
            "amount": "1500.00",
            "mode": CreditEntry.PaymentMode.CASH,
            "entry_date": timezone.localdate().isoformat(),
            "reference": "",
            "note": "",
        },
        note="collected",
        requester=requester,
        capability=Capability.RECORD_CREDIT_PAYMENT,
        expires_at=timezone.now() + timedelta(hours=48),
    )


def test_a_queued_request_writes_approval_requested() -> None:
    _queue(_account(), _manager())

    event = SecurityEvent.objects.get(event="approval_requested")
    assert event.user_id is not None


def test_an_approval_writes_approval_approved() -> None:
    request = _pending(_account(), _manager())

    approve_request(request.pk, approver=_manager())

    assert SecurityEvent.objects.filter(event="approval_approved").count() == 1


def test_a_rejection_writes_approval_rejected() -> None:
    request = _pending(_account(), _manager())

    reject_request(request.pk, approver=_manager(), reason="wrong amount")

    assert SecurityEvent.objects.filter(event="approval_rejected").count() == 1


def test_an_expiry_writes_approval_expired() -> None:
    request = _pending(_account(), _manager())
    request.expires_at = timezone.now() - timedelta(minutes=1)
    request.save(update_fields=["expires_at", "updated_at"])

    expire_requests()

    assert SecurityEvent.objects.filter(event="approval_expired").count() == 1


def test_a_failed_action_writes_approval_failed() -> None:
    account = _account(balance="5000.00")
    request = _pending(account, _manager())
    account.balance = Decimal("100.00")
    account.save(update_fields=["balance", "updated_at"])

    approve_request(request.pk, approver=_manager())

    assert SecurityEvent.objects.filter(event="approval_failed").count() == 1


def test_a_self_approval_writes_approval_self_refused() -> None:
    requester = _manager()
    request = _pending(_account(), requester)

    with pytest.raises(ApprovalPermissionError) as raised:
        approve_request(request.pk, approver=requester)

    assert "own request" in str(raised.value)
    assert SecurityEvent.objects.filter(event="approval_self_refused").count() == 1


def test_the_owner_action_writes_sensitive_action_owner() -> None:
    _pay(_account(balance="20000.00"), _owner(), "9000.00")

    assert SecurityEvent.objects.filter(event="sensitive_action_owner").count() == 1


def test_a_full_flow_stores_no_personal_data() -> None:
    account = _account(balance="9000.00")
    requester = _manager()
    request = _queue(account, requester, amount="2500.00")
    approve_request(request.pk, approver=_manager())
    _pay(account, _owner(), "100.00")

    details = list(SecurityEvent.objects.values_list("detail", flat=True))

    assert details
    for detail in details:
        assert "@" not in detail
        assert not any(run.isdigit() and len(run) >= 6 for run in _digit_runs(detail))


def _digit_runs(text: str) -> list[str]:
    """Split a detail into its runs of digits, so a six-digit run can be found."""
    runs: list[str] = []
    current = ""
    for character in text:
        if character.isdigit():
            current += character
        else:
            if current:
                runs.append(current)
            current = ""
    if current:
        runs.append(current)
    return runs


def test_a_personal_field_name_is_refused_in_the_test_run() -> None:
    # The helper raises inside pytest, so a careless call fails the suite
    # instead of quietly writing a phone number.
    with pytest.raises(SecurityLogError):
        record_security_event("approval_requested", user=None, phone="+919876543210")


def test_a_good_event_field_is_kept() -> None:
    record_security_event("approval_requested", user=None, amount="2500.00", request_id=7)

    event = SecurityEvent.objects.get(event="approval_requested")
    assert event.detail == ""
