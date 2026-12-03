"""Forgot-password, reset and the logged-in account pages (D73).

The pages stay thin: the forms shape the input, ``password_reset`` holds the
reset rules and ``passwords`` the lock. Every page is ``noindex`` (the
templates) and never cached.
"""

from __future__ import annotations

from typing import cast

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.account_notices import (
    EVENT_EMAIL_CHANGED,
    EVENT_PASSWORD_CHANGED,
    EVENT_SIGNED_OUT_EVERYWHERE,
    notify_account_change,
)
from apps.accounts.account_security import bump_session_epoch, sign_out_everywhere
from apps.accounts.auth_presentation import (
    ACCOUNT_NAME_FALLBACK,
    ADD_EMAIL_LINK,
    CHANGE_EMAIL_LINK,
    CHANGE_PASSWORD_LINK,
    CURRENT_PASSWORD_WRONG_MESSAGE,
    EMAIL_PAGE_HEADING_ADD,
    EMAIL_PAGE_HEADING_CHANGE,
    EMAIL_REMOVED_MESSAGE,
    EMAIL_SAVED_MESSAGE,
    EMAIL_UNCHANGED_MESSAGE,
    EMAIL_UNUSABLE_MESSAGE,
    FORGOT_SENT_MESSAGE,
    IP_LIMITED_MESSAGE,
    LOGIN_LOCKED_MESSAGE,
    PASSWORD_CHANGED_MESSAGE,
    PASSWORD_PAGE_HEADING_CHANGE,
    PASSWORD_PAGE_HEADING_SET,
    PASSWORD_SAVED_MESSAGE,
    RESET_CODE_ERROR_MESSAGE,
    RESET_NEED_REQUEST_MESSAGE,
    SEND_FAILED_MESSAGE,
    SET_PASSWORD_LINK,
    SIGN_OUT_EVERYWHERE_HELP,
    SIGN_OUT_EVERYWHERE_LINK,
    SIGNED_OUT_EVERYWHERE_MESSAGE,
    STEP_UP_CONFIRM_BUTTON,
    STEP_UP_ERROR_MESSAGE,
    STEP_UP_HEADING,
    STEP_UP_HELP,
    STEP_UP_SEND_BUTTON,
    STEP_UP_SENT_MESSAGE,
    STEP_UP_TITLE,
    auth_text,
    codes_paused_message,
)
from apps.accounts.forms import (
    ChangeEmailForm,
    ChangePasswordForm,
    ForgotPasswordForm,
    ResetPasswordForm,
    VerificationCodeForm,
)
from apps.accounts.models import OtpChallenge, User
from apps.accounts.otp import REASON_PAUSED, REASON_SEND_FAILED, request_code, verify_code
from apps.accounts.password_reset import (
    CHANNEL_EMAIL,
    CHANNEL_PHONE,
    SESSION_RESET_CHANNEL,
    SESSION_RESET_PHONE,
    confirm_password_reset,
    request_password_reset,
)
from apps.accounts.passwords import (
    clear_login_failures,
    find_customer,
    login_locked,
    record_login_failure,
)
from apps.accounts.step_up import (
    clear_proof,
    has_recent_proof,
    record_proof,
    step_up_redirect,
)
from apps.accounts.verification import invalidate_email_codes
from apps.accounts.verification_presentation import (
    BANNER_EMAIL,
    BANNER_PHONE,
    WAIT_MESSAGE,
    mask_email,
    mask_phone,
)
from apps.core.ratelimit import (
    ACCOUNT_TRIES_PER_HOUR,
    OTP_REQUESTS_PER_HOUR,
    SCOPE_ACCOUNT_EMAIL,
    SCOPE_ACCOUNT_PASSWORD,
    SCOPE_OTP,
    SCOPE_RESET,
    SCOPE_STEP_UP,
    is_limited,
    record,
)
from apps.core.redirects import safe_next_url
from apps.core.security_log import log_security_event

LOGIN_URL = reverse_lazy("account_login")


