"""The dormant-account check at sign-in (D102, Slice 58).

An account with no sign-in for 180 days may have been left behind, or its phone
number may now belong to somebody else. A sign-in to such an account is told to
the verified email, and when a verified email exists the customer must also
enter a code sent to it. With no verified email the sign-in works as it does
today, and D102 records the leftover risk.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.http import HttpRequest
from django.utils import timezone

from apps.accounts.models import OtpChallenge, User
from apps.accounts.otp import OtpRequestResult, request_code
from apps.notifications.email_codes import send_email_code

# No sign-in for this long makes the account dormant (D102, decision 10).
DORMANT_DAYS = 180
DORMANT_AFTER = timedelta(days=DORMANT_DAYS)

# The account waiting for its email code, and the page to return to afterwards.
SESSION_DORMANT_USER = "dormant_user_id"
SESSION_DORMANT_NEXT = "dormant_next"


def _now(now: datetime | None) -> datetime:
    """The moment to measure from: the caller's value in a test, else now."""
    return now if now is not None else timezone.now()


def is_dormant(user: User, *, now: datetime | None = None) -> bool:
    """True when this account has not been signed in to for 180 days.

    A brand-new account has never signed in (``last_login`` is None), which is
    not dormancy: it is the first visit.
    """
    if user.last_login is None:
        return False
    return _now(now) - user.last_login >= DORMANT_AFTER


def needs_email_check(user: User, *, now: datetime | None = None) -> bool:
    """True when this dormant account must prove its verified email first."""
    return is_dormant(user, now=now) and bool(user.email) and user.email_verified_at is not None


def start_check(request: HttpRequest, user: User, next_url: str | None) -> OtpRequestResult:
    """Remember the account and send the one code to its verified email.

    The address is read once, before the call, so the sender always uses the
    address that was checked (D71).
    """
    request.session[SESSION_DORMANT_USER] = user.pk
    if next_url:
        request.session[SESSION_DORMANT_NEXT] = next_url
    else:
        request.session.pop(SESSION_DORMANT_NEXT, None)
    email = user.email or ""
    return request_code(
        user.phone,
        purpose=OtpChallenge.Purpose.EMAIL_VERIFY,
        channel=OtpChallenge.Channel.EMAIL,
        send=lambda code: send_email_code(email, code),
    )


def pending_user(request: HttpRequest) -> User | None:
    """The customer waiting for the dormant check, or None.

    Only an active customer account is returned: a deactivated one must not be
    signed in by finishing the check.
    """
    user_id = request.session.get(SESSION_DORMANT_USER)
    if not user_id:
        return None
    return User.objects.filter(
        pk=user_id,
        is_active=True,
        is_staff=False,
        is_superuser=False,
    ).first()


def pending_next(request: HttpRequest) -> str | None:
    """The page the customer wanted before the check started."""
    value = request.session.get(SESSION_DORMANT_NEXT)
    return str(value) if value else None


def clear_check(request: HttpRequest) -> None:
    """Forget the waiting account, after a pass or when the page is left."""
    request.session.pop(SESSION_DORMANT_USER, None)
    request.session.pop(SESSION_DORMANT_NEXT, None)
