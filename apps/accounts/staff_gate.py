"""The staff area's second-factor gate and the admin probe (D103).

Two middlewares live here because both answer the same question: this request
is on the staff side of the site, so may it continue?

``StaffTwoFactorMiddleware`` runs after ``django_otp.middleware.OTPMiddleware``
and sends a signed-in but unverified staff member to the 2FA page. It also
holds the forced password change: until the new password is set, the only page
that answers is the admin password-change page.

``AdminProbeMiddleware`` answers the literal ``/admin/`` path in production
with the plain 404 page and one ``admin_probe`` event, because by then the real
admin sits at a random path from ``ADMIN_URL_PATH``.
"""

from __future__ import annotations

from urllib.parse import quote

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse
from django.views.defaults import page_not_found

from apps.accounts.staff_two_factor import (
    EVENT_ADMIN_PROBE,
    two_factor_required,
)
from apps.core.security_log import record_security_event
from apps.core.staff_paths import (
    admin_path_is_the_default,
    admin_probe_prefix,
    is_staff_path,
)

# The three second-factor pages, plus the two sign-out and sign-in pages. A
# signed-in but unverified staff member may open these and nothing else.
UNVERIFIED_PATH_NAMES = (
    "staff_2fa_verify",
    "staff_2fa_enrol",
    "staff_2fa_recovery_codes",
    "admin:logout",
    "admin:login",
)

# The pages a staff member with a pending forced password change may open.
FORCED_PASSWORD_PATH_NAMES = (
    "admin:password_change",
    "admin:password_change_done",
    "admin:logout",
    "admin:login",
)


def _allowed_paths(names: tuple[str, ...]) -> tuple[str, ...]:
    """Turn URL names into the paths this URLconf would build for them.

    A name that is not in the URLconf (a test settings module without the admin,
    for example) is skipped rather than raising: a missing page can never be
    used as a way through the gate.
    """
    paths: list[str] = []
    for name in names:
        try:
            paths.append(reverse(name))
        except NoReverseMatch:
            # A name this URLconf does not have can never be used to get through.
            continue
    return tuple(paths)


class StaffTwoFactorMiddleware:
    """Send an unverified staff member to the 2FA page, never a screen (D103)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not is_staff_path(request.path_info):
            return self.get_response(request)
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_staff:
            # A guest is handled by login_required, exactly as before.
            return self.get_response(request)
        # A forced password change applies even with the second factor off:
        # the owner handed over a first password and nobody else may use it.
        if user.must_change_password and not request.path_info.startswith(
            _allowed_paths(FORCED_PASSWORD_PATH_NAMES)
        ):
            return redirect(reverse("admin:password_change"))

        if not two_factor_required():
            return self.get_response(request)

        if not user.is_verified():
            if request.path_info.startswith(_allowed_paths(UNVERIFIED_PATH_NAMES)):
                return self.get_response(request)
            target = reverse("staff_2fa_verify")
            return redirect(f"{target}?next={quote(request.get_full_path())}")

        return self.get_response(request)


class AdminProbeMiddleware:
    """The literal ``/admin/`` is a 404 with one event once the door has moved.

    It runs before the session middleware, so a scanner's request never writes
    a session row. Only the event name is stored: no address, no path, no text
    the visitor typed (D103, decision 6).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not admin_path_is_the_default() and request.path_info.startswith(admin_probe_prefix()):
            record_security_event(EVENT_ADMIN_PROBE)
            return page_not_found(request, Http404("Not found"))
        return self.get_response(request)