@never_cache
@require_http_methods(["GET", "POST"])
def forgot_password(request: HttpRequest) -> HttpResponse:
    """Ask for a reset code by phone or email (D73).

    A known account, an unknown one and a rate-limited request all get the same
    answer: the same message and the same redirect.
    """
    form = ForgotPasswordForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        identifier = form.cleaned_data["identifier"]
        if is_limited(request, SCOPE_OTP, OTP_REQUESTS_PER_HOUR):
            # Nothing is sent, but the answer stays the same neutral page. The
            # session holds no phone, exactly like an unknown address (D59).
            request.session[SESSION_RESET_PHONE] = ""
            request.session[SESSION_RESET_CHANNEL] = (
                CHANNEL_EMAIL if "@" in identifier else CHANNEL_PHONE
            )
            messages.error(request, IP_LIMITED_MESSAGE)
        else:
            record(request, SCOPE_OTP)
            result = request_password_reset(identifier)
            # Only these two values ever enter the session.
            request.session[SESSION_RESET_PHONE] = result.phone
            request.session[SESSION_RESET_CHANNEL] = result.channel
        messages.info(request, FORGOT_SENT_MESSAGE)
        return redirect("account_reset_password")
    return render(
        request,
        "accounts/forgot_password.html",
        {"form": form, "text": auth_text()},
    )


@never_cache
@require_http_methods(["GET", "POST"])
def reset_password(request: HttpRequest) -> HttpResponse:
    """Enter the code and the new password, then go back to the login (D73)."""
    phone = request.session.get(SESSION_RESET_PHONE)
    channel = request.session.get(SESSION_RESET_CHANNEL)
    # An empty phone is still a real request (an unknown email); only a request
    # that never happened has no keys at all.
    if phone is None or channel not in (CHANNEL_PHONE, CHANNEL_EMAIL):
        messages.info(request, RESET_NEED_REQUEST_MESSAGE)
        return redirect("account_forgot_password")

    # The found customer only feeds the similarity validator; the service
    # repeats the lookup and is the only writer.
    user = find_customer(phone) if phone else None
    form = ResetPasswordForm(request.POST or None, user=user)
    if request.method == "POST" and is_limited(request, SCOPE_RESET, ACCOUNT_TRIES_PER_HOUR):
        # One address may not guess reset codes without end (D102).
        messages.error(request, IP_LIMITED_MESSAGE)
    elif request.method == "POST" and form.is_valid():
        record(request, SCOPE_RESET)
        outcome = confirm_password_reset(
            phone=phone,
            channel=channel,
            code=form.cleaned_data["code"],
            new_password=form.cleaned_data["new_password1"],
        )
        if not outcome.ok:
            # The same sentence for a wrong, expired, used or unknown code.
            messages.error(request, RESET_CODE_ERROR_MESSAGE)
        else:
            request.session.pop(SESSION_RESET_PHONE, None)
            request.session.pop(SESSION_RESET_CHANNEL, None)
            messages.success(request, PASSWORD_CHANGED_MESSAGE)
            if outcome.email_removed:
                messages.info(request, EMAIL_REMOVED_MESSAGE)
            return redirect("account_login")

    return render(
        request,
        "accounts/reset_password.html",
        {"form": form, "text": auth_text()},
    )


@login_required(login_url=LOGIN_URL)
@require_http_methods(["GET"])
@never_cache
def account_home(request: HttpRequest) -> HttpResponse:
    """The customer's account home with the masked contacts and links (D73)."""
    # login_required has already refused a guest; the cast only tells mypy.
    user = cast(User, request.user)
    has_email = bool(user.email)
    return render(
        request,
        "accounts/account_home.html",
        {
            "text": auth_text(),
            "account_name": user.full_name or str(ACCOUNT_NAME_FALLBACK),
            "masked_phone": mask_phone(user.phone),
            "masked_email": mask_email(user.email) if user.email else "",
            "phone_verified": user.phone_verified_at is not None,
            "email_verified": user.email_verified_at is not None,
            "has_email": has_email,
            "show_verify_phone": user.phone_verified_at is None,
            "show_verify_email": has_email and user.email_verified_at is None,
            "verify_phone_label": str(BANNER_PHONE),
            "verify_email_label": str(BANNER_EMAIL),
            "password_link": (
                str(SET_PASSWORD_LINK)
                if not user.has_usable_password()
                else str(CHANGE_PASSWORD_LINK)
            ),
            "email_link": str(CHANGE_EMAIL_LINK) if has_email else str(ADD_EMAIL_LINK),
            "orders_url": reverse("order_list"),
            "addresses_url": reverse("address_list"),
            "verify_phone_url": reverse("account_verify_phone"),
            "verify_email_url": reverse("account_verify_email"),
            "password_url": reverse("account_password"),
            "email_url": reverse("account_email"),
            # "Sign out everywhere" is one button on this page (D102).
            "sign_out_everywhere_url": reverse("account_sign_out_everywhere"),
            "sign_out_everywhere_label": str(SIGN_OUT_EVERYWHERE_LINK),
            "sign_out_everywhere_help": str(SIGN_OUT_EVERYWHERE_HELP),
        },
    )


