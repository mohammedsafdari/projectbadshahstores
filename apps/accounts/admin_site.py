"""The staff door: one admin site, one login, two factors (D103, Slice 59).

Django's admin site class is replaced through ``BadshahAdminConfig`` in
``badshahstore/apps.py``, so ``admin:`` names, ``@admin.register`` and the
admin's own migrations all keep working. This class changes three things:

* the login form also asks for a code (or a recovery code),
* a successful login starts the staff session clocks,
* the admin password-change page clears ``must_change_password`` and refreshes
  the signed-in session after the shop's session counter moves.

The username field is the phone number: ``UserManager.get_by_natural_key``
finds staff accounts only (D72), so a customer can never sign in here.
"""

from __future__ import annotations

from typing import cast

from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.admin.sites import AdminSite
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.utils.translation import gettext_lazy as _

from apps.accounts.account_security import bump_session_epoch
from apps.accounts.models import User
from apps.accounts.staff_login import (
    REASON_LOCKED,
    clear_staff_login_failures,
    find_staff_user,
    record_staff_login_failure,
    staff_login_locked,
)
from apps.accounts.staff_session import mark_staff_signed_in
from apps.accounts.staff_two_factor import (
    EVENT_SIGN_IN_FAILED,
    EVENT_SIGN_IN_LOCKED,
    EVENT_SIGN_IN_OK,
    confirmed_totp_device,
    enrolment_open,
    has_confirmed_device,
    two_factor_required,
    verify_second_factor,
)
from apps.core.ratelimit import (
    SCOPE_STAFF_LOGIN,
    STAFF_LOGIN_TRIES_PER_HOUR,
    is_limited,
    record,
)
from apps.core.security_log import record_security_event

# One sentence for every refusal: a wrong phone, a wrong password, a wrong
# code, a locked account, a closed enrolment window. The page never says which
# part was wrong (D103, decision 5).
STAFF_LOGIN_ERROR_MESSAGE = _(
    "Please check the phone number, the password and the code, then try again."
)

# The code field is asked last, so a person who mistyped the password is not
# also asked for a code they have not opened yet.
CODE_LABEL = _("Authenticator code")
RECOVERY_CODE_LABEL = _("Recovery code")


