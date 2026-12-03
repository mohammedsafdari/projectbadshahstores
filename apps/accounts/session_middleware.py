"""The staff session and the shop session, kept apart (D72).

Django keeps one session for the whole site under ``SESSION_COOKIE_NAME``, so a
person signed into ``/admin/`` was signed into the shop as the same person, and
the staff screens sent a guest to the customer login. D72 already keeps a staff
account and a customer account as separate rows; this middleware gives them
separate sessions too. One browser can then be signed in to the shop as a
customer and to the admin or staff area as a staff member at the same time,
and logging out of one leaves the other alone.

A staff request reads and writes ``STAFF_SESSION_COOKIE_NAME`` instead. Every
other request is a shop request and behaves exactly like Django's own
``SessionMiddleware``.
"""

from __future__ import annotations

import time

from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpRequest, HttpResponse
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

# The two URL prefixes that belong to the staff area come from the one helper
# that reads ADMIN_URL_PATH, so moving the admin door moves this cookie with it
# (D103, decision 6). Every other path is a shop path.
from apps.core.staff_paths import staff_prefixes


class SplitSessionMiddleware(SessionMiddleware):
    """Django's session middleware, with a second cookie for the staff area (D72).

    The shop and the staff area have different logins, so they must not share
    one session. A staff request reads, writes and deletes the cookie named by
    ``STAFF_SESSION_COOKIE_NAME``; a shop request uses Django's own cookie and
    never touches the staff one. Every cookie option other than the name (age,
    path, domain, secure, httponly, samesite) comes from the shop settings, so
    one set of settings describes both cookies.
    """

    def _is_staff_request(self, request: HttpRequest) -> bool:
        """True on the admin and staff paths, false everywhere else."""
        # str.startswith accepts a tuple of prefixes, so one call tests both.
        return request.path_info.startswith(staff_prefixes())

    def _cookie_name(self, request: HttpRequest) -> str:
        """The name of the cookie this request reads and writes."""
        shop_name = settings.SESSION_COOKIE_NAME
        if self._is_staff_request(request):
            # getattr with a default: while the staff cookie name is unset, or
            # is set to the shop name, this class behaves exactly like Django's
            # own middleware.
            return str(getattr(settings, "STAFF_SESSION_COOKIE_NAME", shop_name))
        return shop_name

    def process_request(self, request: HttpRequest) -> None:
        if not self._is_staff_request(request):
            # A shop request is Django's own behaviour, untouched.
            super().process_request(request)
            return
        # COOKIES.get gives None when the cookie is absent, and SessionStore
        # reads None as "start a new, empty session".
        session_key = request.COOKIES.get(self._cookie_name(request))
        request.session = self.SessionStore(session_key)

    def process_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        if not self._is_staff_request(request):
            return super().process_response(request, response)

        # The parent method cannot be used on a staff request. It deletes the
        # cookie named SESSION_COOKIE_NAME whenever that cookie is in the
        # request and the session is empty, which here would delete the
        # customer's shop cookie. So Django's own process_response is copied
        # below, with the staff cookie name wherever Django uses the shop one.
        cookie_name = self._cookie_name(request)
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        # The type hints keep mypy happy: both are None for a cookie that
        # expires with the browser, and set otherwise.
        max_age: int | None
        expires: str | None
        need_vary_cookie: bool
        # The session is deleted only when it is entirely empty, and only its
        # own cookie goes with it.
        if cookie_name in request.COOKIES and empty:
            response.delete_cookie(
                cookie_name,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            need_vary_cookie = True
        else:
            # If the session was accessed, it must be varied on, regardless of
            # whether it was modified or will be saved.
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires_time = time.time() + max_age
                    expires = http_date(expires_time)
                # Save the session data and refresh the client cookie.
                # Skip session save for 5xx responses.
                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError as exc:
                        raise SessionInterrupted(
                            "The request's session was deleted before the "
                            "request completed. The user may have logged "
                            "out in a concurrent request, for example."
                        ) from exc
                    # After save() the key always exists; the `or ""` only
                    # satisfies the type checker, which sees a possible None.
                    session_key = request.session.session_key or ""
                    response.set_cookie(
                        cookie_name,
                        session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE,
                        httponly=settings.SESSION_COOKIE_HTTPONLY,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    # With a session cookie set, it must be varied on.
                    need_vary_cookie = True
        if need_vary_cookie:
            patch_vary_headers(response, ("Cookie",))
        return response