@login_required(login_url=LOGIN_URL)
@require_http_methods(["GET", "POST"])
@never_cache
def account_password(request: HttpRequest) -> HttpResponse:
    """Set a first password, or change an existing one (D73)."""
    user = cast(User, request.user)
    require_current = user.has_usable_password()
    form = ChangePasswordForm(
        request.POST or None,
        user=user,
        require_current=require_current,
    )

    # A locked account is refused before its current password is checked, so a
    # correct password cannot bypass the throttle.
    if request.method == "POST" and is_limited(
        request, SCOPE_ACCOUNT_PASSWORD, ACCOUNT_TRIES_PER_HOUR
    ):
        # One address may not guess a customer's password without end (D102).
        messages.error(request, IP_LIMITED_MESSAGE)
    elif request.method == "POST" and not has_recent_proof(request):
        # A password change controls the account, so a stolen session must
        # prove itself first (D102, decision 8).
        return step_up_redirect(request)
    elif request.method == "POST" and require_current and login_locked(user):
        messages.error(request, LOGIN_LOCKED_MESSAGE)
    elif request.method == "POST" and form.is_valid():
        record(request, SCOPE_ACCOUNT_PASSWORD)
        if require_current and not user.check_password(form.cleaned_data["current_password"]):
            record_login_failure(user)
            messages.error(request, CURRENT_PASSWORD_WRONG_MESSAGE)
        else:
            user.set_password(form.cleaned_data["new_password1"])
            user.save(update_fields=["password", "updated_at"])
            # A new password ends every other session: the epoch is part of
            # the session hash, so the others become invalid (D102).
            bump_session_epoch(user)
            # Without this the session still holds the old hash and the
            # customer would be logged out on the next request.
            update_session_auth_hash(request, user)
            clear_login_failures(user)
            # The proof has been used; a second change needs a fresh one.
            clear_proof(request)
            log_security_event("password_changed", user=user.pk)
            notify_account_change(user, EVENT_PASSWORD_CHANGED)
            messages.success(request, PASSWORD_SAVED_MESSAGE)
            return redirect("account_home")

    return render(
        request,
        "accounts/account_password.html",
        {
            "form": form,
            "text": auth_text(),
            "require_current": require_current,
            "heading": str(
                PASSWORD_PAGE_HEADING_CHANGE if require_current else PASSWORD_PAGE_HEADING_SET
            ),
        },
    )


@login_required(login_url=LOGIN_URL)
@require_http_methods(["GET", "POST"])
@never_cache
def account_email(request: HttpRequest) -> HttpResponse:
    """Add or change the email address and send the customer to verify it (D73)."""
    user = cast(User, request.user)
    require_current = user.has_usable_password()
    # The address on the account is pre-filled, so the customer edits it
    # instead of retyping it.
    form = ChangeEmailForm(
        request.POST or None,
        initial={"email": user.email or ""},
        require_current=require_current,
    )

    if request.method == "POST" and is_limited(
        request, SCOPE_ACCOUNT_EMAIL, ACCOUNT_TRIES_PER_HOUR
    ):
        messages.error(request, IP_LIMITED_MESSAGE)
    elif request.method == "POST" and not has_recent_proof(request):
        # The email address can reset the account, so it needs the same proof
        # as a password change (D102).
        return step_up_redirect(request)
    elif request.method == "POST" and require_current and login_locked(user):
        messages.error(request, LOGIN_LOCKED_MESSAGE)
    elif request.method == "POST" and form.is_valid():
        record(request, SCOPE_ACCOUNT_EMAIL)
        if require_current and not user.check_password(form.cleaned_data["current_password"]):
            record_login_failure(user)
            messages.error(request, CURRENT_PASSWORD_WRONG_MESSAGE)
        else:
            new_email = form.cleaned_data["email"]
            # Read the old address and its state BEFORE the change, so the
            # notice can still reach the address the owner reads (D102).
            old_email = user.email or ""
            old_email_verified = user.email_verified_at is not None
            if new_email == (user.email or ""):
                messages.info(request, EMAIL_UNCHANGED_MESSAGE)
                return redirect("account_email")
            # Another active customer may not take the address; a staff account
            # is a separate space and does not count (D72).
            taken = (
                User.objects.filter(
                    is_staff=False,
                    is_superuser=False,
                    is_active=True,
                    email=new_email,
                )
                .exclude(pk=user.pk)
                .exists()
            )
            if taken:
                messages.error(request, EMAIL_UNUSABLE_MESSAGE)
            else:
                user.email = new_email
                user.email_verified_at = None
                user.save(update_fields=["email", "email_verified_at", "updated_at"])
                # A code asked for the old address must not verify the new one.
                invalidate_email_codes(user)
                log_security_event("email_changed", user=user.pk)
                notify_account_change(
                    user,
                    EVENT_EMAIL_CHANGED,
                    old_email=old_email,
                    old_email_verified=old_email_verified,
                )
                messages.success(request, EMAIL_SAVED_MESSAGE)
                return redirect("account_verify_email")

    heading = EMAIL_PAGE_HEADING_CHANGE if user.email else EMAIL_PAGE_HEADING_ADD
    return render(
        request,
        "accounts/account_email.html",
        {
            "form": form,
            "text": auth_text(),
            "require_current": require_current,
            "heading": str(heading),
        },
    )