class StaffAdminAuthenticationForm(AdminAuthenticationForm):
    """The admin login: phone, password, then a code or a recovery code.

    ``AdminAuthenticationForm`` already refuses an account that is not active
    staff with the same message, so this form only adds the second factor and
    the two limits around it.
    """

    # Both fields are optional in the form because one of them is enough: a
    # person with the app types the six digits, a person who lost the phone
    # types one of the ten recovery codes.
    otp_token = forms.CharField(
        label=CODE_LABEL,
        required=False,
        max_length=12,
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}),
    )
    recovery_code = forms.CharField(
        label=RECOVERY_CODE_LABEL,
        required=False,
        max_length=32,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    error_messages = {
        **AdminAuthenticationForm.error_messages,
        # Django's own message names the username and the password; the shop
        # shows one sentence for every failure instead.
        "invalid_login": STAFF_LOGIN_ERROR_MESSAGE,
    }

    def clean(self):
        """Check the password, then the code, then start the staff clocks."""
        # The admin always passes its request; ``cast`` says so to the type
        # checker, which models the parent's attribute as optional.
        request = cast(HttpRequest, self.request)
        # The phone is read before validation so a failed attempt is counted
        # against the account it named, not only against the address.
        identifier = str(self.data.get("username") or "") if self.data else ""
        account = find_staff_user(identifier)

        # The per-IP limit counts every POST, right or wrong (D103).
        if is_limited(request, SCOPE_STAFF_LOGIN, STAFF_LOGIN_TRIES_PER_HOUR):
            record_security_event(EVENT_SIGN_IN_LOCKED, detail="address")
            raise forms.ValidationError(STAFF_LOGIN_ERROR_MESSAGE, code="staff_ip_locked")
        record(request, SCOPE_STAFF_LOGIN)

        # The per-account lock is checked before the password is compared, so a
        # locked account is refused even with the right one.
        if account is not None and staff_login_locked(account):
            record_security_event(EVENT_SIGN_IN_LOCKED, user=account.pk, detail=REASON_LOCKED)
            raise forms.ValidationError(STAFF_LOGIN_ERROR_MESSAGE, code="staff_login_locked")

        try:
            cleaned = super().clean()
        except forms.ValidationError:
            # A wrong password, an unknown phone or a customer account. The
            # parent already raised the one neutral sentence.
            self._record_failure(account, detail="password")
            raise

        user = self.get_user()

        if not two_factor_required():
            # Development and the test suite; production refuses this value.
            clear_staff_login_failures(user)
            mark_staff_signed_in(request)
            record_security_event(EVENT_SIGN_IN_OK, user=user.pk, factor="off")
            return cleaned

        token = str(cleaned.get("otp_token") or "").strip()
        recovery = str(cleaned.get("recovery_code") or "").strip()

        if has_confirmed_device(user):
            if not (token or recovery):
                self._record_failure(user, detail="missing")
                raise forms.ValidationError(STAFF_LOGIN_ERROR_MESSAGE, code="staff_code_missing")
            if not verify_second_factor(user, token=token, recovery_code=recovery):
                self._record_failure(user, detail="wrong")
                raise forms.ValidationError(STAFF_LOGIN_ERROR_MESSAGE, code="staff_code_wrong")
            device = confirmed_totp_device(user)
            if device is not None:
                # The person is not signed in yet, so ``django_otp.login``
                # cannot write the session: it needs ``request.user`` to be the
                # device's own user. Setting the attribute is the library's own
                # hook: its ``user_logged_in`` receiver copies it into the
                # session as soon as Django signs the person in (D103).
                setattr(user, "otp_device", device)  # noqa: B010 - a dynamic attribute
        elif not enrolment_open(user):
            # No device and no open window: a password alone is not enough.
            self._record_failure(user, detail="no_device")
            raise forms.ValidationError(STAFF_LOGIN_ERROR_MESSAGE, code="staff_enrol_closed")

        clear_staff_login_failures(user)
        mark_staff_signed_in(request)
        record_security_event(
            EVENT_SIGN_IN_OK,
            user=user.pk,
            factor="recovery" if recovery else ("code" if token else "password"),
        )
        return cleaned

    def _record_failure(self, account: User | None, detail: str = "") -> None:
        """Count one failed sign-in for the account that was tried, if any."""
        if account is not None:
            record_staff_login_failure(account)
        record_security_event(EVENT_SIGN_IN_FAILED, user=getattr(account, "pk", "-"), detail=detail)


class StaffAdminSite(AdminSite):
    """Django's admin, with the shop's login form and password-change hook."""

    login_form = StaffAdminAuthenticationForm

    def password_change(
        self,
        request: HttpRequest,
        extra_context: dict[str, object] | None = None,
    ) -> TemplateResponse:
        """Clear the forced-change flag after a successful change (D103).

        The admin's own view redirects only when the new password was saved, so
        a redirect is the success signal here. The shop's session counter is
        bumped and this session is refreshed, which ends every other session
        of this account while keeping the person signed in.
        """
        response = super().password_change(request, extra_context)
        user = request.user
        if request.method == "POST" and response.status_code == 302 and isinstance(user, User):
            changed = user.must_change_password
            user.must_change_password = False
            user.save(update_fields=["must_change_password", "updated_at"])
            bump_session_epoch(user)
            from django.contrib.auth import update_session_auth_hash

            update_session_auth_hash(request, user)
            if changed:
                record_security_event("staff_forced_password_done", user=user.pk)
            record_security_event("staff_password_changed", user=user.pk)
        return response
