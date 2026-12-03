"""The staff session's own clocks (D103, decision 7).

The staff cookie already has its own name and its own session row (D99). This
module gives it its own lifetime: thirty minutes without a page and twelve
hours at most from the sign-in that proved the second factor. The customer
limits of D102 are untouched.

Both stamps live in the staff session, so a session made by ``force_login`` in
a test (which writes none) is left alone.
"""

from __future__ import annotations

import time
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from apps.accounts.staff_two_factor import EVENT_SESSION_ENDED
from apps.core.security_log import record_security_event
from apps.core.staff_paths import is_staff_path

# The two session keys this module owns. The signed-in stamp never moves; the
# twelve-hour check is measured from it, which is what makes it absolute.
SESSION_STAFF_SIGNED_IN_AT = "staff_signed_in_at"
SESSION_STAFF_LAST_SEEN_AT = "staff_last_seen_at"

# Thirty minutes idle and twelve hours absolute (D103).
STAFF_IDLE_SECONDS = 30 * 60
STAFF_ABSOLUTE_SECONDS = 12 * 60 * 60
# The idle clock is refreshed at most once a minute, so a busy staff page does
# not rewrite its session row on every click.
STAFF_TOUCH_SECONDS = 60

REASON_IDLE = "idle"
REASON_ABSOLUTE = "absolute"


def _now() -> float:
    """Seconds since the epoch, read through the module so a test can patch it."""
    return time.time()


def _idle_seconds() -> int:
    """The idle limit, read from the settings so one value moves both sides."""
    return int(getattr(settings, "STAFF_SESSION_IDLE_SECONDS", STAFF_IDLE_SECONDS))


def _absolute_seconds() -> int:
    """The absolute limit, measured from the sign-in that proved the code."""
    return int(getattr(settings, "STAFF_SESSION_ABSOLUTE_SECONDS", STAFF_ABSOLUTE_SECONDS))


def mark_staff_signed_in(request: HttpRequest) -> None:
    """Start the staff clocks: both stamps now, and a thirty-minute cookie."""
    moment = _now()
    request.session[SESSION_STAFF_SIGNED_IN_AT] = moment
    request.session[SESSION_STAFF_LAST_SEEN_AT] = moment
    request.session.set_expiry(_idle_seconds())


def staff_expiry_reason(request: HttpRequest, *, now: float | None = None) -> str:
    """Why this staff session must end, or an empty string when it may go on."""
    moment = _now() if now is None else now
    signed_in_at = request.session.get(SESSION_STAFF_SIGNED_IN_AT)
    last_seen_at = request.session.get(SESSION_STAFF_LAST_SEEN_AT)
    if signed_in_at is None or last_seen_at is None:
        return ""
    if moment - float(signed_in_at) >= _absolute_seconds():
        return REASON_ABSOLUTE
    if moment - float(last_seen_at) >= _idle_seconds():
        return REASON_IDLE
    return ""


def touch_staff_session(request: HttpRequest, *, now: float | None = None) -> None:
    """Move the idle clock and the cookie expiry forward, once a minute."""
    moment = _now() if now is None else now
    last_seen_at = request.session.get(SESSION_STAFF_LAST_SEEN_AT)
    if last_seen_at is not None and moment - float(last_seen_at) < STAFF_TOUCH_SECONDS:
        return
    request.session[SESSION_STAFF_LAST_SEEN_AT] = moment
    request.session.set_expiry(_idle_seconds())


class StaffSessionLifetimeMiddleware:
    """End an idle or over-age staff session before the view runs (D103).

    A session past either limit is signed out and sent to the admin login with
    ``next``, so the page the person asked for is one click away after they
    sign in again. A shop request is never touched.
    """

    def __init__(self, get_response):
        # Django builds the middleware once with the next layer in the chain.
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not is_staff_path(request.path_info):
            return self.get_response(request)
        user = getattr(request, "user", None)
        applies = (
            user is not None
            and user.is_authenticated
            and hasattr(request, "session")
            and SESSION_STAFF_SIGNED_IN_AT in request.session
        )
        if applies:
            reason = staff_expiry_reason(request)
            if reason:
                # ``detail`` is what the owner reads in the trail, so the
                # reason is stored there and not only in the log line.
                record_security_event(
                    EVENT_SESSION_ENDED, user=getattr(user, "pk", None), detail=reason
                )
                logout(request)
                login_url = reverse("admin:login")
                return redirect(f"{login_url}?next={quote(request.get_full_path())}")
            touch_staff_session(request)
        return self.get_response(request)


def staff_cookie_flags() -> dict[str, object]:
    """The three flags the staff cookie must carry, read from the settings.

    The cookie is the same one Django writes for the shop, with the staff name
    (D99), so these values come from the shared session settings. ``HttpOnly``
    keeps scripts away from it, ``Secure`` keeps it off plain HTTP, and
    ``SameSite=Lax`` still sends it when the owner clicks a link in an email;
    ``Strict`` would drop the cookie on that first click and show a login page
    to someone already signed in.
    """
    return {
        "httponly": settings.SESSION_COOKIE_HTTPONLY,
        "secure": settings.SESSION_COOKIE_SECURE,
        "samesite": settings.SESSION_COOKIE_SAMESITE,
    }