@login_required(login_url=LOGIN_URL)
@require_http_methods(["GET", "POST"])
@never_cache
def account_step_up(request: HttpRequest) -> HttpResponse:
    """One short "confirm it is you" page before a sensitive change (D102).

    The page sends a code to the account's own phone and checks it, then sends
    the customer back to the page that needed the proof. The destination is
    read from ``next`` and checked like every other redirect.
    """
    user = cast(User, request.user)
    next_url = safe_next_url(
        request,
        request.POST.get("next") or request.GET.get("next"),
    )
    form = VerificationCodeForm()

    if request.method == "POST" and is_limited(request, SCOPE_STEP_UP, ACCOUNT_TRIES_PER_HOUR):
        messages.error(request, IP_LIMITED_MESSAGE)
    elif request.method == "POST":
        record(request, SCOPE_STEP_UP)
        if request.POST.get("action") == "send":
            if is_limited(request, SCOPE_OTP, OTP_REQUESTS_PER_HOUR):
                messages.error(request, IP_LIMITED_MESSAGE)
            else:
                record(request, SCOPE_OTP)
                result = request_code(user.phone, purpose=OtpChallenge.Purpose.STEP_UP)
                if result.sent:
                    messages.info(request, STEP_UP_SENT_MESSAGE)
                elif result.reason == REASON_PAUSED:
                    messages.error(request, codes_paused_message())
                elif result.reason == REASON_SEND_FAILED:
                    messages.error(request, SEND_FAILED_MESSAGE)
                else:
                    messages.error(request, WAIT_MESSAGE)
            target = reverse("account_step_up")
            if next_url:
                return redirect(f"{target}?next={next_url}")
            return redirect(target)

        form = VerificationCodeForm(request.POST)
        if form.is_valid():
            verified = verify_code(
                user.phone,
                form.cleaned_data["code"],
                purpose=OtpChallenge.Purpose.STEP_UP,
            )
            if verified.ok:
                record_proof(request)
                log_security_event("step_up_passed", user=user.pk)
                return redirect(next_url or "account_home")
            # A wrong code is the one thing worth a security line here.
            log_security_event("step_up_failed", user=user.pk)
            messages.error(request, STEP_UP_ERROR_MESSAGE)

    return render(
        request,
        "accounts/step_up.html",
        {
            "form": form,
            "text": auth_text(),
            "title": str(STEP_UP_TITLE),
            "heading": str(STEP_UP_HEADING),
            "help": str(STEP_UP_HELP),
            "send_button": str(STEP_UP_SEND_BUTTON),
            "confirm_button": str(STEP_UP_CONFIRM_BUTTON),
            "next_url": next_url or "",
        },
    )


@login_required(login_url=LOGIN_URL)
@require_POST
@never_cache
def account_sign_out_everywhere(request: HttpRequest) -> HttpResponse:
    """Sign out every other device of this customer and keep this one (D102)."""
    user = cast(User, request.user)
    sign_out_everywhere(request, user)
    notify_account_change(user, EVENT_SIGNED_OUT_EVERYWHERE)
    messages.success(request, SIGNED_OUT_EVERYWHERE_MESSAGE)
    return redirect("account_home")
