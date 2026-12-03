"""The customer session's idle and absolute lifetime (D102, Slice 58).

Django gives one session cookie and one expiry. This slice makes the customer
side stricter without touching the staff cookie: 30 days idle (sliding) and 90
days absolute from the sign-in, both measured here and both written into the
session itself.

The staff side is skipped by path, because ``/admin/`` and ``/staff/`` read
``STAFF_SESSION_COOKIE_NAME`` and keep their own rules in Slice 59.
"""

from __future__ import annotations

import time
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from apps.core.staff_paths import is_staff_path

# The two session keys this module owns. ``signed_in_at`` never moves; the
# absolute check is measured from it, which is what makes it absolute.
SESSION_SIGNED_IN_AT = "signed_in_at"
SESSION_LAST_SEEN_AT = "last_seen_at"

# Thirty days idle and ninety days absolute (D102, decision 6).
IDLE_SECONDS = 30 * 24 * 60 * 60
ABSOLUTE_SECONDS = 90 * 24 * 60 * 60
# The idle clock is refreshed at most once an hour, so a busy customer does
# not write a session row on every page view.
TOUCH_SECONDS = 60 * 60

# The staff area keeps its own cookie and its own rules (D103), so the customer
# lifetime never applies to these paths. The prefixes come from the one helper
# that knows where the admin door is.

# Why a session was ended; ``""`` means it is still good.
REASON_IDLE = "idle"
REASON_ABSOLUTE = "absolute"


def _now() -> float:
    """Seconds since the epoch, read through the module so a test can patch it."""
    return time.time()


def is_staff_request(request: HttpRequest) -> bool:
    """True on the admin and staff paths, which have their own session rules."""
    return is_staff_path(request.path_info)


def has_session_cookie(request: HttpRequest) -> bool:
    """True when the browser sent a session cookie at all.

    Reading ``request.user`` or the session marks the session as used, and
    Django then adds ``Vary: Cookie`` to the response. That would make the
    cacheable pages (``robots.txt``, the sitemap, the service worker) depend
    on a cookie they never read, so a request with no session cookie is left
    alone before anything is read.
    """
    name = getattr(settings, "SESSION_COOKIE_NAME", "sessionid")
    return bool(request.COOKIES.get(name))


def mark_signed_in(request: HttpRequest) -> None:
    """Start the customer clock: both stamps now, and a 30-day cookie."""
    moment = _now()
    request.session[SESSION_SIGNED_IN_AT] = moment
    request.session[SESSION_LAST_SEEN_AT] = moment
    # ``set_expiry`` writes the expiry into the session row, so the cookie and
    # the stored row agree even after a restart.
    request.session.set_expiry(settings.SESSION_COOKIE_AGE)


def expiry_reason(request: HttpRequest, *, now: float | None = None) -> str:
    """Why this session must end, or an empty string when it may continue."""
    moment = _now() if now is None else now
    signed_in_at = request.session.get(SESSION_SIGNED_IN_AT)
    last_seen_at = request.session.get(SESSION_LAST_SEEN_AT)
    if signed_in_at is None or last_seen_at is None:
        return ""
    if moment - float(signed_in_at) >= ABSOLUTE_SECONDS:
        return REASON_ABSOLUTE
    if moment - float(last_seen_at) >= IDLE_SECONDS:
        return REASON_IDLE
    return ""


def touch(request: HttpRequest, *, now: float | None = None) -> None:
    """Move the idle clock and the cookie expiry forward, once an hour."""
    moment = _now() if now is None else now
    last_seen_at = request.session.get(SESSION_LAST_SEEN_AT)
    if last_seen_at is not None and moment - float(last_seen_at) < TOUCH_SECONDS:
        return
    request.session[SESSION_LAST_SEEN_AT] = moment
    request.session.set_expiry(settings.SESSION_COOKIE_AGE)


class CustomerSessionLifetimeMiddleware:
    """End an idle or over-age customer session before the view runs (D102).

    A signed-in customer whose session is past either limit is signed out and
    sent to the login page with ``next``, so the page they asked for is still
    one click away. The staff area is untouched.
    """

    def __init__(self, get_response):
        # Django builds the middleware once with the next layer in the chain.
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not has_session_cookie(request):
            return self.get_response(request)
        user = getattr(request, "user", None)
        applies = (
            user is not None
            and user.is_authenticated
            and not is_staff_request(request)
            and hasattr(request, "session")
            # Only a sign-in writes the stamps. A session without them (one
            # made before this slice, or by force_login in a test) is left
            # alone rather than written on its first page view, which would
            # cost a query on every cached page.
            and SESSION_SIGNED_IN_AT in request.session
        )
        if applies:
            if expiry_reason(request):
                logout(request)
                login_url = reverse("account_login")
                return redirect(f"{login_url}?next={quote(request.get_full_path())}")
            touch(request)
        return self.get_response(request)
