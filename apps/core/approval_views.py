"""The Approvals screen: the second pair of eyes on a large action (D104).

One page lists every PENDING request, newest first, with who asked, what, how
much and the note, plus an Approve and a Reject button. The requester sees the
state of their own requests on the same page without the buttons. The page and
both buttons need ``APPROVE_SENSITIVE``; a packer is refused with the usual 403
page, which is what the browser check in the slice expects.
"""

from __future__ import annotations

from typing import cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.capabilities import Capability
from apps.accounts.models import User
from apps.core.approvals import (
    ApprovalError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalPermissionError,
    ApprovalStateError,
    approve_request,
    reject_request,
)
from apps.core.models import ApprovalRequest
from apps.orders.staff_views import staff_required

APPROVED_MESSAGE = _("The request was approved and the action ran.")
REJECTED_MESSAGE = _("The request was rejected. Nothing was moved.")

# Every refusal the two buttons may show, as one plain sentence. The base
# ``ApprovalError`` is in the tuple too, because a reject with a blank reason
# raises it and a 500 page is not a refusal.
DECISION_ERRORS = (
    ApprovalError,
    ApprovalNotFoundError,
    ApprovalPermissionError,
    ApprovalStateError,
    ApprovalExpiredError,
)


def _rows(requests) -> list[dict[str, object]]:
    """One small dict per request, so the template only prints values."""
    return [
        {
            "request": request,
            "kind": request.get_kind_display(),
            "amount": request.amount,
            "note": request.note,
            "requester": request.requester,
            "requested_at": request.created_at,
            "expires_at": request.expires_at,
            "state": request.state,
            "state_label": request.get_state_display(),
            "subject": f"{request.subject_type} {request.subject_id}",
            "failure": request.failure_reason,
        }
        for request in requests
    ]


@staff_required(Capability.APPROVE_SENSITIVE)
@require_http_methods(["GET"])
@never_cache
def approvals_page(request: HttpRequest) -> HttpResponse:
    """The pending queue and this person's own requests (D104)."""
    user = cast(User, request.user)
    pending = (
        ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING)
        .select_related("requester")
        .order_by("-created_at", "-id")
    )
    mine = (
        ApprovalRequest.objects.filter(requester=user)
        .select_related("decider")
        .order_by("-created_at", "-id")[:20]
    )
    # One list, used for both the table and the count, so a long queue costs
    # one query and no repeated work.
    rows = _rows(pending)
    return render(
        request,
        "staff/approvals.html",
        {"rows": rows, "mine": _rows(mine), "pending_count": len(rows)},
    )


@staff_required(Capability.APPROVE_SENSITIVE)
@require_POST
@never_cache
def approve_view(request: HttpRequest, request_id: int) -> HttpResponse:
    """Approve one request; the action runs inside this request (D104)."""
    user = cast(User, request.user)
    try:
        request_row = approve_request(request_id, approver=user)
    except DECISION_ERRORS as error:
        messages.error(request, str(error))
        return redirect("staff_approvals")
    if request_row.state == ApprovalRequest.State.FAILED:
        # The second person said yes, but the world changed before it ran.
        messages.error(request, f"Nothing was moved: {request_row.failure_reason}")
    else:
        messages.success(request, APPROVED_MESSAGE)
    return redirect("staff_approvals")


@staff_required(Capability.APPROVE_SENSITIVE)
@require_POST
@never_cache
def reject_view(request: HttpRequest, request_id: int) -> HttpResponse:
    """Reject one request with a short reason (D104)."""
    user = cast(User, request.user)
    try:
        reject_request(request_id, approver=user, reason=request.POST.get("reason", ""))
    except DECISION_ERRORS as error:
        messages.error(request, str(error))
        return redirect("staff_approvals")
    messages.success(request, REJECTED_MESSAGE)
    return redirect("staff_approvals")
