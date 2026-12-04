"""Separation of duties: the one gate every sensitive action goes through (D104).

A refund, a refund marked paid by hand, a credit payment, a raised credit limit
and a stock write-off all move money or stock. The rule of this slice is that
one staff account cannot do a large one alone: at or above the shop's threshold
a second person must approve it first.

The rule lives here, not in a view, so no screen, admin action or task can
forget it. The five service functions call ``request_or_allow`` at the top of
their own transaction:

* the owner is let through and leaves one ``sensitive_action_owner`` event and
  one audit row;
* anyone else at or above the threshold, or whose sensitive actions in the last
  24 hours already add up to it, gets a PENDING ``ApprovalRequest`` instead of
  the action, and ``ApprovalRequired`` is raised so nothing is written;
* a function called with no actor (a gateway callback, the reconcile task, a
  command run by the owner on the server) is not a staff action and is not
  gated. Each caller says in a comment why that is safe.

The action itself runs later inside the approver's own request, in one
transaction, by calling the same service function with ``approval=<row>``. That
turns the gate off for exactly that call and marks the row executed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import wraps
from typing import Any

from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.capabilities import Capability, has_capability
from apps.accounts.models import User
from apps.core.models import ApprovalRequest, AuditLog, ShopSettings
from apps.core.security_log import record_security_event

logger = logging.getLogger(__name__)

# The event names of this slice (D104). They are the only strings written to
# SecurityEvent here, so the owner's event list groups them.
EVENT_APPROVAL_REQUESTED = "approval_requested"
EVENT_APPROVAL_APPROVED = "approval_approved"
EVENT_APPROVAL_REJECTED = "approval_rejected"
EVENT_APPROVAL_EXPIRED = "approval_expired"
EVENT_APPROVAL_FAILED = "approval_failed"
EVENT_APPROVAL_SELF_REFUSED = "approval_self_refused"
EVENT_SENSITIVE_ACTION_OWNER = "sensitive_action_owner"

# The audit action of every sensitive action, approved or not.
SENSITIVE_ACTION_AUDIT = "SENSITIVE_ACTION"

# A request's own window, and the window of the "already added up" rule.
APPROVAL_EXPIRY = timedelta(hours=48)
DAILY_SUM_WINDOW = timedelta(hours=24)

# At most one approval email to the owner in this many seconds.
EMAIL_COOLDOWN_SECONDS = 600
EMAIL_CACHE_KEY = "core.approvals.owner_email_sent"

ZERO = Decimal("0.00")

# One sentence a screen shows when the action became a request instead.
APPROVAL_QUEUED_MESSAGE = "This action needs a second person. It is waiting on the Approvals page."


class ApprovalError(ValueError):
    """Base error for every refusal of the approval module."""


class ApprovalRequired(ApprovalError):
    """The action was queued instead of run; the request is in ``request``."""

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__("This action needs approval from a second person.")
        self.request = request


class ApprovalNotFoundError(ApprovalError):
    """No request matches the id."""


class ApprovalStateError(ApprovalError):
    """The request is not waiting any more: decided, expired or failed."""


class ApprovalExpiredError(ApprovalStateError):
    """The 48-hour window passed before anybody decided."""


class ApprovalPermissionError(ApprovalError):
    """This person may not decide this request."""


class ApprovalFailedError(ApprovalError):
    """The approved action could not run after all; nothing was moved."""


def queued_message() -> str:
    """The plain sentence a view shows after ``ApprovalRequired`` (D104)."""
    return APPROVAL_QUEUED_MESSAGE


def _now(now: datetime | None) -> datetime:
    """The moment the caller gave, or now. One place that reads the clock."""
    return now if now is not None else timezone.now()


def threshold() -> Decimal:
    """The amount at or above which a non-owner needs approval (D104)."""
    # ``load()`` returns the one settings row, creating it with its defaults.
    return ShopSettings.load().sensitive_action_threshold


def is_owner(user: object) -> bool:
    """True for an active staff superuser or an active staff OWNER.

    ``isinstance`` narrows the type: an anonymous user, a customer or any other
    object is simply not an owner.
    """
    if not isinstance(user, User):
        return False
    if not user.is_active or not user.is_staff:
        return False
    return bool(user.is_superuser or user.role == User.ROLE_OWNER)


def _is_staff_account(user: object) -> bool:
    """True for any active staff account, owner or not."""
    return isinstance(user, User) and user.is_active and user.is_staff


def recent_sensitive_total(requester: User, *, now: datetime | None = None) -> Decimal:
    """The money this person's sensitive actions already moved in 24 hours.

    Only APPROVED rows with an execution time count, so a row that was queued,
    rejected or failed never adds to the sum. ``Sum`` returns None when no row
    matches, hence the ``or``.
    """
    moment = _now(now)
    total = ApprovalRequest.objects.filter(
        requester=requester,
        state=ApprovalRequest.State.APPROVED,
        executed_at__gte=moment - DAILY_SUM_WINDOW,
    ).aggregate(total=Sum("amount"))["total"]
    return total or ZERO


def needs_approval(requester: User, amount: Decimal, *, now: datetime | None = None) -> bool:
    """Whether this non-owner action must wait for a second person.

    Two rules, both from D104: the amount itself is at or above the threshold
    (with a threshold of zero, everything is), or this person's last 24 hours
    plus this amount reaches it, so a large payment cannot be split into small
    ones.
    """
    limit = threshold()
    if amount >= limit:
        return True
    return recent_sensitive_total(requester, now=now) + amount >= limit


def _already_approved(
    *,
    kind: str,
    subject_type: str,
    subject_id: str,
    amount: Decimal,
    now: datetime,
) -> bool:
    """True when this exact action was approved and run in the last 48 hours.

    A retry of a refund that was already approved is not a new request (D104):
    the same subject, kind and amount with an execution time is the proof.
    """
    return ApprovalRequest.objects.filter(
        kind=kind,
        subject_type=subject_type,
        subject_id=subject_id,
        amount=amount,
        state=ApprovalRequest.State.APPROVED,
        executed_at__gte=now - APPROVAL_EXPIRY,
    ).exists()


def _write_audit(
    *,
    actor: User | None,
    request_id: int | None,
    kind: str,
    subject_type: str,
    subject_id: str,
    amount: Decimal,
    note: str,
    approver: User | None = None,
    requester: User | None = None,
) -> None:
    """Write the one audit row a sensitive action leaves (D104).

    ``record_change`` is not used: it needs the old and new value of a real
    field, and this row describes an action, not a column. The row is still an
    ordinary append-only ``AuditLog`` row, written inside the same transaction.
    ``changes`` holds the amount and, when there was one, both people's ids, so
    the trail names who asked and who approved.
    """
    changes: dict[str, Any] = {"amount": [None, str(amount)]}
    if approver is not None:
        changes["approved_by"] = [None, approver.pk]
    if requester is not None:
        changes["requested_by"] = [None, requester.pk]
    if request_id is not None:
        changes["approval_request"] = [None, request_id]
    AuditLog.objects.create(
        actor=actor,
        action=SENSITIVE_ACTION_AUDIT,
        target_type=subject_type,
        target_id=subject_id,
        changes=changes,
        note=note[:200],
    )
    logger.info("Sensitive action recorded: kind=%s", kind)


def _notify_owner(request: ApprovalRequest) -> None:
    """Email the owner once when a request is created, at most every 10 minutes.

    The message carries no customer name, phone or address: the request id, the
    kind and the amount only. A mail failure is logged and never stops the
    action from being queued, because the queue is the record.
    """
    if cache.get(EMAIL_CACHE_KEY):
        return
    cache.set(EMAIL_CACHE_KEY, True, EMAIL_COOLDOWN_SECONDS)
    settings_row = ShopSettings.load()
    recipient = (settings_row.email or "").strip()
    if not recipient:
        logger.info("Approval email skipped: no shop email is set")
        return
    subject = "Badshah Stores: an action needs your approval"
    body = (
        f"Request {request.pk} ({request.get_kind_display()}) for Rs {request.amount} "
        "is waiting for approval.\n"
        "Open the Approvals page in the staff screens to approve or reject it.\n"
    )

    def send() -> None:
        # Imported inside the callback so a mail setting is only read when a
        # request really is queued.
        from django.conf import settings as django_settings

        try:
            send_mail(subject, body, django_settings.DEFAULT_FROM_EMAIL, [recipient])
        except Exception:
            # Never the address: one fixed sentence is enough to find this.
            logger.exception("Approval email failed")

    # ``on_commit`` waits until the request row is really stored, so the email
    # can never describe a row that rolled back.
    transaction.on_commit(send)


def request_or_allow(
    *,
    actor: User | None,
    kind: str,
    amount: Decimal,
    capability: str,
    subject_type: str,
    subject_id: object,
    parameters: dict[str, Any] | None = None,
    note: str = "",
    approval: ApprovalRequest | None = None,
    now: datetime | None = None,
) -> ApprovalRequest | None:
    """Decide whether this sensitive action may run now (D104).

    Returns None when the action may run: either there is no staff actor, the
    caller already holds an approved request (``approval``), the owner is
    acting, or the amount is below the threshold and under the daily sum. In
    every case where the action runs, one audit row is written and, for the
    owner, one ``sensitive_action_owner`` event.

    Raises ``ApprovalRequired`` (carrying the new PENDING row) when the action
    must wait: the caller must then write nothing at all, which it gets for free
    because the exception rolls its transaction back.
    """
    if approval is not None:
        # The action is running inside ``approve_request``: the second person
        # already decided, so the gate must not ask again.
        return None
    if actor is None:
        # A gateway callback, the reconcile task or an owner-run command is not
        # a staff action: there is nobody to approve and nobody to blame, and
        # gating it would leave money stuck for ever.
        return None
    if not _is_staff_account(actor):
        # A customer cancelling their own order is not a staff action either.
        # A suspended staff account is refused by ``has_capability`` below.
        return None

    moment = _now(now)
    value = Decimal(amount).quantize(Decimal("0.01"))
    if value < ZERO:
        raise ApprovalError("A sensitive amount cannot be negative.")
    subject = str(subject_id)

    if not has_capability(actor, capability):
        # The service refuses even when a view forgot its own guard.
        raise ApprovalPermissionError("You do not have the right to do this.")

    # Only a refund is retried against the same subject with the same amount
    # (D104). A second credit payment on one account is a new action, not a
    # retry, so it must count towards the 24-hour sum.
    if kind in (ApprovalRequest.Kind.REFUND, ApprovalRequest.Kind.REFUND_BY_HAND) and (
        _already_approved(
            kind=kind,
            subject_type=subject_type,
            subject_id=subject,
            amount=value,
            now=moment,
        )
    ):
        # A retry of an approved refund: no new request, and no second event.
        return None

    if is_owner(actor):
        # The owner acts alone (D104). The event says so, so the trail shows
        # which large actions had no second person.
        record_security_event(
            EVENT_SENSITIVE_ACTION_OWNER,
            user=actor,
            detail=kind,
            amount=str(value),
        )
        _write_audit(
            actor=actor,
            request_id=None,
            kind=kind,
            subject_type=subject_type,
            subject_id=subject,
            amount=value,
            note=note or kind,
        )
        return None

    if needs_approval(actor, value, now=moment):
        # The row is built but NOT saved here: this runs inside the caller's
        # ``transaction.atomic()``, and raising would roll a saved row back with
        # everything else. The ``queue_when_refused`` decorator on the service
        # saves it once that transaction has ended.
        request = ApprovalRequest(
            kind=kind,
            subject_type=subject_type,
            subject_id=subject,
            amount=value,
            parameters=parameters or {},
            note=(note or kind)[:200],
            requester=actor,
            capability=capability,
            state=ApprovalRequest.State.PENDING,
            expires_at=moment + APPROVAL_EXPIRY,
        )
        raise ApprovalRequired(request)

    # Below the threshold and under the daily sum: it runs now, and the row is
    # the record the 24-hour sum reads later. ``decided_at``/``executed_at`` are
    # written now because the action runs in this same transaction.
    request = ApprovalRequest.objects.create(
        kind=kind,
        subject_type=subject_type,
        subject_id=subject,
        amount=value,
        parameters=parameters or {},
        note=(note or kind)[:200],
        requester=actor,
        capability=capability,
        state=ApprovalRequest.State.APPROVED,
        decider=actor,
        decided_at=moment,
        executed_at=moment,
        expires_at=moment + APPROVAL_EXPIRY,
    )
    _write_audit(
        actor=actor,
        request_id=request.pk,
        kind=kind,
        subject_type=subject_type,
        subject_id=subject,
        amount=value,
        note=note or kind,
    )
    return request


def queue_request(request: ApprovalRequest) -> ApprovalRequest:
    """Save a refused action as a PENDING request and tell the owner (D104).

    Called by ``queue_when_refused`` after the service's transaction has rolled
    back, so the request row is not lost with it. The row, its event and the
    owner email are written in one transaction of their own.
    """
    with transaction.atomic():
        request.save()
        record_security_event(
            EVENT_APPROVAL_REQUESTED,
            user=request.requester,
            detail=request.kind,
            amount=str(request.amount),
            request_id=request.pk,
        )
        _notify_owner(request)
    return request


def queue_when_refused(func: Callable[..., Any]) -> Callable[..., Any]:
    """Turn a service's ``ApprovalRequired`` into a stored request (D104).

    The decorator is the one place that knows the row must be written after the
    service's own transaction has rolled back. It is applied to the five service
    functions that move money or stock, so no caller can lose a request.
    """

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except ApprovalRequired as error:
            # The service's atomic block has ended by now, so this save sticks.
            queue_request(error.request)
            raise

    return wrapper


def has_pending_approval(kind: str, subject_id: object) -> bool:
    """True when this subject already has a request waiting to be decided.

    The reconcile task uses it to leave alone a refund that a person asked for,
    which is what stops the nightly job from doing by itself what a second
    person has not yet approved.
    """
    return ApprovalRequest.objects.filter(
        kind=kind,
        subject_id=str(subject_id),
        state=ApprovalRequest.State.PENDING,
    ).exists()


def get_request(request_id: int) -> ApprovalRequest:
    """One request, or a clear error."""
    request = ApprovalRequest.objects.filter(pk=request_id).first()
    if request is None:
        raise ApprovalNotFoundError("Approval request not found.")
    return request


def _execute(request: ApprovalRequest, *, now: datetime) -> None:
    """Run the approved action through the service that owns it.

    Every import is inside this function: the payment, credit and inventory
    services all import this module, so a top-level import would be circular.
    Each call passes ``approval=request`` (so the gate lets it through) and the
    original requester as ``actor``, so the trail names the person who asked.
    """
    # Imported here for the reason above.
    from apps.catalog.models import ProductVariant
    from apps.credit.models import CreditAccount
    from apps.credit.services import record_payment, set_credit_limit
    from apps.inventory.services import adjust_stock, count_stock, record_damage
    from apps.payments.models import Payment, Refund
    from apps.payments.refunds import (
        ensure_refund,
        mark_refunded_by_hand,
        send_refund_later,
    )

    parameters = request.parameters or {}
    requester = request.requester
    # JSON has no integers it can trust: an id read back is any JSON value, so
    # ``int(...)`` narrows it for the database lookup and for mypy.
    payment_id = int(parameters.get("payment_id") or 0)
    refund_id = int(parameters.get("refund_id") or 0)
    account_id = int(parameters.get("account_id") or 0)
    user_id = int(parameters.get("user_id") or 0)
    variant_id = int(parameters.get("variant_id") or 0)

    if request.kind == ApprovalRequest.Kind.REFUND:
        payment = Payment.objects.filter(pk=payment_id).first()
        if payment is None:
            raise ApprovalFailedError("The payment no longer exists.")
        refund = ensure_refund(
            payment,
            kind=parameters.get("refund_kind", Refund.Kind.SHOP_CANCEL),
            actor=requester,
            approval=request,
            note=request.note,
            now=now,
        )
        if refund.amount != request.amount:
            # The amount changed between asking and approving (a fee change, a
            # second partial refund): the approval no longer covers it.
            raise ApprovalFailedError("The refund amount changed.")
        send_refund_later(refund.pk)
        return

    if request.kind == ApprovalRequest.Kind.REFUND_BY_HAND:
        refund = Refund.objects.filter(pk=refund_id).first()
        if refund is None:
            raise ApprovalFailedError("The refund no longer exists.")
        if refund.amount != request.amount:
            raise ApprovalFailedError("The refund amount changed.")
        mark_refunded_by_hand(
            refund.pk,
            actor=requester,
            note=request.note,
            approval=request,
            now=now,
        )
        return

    if request.kind == ApprovalRequest.Kind.CREDIT_PAYMENT:
        account = CreditAccount.objects.filter(pk=account_id).first()
        if account is None:
            raise ApprovalFailedError("The credit account no longer exists.")
        record_payment(
            account.user,
            Decimal(str(parameters.get("amount", "0.00"))),
            mode=parameters.get("mode", ""),
            entry_date=date.fromisoformat(str(parameters.get("entry_date"))),
            reference=parameters.get("reference", ""),
            note=parameters.get("note", ""),
            actor=requester,
            approval=request,
            now=now,
        )
        return

    if request.kind == ApprovalRequest.Kind.CREDIT_LIMIT:
        account = CreditAccount.objects.filter(pk=account_id).first()
        customer: User | None = account.user if account is not None else None
        if customer is None:
            # A first limit creates the account, so there is no row to find yet;
            # the customer id is stored next to it for exactly this case.
            customer = User.objects.filter(pk=user_id).first()
        if customer is None:
            raise ApprovalFailedError("The customer no longer exists.")
        set_credit_limit(
            customer,
            Decimal(str(parameters.get("limit", "0.00"))),
            actor=requester,
            approval=request,
        )
        return

    if request.kind == ApprovalRequest.Kind.STOCK_WRITEOFF:
        variant = ProductVariant.objects.filter(pk=variant_id).first()
        if variant is None:
            raise ApprovalFailedError("The product no longer exists.")
        movement = parameters.get("movement")
        if movement == "adjust":
            adjust_stock(
                variant=variant,
                quantity_change=Decimal(str(parameters.get("quantity_change", "0"))),
                reason=parameters.get("reason", ""),
                created_by=requester,
                approval=request,
            )
        elif movement == "damage":
            record_damage(
                variant=variant,
                quantity=Decimal(str(parameters.get("quantity", "0"))),
                reason=parameters.get("reason", ""),
                created_by=requester,
                approval=request,
            )
        elif movement == "count":
            count_stock(
                variant=variant,
                counted_quantity=Decimal(str(parameters.get("counted_quantity", "0"))),
                reason=parameters.get("reason", ""),
                created_by=requester,
                approval=request,
            )
        else:
            raise ApprovalFailedError("The stock action is unknown.")
        return

    raise ApprovalFailedError("The request kind is unknown.")


class _Refusal(Exception):
    """A refusal that must leave an event behind, raised inside a transaction.

    A security event written just before an exception would roll back with the
    transaction, so the event is recorded AFTER the block has unwound.
    """

    def __init__(
        self,
        *,
        event: str,
        error: ApprovalError,
        kind: str,
        expire: bool = False,
    ) -> None:
        super().__init__(str(error))
        self.event = event
        self.error = error
        self.kind = kind
        self.expire = expire


def _expire_after_refusal(request_id: int, *, now: datetime) -> None:
    """Store EXPIRED and its event in a transaction of their own (D104)."""
    with transaction.atomic():
        request = ApprovalRequest.objects.select_for_update().filter(pk=request_id).first()
        if request is None or request.state != ApprovalRequest.State.PENDING:
            return
        _mark_expired(request, now=now)


def approve_request(
    request_id: int,
    *,
    approver: User,
    now: datetime | None = None,
) -> ApprovalRequest:
    """Approve one request and run its action once, or mark it FAILED (D104).

    Everything happens in one transaction and under a row lock, so two
    approvers clicking at the same moment run the action once: the second one
    waits for the lock, then sees a state that is no longer PENDING and is
    refused. A refusal that must be recorded (a self-approval, an expiry) is
    re-raised after the transaction has rolled back, so its event survives.
    """
    moment = _now(now)
    try:
        return _approve_locked(request_id, approver=approver, moment=moment)
    except _Refusal as refusal:
        if refusal.expire:
            # ``_mark_expired`` already wrote ``approval_expired`` in its own
            # transaction, so this branch records nothing a second time.
            _expire_after_refusal(request_id, now=moment)
            raise refusal.error from None
        record_security_event(
            refusal.event,
            user=approver,
            detail=refusal.kind,
            request_id=request_id,
        )
        raise refusal.error from None


def _approve_locked(
    request_id: int,
    *,
    approver: User,
    moment: datetime,
) -> ApprovalRequest:
    """The locked half of ``approve_request``: decide, then run (D104)."""
    with transaction.atomic():
        # ``select_for_update`` locks this row until the transaction ends; a
        # second transaction reading it waits here instead of running the same
        # refund twice. It must be inside ``transaction.atomic()``.
        request = ApprovalRequest.objects.select_for_update().filter(pk=request_id).first()
        if request is None:
            raise ApprovalNotFoundError("Approval request not found.")
        if request.state != ApprovalRequest.State.PENDING:
            raise ApprovalStateError("This request is not waiting for approval.")

        if request.requester_id == approver.pk:
            # A second person means a second person (D104).
            raise _Refusal(
                event=EVENT_APPROVAL_SELF_REFUSED,
                error=ApprovalPermissionError("You cannot approve your own request."),
                kind=request.kind,
            )

        if not has_capability(approver, Capability.APPROVE_SENSITIVE) or not has_capability(
            approver, request.capability
        ):
            raise ApprovalPermissionError(
                "You do not hold the right to approve this kind of action."
            )

        if request.expires_at <= moment:
            raise _Refusal(
                event=EVENT_APPROVAL_EXPIRED,
                error=ApprovalExpiredError("This request expired before it was approved."),
                kind=request.kind,
                expire=True,
            )

        request.state = ApprovalRequest.State.APPROVED
        request.decider = approver
        request.decided_at = moment
        request.save(update_fields=["state", "decider", "decided_at", "updated_at"])

        try:
            # A nested atomic block: if the action fails, its own writes roll
            # back to here and the row can still be marked FAILED below.
            with transaction.atomic():
                _execute(request, now=moment)
        except Exception as error:
            # The service said no (stock gone, balance changed, order no longer
            # refundable): nothing moved, and the reason is stored in plain words.
            reason = str(error)[:200] or "The action could not run."
            request.state = ApprovalRequest.State.FAILED
            request.failure_reason = reason
            request.save(update_fields=["state", "failure_reason", "updated_at"])
            record_security_event(
                EVENT_APPROVAL_FAILED,
                user=approver,
                detail=request.kind,
                request_id=request.pk,
            )
            return request

        request.executed_at = moment
        request.save(update_fields=["executed_at", "updated_at"])
        record_security_event(
            EVENT_APPROVAL_APPROVED,
            user=approver,
            detail=request.kind,
            request_id=request.pk,
        )
        # The audit row names both people: the actor is the approver and the
        # changes carry the requester as the approver's counterpart.
        _write_audit(
            actor=approver,
            request_id=request.pk,
            kind=request.kind,
            subject_type=request.subject_type,
            subject_id=request.subject_id,
            amount=request.amount,
            note=f"Approved by {approver.pk} for requester {request.requester_id}",
            approver=approver,
            requester=request.requester,
        )
        return request


def reject_request(
    request_id: int,
    *,
    approver: User,
    reason: str,
    now: datetime | None = None,
) -> ApprovalRequest:
    """Reject one request; the reason is required (D104).

    A rejection moves nothing. The approver needs ``APPROVE_SENSITIVE``; the
    action's own capability is not required, because refusing is always safe.
    """
    cleaned = (reason or "").strip()
    if not cleaned:
        raise ApprovalError("A rejection needs a short reason.")
    moment = _now(now)
    with transaction.atomic():
        request = ApprovalRequest.objects.select_for_update().filter(pk=request_id).first()
        if request is None:
            raise ApprovalNotFoundError("Approval request not found.")
        if request.state != ApprovalRequest.State.PENDING:
            raise ApprovalStateError("This request is not waiting for approval.")
        if not has_capability(approver, Capability.APPROVE_SENSITIVE):
            raise ApprovalPermissionError("You do not hold the right to decide requests.")
        request.state = ApprovalRequest.State.REJECTED
        request.decider = approver
        request.decided_at = moment
        request.failure_reason = cleaned[:200]
        request.save(
            update_fields=["state", "decider", "decided_at", "failure_reason", "updated_at"]
        )
        record_security_event(
            EVENT_APPROVAL_REJECTED,
            user=approver,
            detail=request.kind,
            request_id=request.pk,
        )
        return request


def _mark_expired(request: ApprovalRequest, *, now: datetime) -> None:
    """Store EXPIRED on one locked request and write its event."""
    request.state = ApprovalRequest.State.EXPIRED
    request.failure_reason = "Expired before anybody decided."
    request.save(update_fields=["state", "failure_reason", "updated_at"])
    record_security_event(
        EVENT_APPROVAL_EXPIRED,
        user=request.requester,
        detail=request.kind,
        request_id=request.pk,
    )


def expire_requests(now: datetime | None = None) -> int:
    """Mark every PENDING request past its 48 hours EXPIRED; return the count.

    The nightly task calls this. A decided request is never touched, and an
    expired one can never run afterwards because ``approve_request`` refuses it.
    """
    moment = _now(now)
    expired = 0
    request_ids = list(
        ApprovalRequest.objects.filter(
            state=ApprovalRequest.State.PENDING,
            expires_at__lte=moment,
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    for request_id in request_ids:
        with transaction.atomic():
            request = ApprovalRequest.objects.select_for_update().filter(pk=request_id).first()
            if request is None or request.state != ApprovalRequest.State.PENDING:
                continue
            if request.expires_at > moment:
                continue
            _mark_expired(request, now=moment)
            expired += 1
    return expired


def pending_count() -> int:
    """How many requests are waiting, for the staff header (D104)."""
    return ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count()
