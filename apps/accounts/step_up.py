"""The recent-proof check before a sensitive change (D102, Slice 58).

Setting a first password, changing the password and adding or changing the
email all control the account, so they need a proof from the last fifteen
minutes: the current password when the account has one, or a code to the
verified phone. A sign-in by password or by code records the proof, because
the customer typed one of those two things at that moment.

A customer without a recent proof is sent to one short page, which asks for a
code and then returns to the page they wanted.
"""

from __future__ import annotations

import time
from urllib.parse import quote

from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

# A proof counts for fifteen minutes (D102, decision 8).
STEP_UP_SECONDS = 15 * 60

# When the proof was made, and for which account, so a proof cannot follow a
# change of user inside one browser session.
SESSION_STEP_UP_AT = "step_up_at"
SESSION_STEP_UP_USER = "step_up_user_id"

# The account whose step-up code is waiting, so the page knows whom to check.
SESSION_STEP_UP_PHONE = "step_up_phone"


def _now() -> float:
    """Seconds since the epoch, read through the module so a test can patch it."""
    return time.time()


def has_recent_proof(request: HttpRequest, *, now: float | None = None) -> bool:
    """True when this session proved the account owner in the last 15 minutes."""
    moment = _now() if now is None else now
    made_at = request.session.get(SESSION_STEP_UP_AT)
    user_id = request.session.get(SESSION_STEP_UP_USER)
    if made_at is None or user_id is None:
        return False
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or user.pk != user_id:
        return False
    return moment - float(made_at) < STEP_UP_SECONDS


def record_proof(request: HttpRequest, *, now: float | None = None) -> None:
    """Remember that this session just proved the account owner."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return
    request.session[SESSION_STEP_UP_AT] = _now() if now is None else now
    request.session[SESSION_STEP_UP_USER] = user.pk


def clear_proof(request: HttpRequest) -> None:
    """Forget the proof: called after a password change or a reset."""
    for key in (SESSION_STEP_UP_AT, SESSION_STEP_UP_USER, SESSION_STEP_UP_PHONE):
        request.session.pop(key, None)


def step_up_redirect(request: HttpRequest) -> HttpResponse:
    """Send the customer to the confirm page, with the page they wanted.

    The destination is quoted into ``next`` and checked again when it is used,
    so it can never become an open redirect.
    """
    target = reverse("account_step_up")
    return redirect(f"{target}?next={quote(request.get_full_path())}")
