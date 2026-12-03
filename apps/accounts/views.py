"""Accounts app views: password login, phone login, sign-up and logout (D59, D72).

The views stay thin: the forms shape the input, ``apps.accounts.otp`` holds the
code rules and ``apps.accounts.passwords`` the password rules. Only Django's
session, messages and login/logout helpers appear here.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import login, logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.account_notices import EVENT_DORMANT_SIGN_IN, notify_account_change
from apps.accounts.auth_presentation import (
    DORMANT_CONFIRM_BUTTON,
    DORMANT_ERROR_MESSAGE,
    DORMANT_HEADING,
    DORMANT_HELP,
    DORMANT_NO_ACCOUNT_MESSAGE,
    DORMANT_SEND_BUTTON,
    DORMANT_SENT_MESSAGE,
    DORMANT_TITLE,
    IP_LIMITED_MESSAGE,
    LOGIN_ERROR_MESSAGE,
    LOGIN_LOCKED_MESSAGE,
    SEND_FAILED_MESSAGE,
    SIGNUP_DONE_MESSAGE,
    SIGNUP_EXISTS_MESSAGE,
    auth_text,
    codes_paused_message,
)
from apps.accounts.dormant import (
    clear_check,
    needs_email_check,
    pending_next,
    pending_user,
    start_check,
)
from apps.accounts.forms import (
    OtpVerifyForm,
    PasswordLoginForm,
    PhoneLoginForm,
    SignupForm,
    VerificationCodeForm,
)
from apps.accounts.models import OtpChallenge, User
from apps.accounts.otp import (
    REASON_EMAIL_CAP,
    REASON_PAUSED,
    REASON_SEND_FAILED,
    request_code,
    verify_code,
)
from apps.accounts.passwords import (
    REASON_LOCKED,
    REASON_OK,
    AccountExistsError,
    authenticate_customer_password,
    register_customer,
)
from apps.accounts.session_lifetime import mark_signed_in
from apps.accounts.step_up import record_proof
from apps.accounts.verification import claim_account_by_otp_login
from apps.accounts.verification_presentation import (
    PASSWORD_RESET_FOR_SAFETY_MESSAGE,
    WAIT_MESSAGE,
)
from apps.cart.services import merge_guest_cart
from apps.cart.stores import clear_guest_cart, read_guest_items
from apps.core.ratelimit import (
    ACCOUNT_TRIES_PER_HOUR,
    OTP_REQUESTS_PER_HOUR,
    PASSWORD_FAILURES_PER_HOUR,
    SCOPE_LOGIN,
    SCOPE_OTP,
    SCOPE_SIGNUP,
    SCOPE_VERIFY,
    SIGNUPS_PER_HOUR,
    is_limited,
    record,
)

# The phone waiting for its code, and an optional page to return to after login.
SESSION_PHONE_KEY = "otp_phone"
SESSION_NEXT_KEY = "otp_next"

RATE_LIMITED_MESSAGE = _("Too many codes requested for this number. Please try again later.")
# One generic message for a wrong code and for an account that may not use OTP,
# so the page never says whether a phone belongs to staff (D59).
CODE_ERROR_MESSAGE = _("That code is not valid. Please try again.")
# One notice for any line the merge clamped or dropped, never per item (D60).
CART_MERGE_MESSAGE = _("Some items in your cart were adjusted to what we have in stock.")


def _allowed_next(request: HttpRequest, next_url: str | None) -> str | None:
    """Return next_url only when it points at this site (no open redirects)."""
    if not next_url:
        return None
    if url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return None


def _customer_for_login(phone: str) -> User | None:
    """The customer behind a verified phone, or None when OTP login is refused.

    Only the customer account space is looked at (D72): a phone that belongs to
    a staff account gets its own separate customer account and the staff row is
    never touched. A new phone creates a MEMBER with an unusable password and
    no staff flags. A deactivated customer returns None: deactivation must not
    be bypassed by creating a fresh account on the same phone.
    """
    user = User.objects.filter(
        phone=phone,
        is_active=True,
        is_staff=False,
        is_superuser=False,
    ).first()
    if user is not None:
        return user
    # The phone may still belong to a deactivated customer; never create a new
    # active customer over it. A staff row with this phone does not block a
    # customer account, because the two spaces are separate (D72).
    if User.objects.filter(phone=phone, is_staff=False, is_superuser=False).exists():
        return None
    return User.objects.create_user(phone=phone)


def _finish_customer_login(
    request: HttpRequest,
    user: User,
    next_url: str | None,
    notice: str | None = None,
    *,
    dormant_checked: bool = False,
) -> HttpResponse:
    """Log a customer in and finish the shared steps (D72).

    The guest cart is read before ``login()`` because logging in cycles the
    session key, then it is merged and cleared. One notice covers the takeover
    message and the cart-merge notice, and the redirect honours the safe next.

    A dormant account with a verified email is stopped here and sent to one
    email-code page first (D102); ``dormant_checked`` says that page has just
    passed, so the login finishes instead of looping.
    """
    if not dormant_checked and needs_email_check(user):
        result = start_check(request, user, next_url)
        if not result.sent:
            if result.reason == REASON_PAUSED:
                messages.error(request, codes_paused_message())
            else:
                messages.error(request, WAIT_MESSAGE)
        return redirect("account_dormant")
    # Read before login(): the merge needs the guest quantities as they were
    # before Django changed the session key (D59, D60).
    guest_items = read_guest_items(request.session)
    login(request, user)
    # The customer session's two clocks start now (D102).
    mark_signed_in(request)
    # A sign-in by password or by code proves the owner for 15 minutes, which
    # is what lets a sensitive change skip the confirm page (D102).
    record_proof(request)
    if dormant_checked:
        # The long absence is told to the verified email, once.
        notify_account_change(user, EVENT_DORMANT_SIGN_IN)
    if notice is not None:
        messages.info(request, notice)
    request.session.pop(SESSION_PHONE_KEY, None)
    merge = merge_guest_cart(user, guest_items)
    clear_guest_cart(request.session)
    if merge.needs_notice:
        messages.info(request, CART_MERGE_MESSAGE)
    return redirect(next_url or "home")


@never_cache
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    """Show the password form and the code form, and start either flow (D72)."""
    # A logged-in customer does not need the page. A staff person who is in
    # /admin/ may open it: logging in as a customer replaces the session user,
    # so the two identities never share one session (D72).
    if request.user.is_authenticated and not request.user.is_staff:
        return redirect("home")

    next_url = _allowed_next(
        request,
        request.POST.get("next") or request.GET.get("next"),
    )
    method = request.POST.get("method", "otp")
    password_form = PasswordLoginForm()
    otp_form = PhoneLoginForm()

    if request.method == "POST":
        if method == "password":
            password_form = PasswordLoginForm(request.POST)
            if password_form.is_valid():
                if is_limited(request, SCOPE_LOGIN, PASSWORD_FAILURES_PER_HOUR):
                    messages.error(request, IP_LIMITED_MESSAGE)
                else:
                    login_result = authenticate_customer_password(
                        password_form.cleaned_data["identifier"],
                        password_form.cleaned_data["password"],
                    )
                    if login_result.reason == REASON_OK and login_result.user is not None:
                        return _finish_customer_login(request, login_result.user, next_url)
                    # Only a refused try counts: a success neither counts nor
                    # resets the counter (D89).
                    record(request, SCOPE_LOGIN)
                    if login_result.reason == REASON_LOCKED:
                        messages.error(request, LOGIN_LOCKED_MESSAGE)
                    else:
                        messages.error(request, LOGIN_ERROR_MESSAGE)
        else:
            # A POST without "method" is the old code form, so every existing
            # code test keeps working (D72).
            otp_form = PhoneLoginForm(request.POST)
            if otp_form.is_valid():
                phone = otp_form.cleaned_data["phone"]
                if is_limited(request, SCOPE_OTP, OTP_REQUESTS_PER_HOUR):
                    # One address may not ask for codes without end (D89).
                    messages.error(request, IP_LIMITED_MESSAGE)
                else:
                    # Counted before the code is sent, so a provider that fails
                    # cannot be tried for free.
                    record(request, SCOPE_OTP)
                    otp_result = request_code(phone)
                    if otp_result.sent:
                        request.session[SESSION_PHONE_KEY] = phone
                        if next_url is not None:
                            request.session[SESSION_NEXT_KEY] = next_url
                        else:
                            request.session.pop(SESSION_NEXT_KEY, None)
                        return redirect("account_verify")
                    if otp_result.reason == REASON_PAUSED:
                        # The owner paused codes, or the shop is at its daily
                        # ceiling: one neutral sentence with the shop's phone
                        # (D102). A password login still works.
                        messages.error(request, codes_paused_message())
                    elif otp_result.reason == REASON_SEND_FAILED:
                        # The provider refused: say so, so the customer tries
                        # again instead of waiting for a code that is not coming.
                        messages.error(request, SEND_FAILED_MESSAGE)
                    elif otp_result.reason == REASON_EMAIL_CAP:
                        messages.error(request, RATE_LIMITED_MESSAGE)
                    else:
                        # A rate-limited request is the same for known and
                        # unknown phones.
                        messages.error(request, RATE_LIMITED_MESSAGE)

    return render(
        request,
        "accounts/login.html",
        {
            # "form" stays the code form, so the old template contract and the
            # existing code tests keep working.
            "form": otp_form,
            "password_form": password_form,
            "next_url": next_url or "",
            "text": auth_text(),
        },
    )


@never_cache
@require_http_methods(["GET", "POST"])
def signup_view(request: HttpRequest) -> HttpResponse:
    """Create a customer account, log it in and send it home (D72)."""
    if request.user.is_authenticated and not request.user.is_staff:
        return redirect("home")

    next_url = _allowed_next(
        request,
        request.POST.get("next") or request.GET.get("next"),
    )
    # ``request.POST or None`` makes the form bound only on a POST; on a GET it
    # is unbound and shows empty fields.
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if is_limited(request, SCOPE_SIGNUP, SIGNUPS_PER_HOUR):
            # Only a form that would have made an account is counted, so a
            # mistyped field never uses up a neighbour's allowance (D89).
            form.add_error(None, IP_LIMITED_MESSAGE)
        else:
            record(request, SCOPE_SIGNUP)
            try:
                user = register_customer(
                    phone=form.cleaned_data["phone"],
                    email=form.cleaned_data["email"],
                    full_name=form.cleaned_data["full_name"],
                    password=form.cleaned_data["password1"],
                )
            except AccountExistsError:
                # One generic sentence: never say which of the two details matched.
                form.add_error(None, SIGNUP_EXISTS_MESSAGE)
            else:
                messages.success(request, SIGNUP_DONE_MESSAGE)
                return _finish_customer_login(request, user, next_url)

    return render(
        request,
        "accounts/signup.html",
        {"form": form, "next_url": next_url or "", "text": auth_text()},
    )


def verify_view(request: HttpRequest) -> HttpResponse:
    """Check the code and log the customer in."""
    phone = request.session.get(SESSION_PHONE_KEY)
    if not phone:
        # No code was requested in this session, so there is nothing to check.
        return redirect("account_login")

    if request.method == "POST" and is_limited(request, SCOPE_VERIFY, ACCOUNT_TRIES_PER_HOUR):
        # One address may not try codes without end (D102).
        messages.error(request, IP_LIMITED_MESSAGE)
        form = OtpVerifyForm()
    elif request.method == "POST":
        record(request, SCOPE_VERIFY)
        form = OtpVerifyForm(request.POST)
        if form.is_valid():
            result = verify_code(phone, form.cleaned_data["code"])
            if result.ok and result.phone is not None:
                user = _customer_for_login(result.phone)
                if user is not None:
                    # An OTP login proves the phone, and an account that was
                    # never verified is taken over here (D71). The flag says a
                    # usable password was cleared or an email was removed, so
                    # the customer is told.
                    claimed = claim_account_by_otp_login(user)
                    next_url = _allowed_next(
                        request,
                        request.session.pop(SESSION_NEXT_KEY, None),
                    )
                    return _finish_customer_login(
                        request,
                        user,
                        next_url,
                        str(PASSWORD_RESET_FOR_SAFETY_MESSAGE) if claimed else None,
                    )
            messages.error(request, CODE_ERROR_MESSAGE)
    else:
        form = OtpVerifyForm()

    return render(request, "accounts/verify.html", {"form": form, "phone": phone})


@never_cache
@require_http_methods(["GET", "POST"])
def dormant_view(request: HttpRequest) -> HttpResponse:
    """Check the email code of a dormant account and finish its login (D102).

    The account is held in the session by ``_finish_customer_login``, never in
    the URL, so another person cannot point this page at a different account.
    """
    user = pending_user(request)
    if user is None:
        messages.info(request, DORMANT_NO_ACCOUNT_MESSAGE)
        return redirect("account_login")

    form = VerificationCodeForm()
    if request.method == "POST" and is_limited(request, SCOPE_VERIFY, ACCOUNT_TRIES_PER_HOUR):
        messages.error(request, IP_LIMITED_MESSAGE)
    elif request.method == "POST":
        record(request, SCOPE_VERIFY)
        if request.POST.get("action") == "send":
            # A second code for the same page: the budgets still apply.
            result = start_check(request, user, pending_next(request))
            if result.sent:
                messages.info(request, DORMANT_SENT_MESSAGE)
            elif result.reason == REASON_PAUSED:
                messages.error(request, codes_paused_message())
            else:
                messages.error(request, WAIT_MESSAGE)
            return redirect("account_dormant")
        form = VerificationCodeForm(request.POST)
        if form.is_valid():
            verified = verify_code(
                user.phone,
                form.cleaned_data["code"],
                purpose=OtpChallenge.Purpose.EMAIL_VERIFY,
            )
            if verified.ok:
                # The page the customer wanted is checked again, because it
                # came through a request (D102, decision 12).
                next_url = _allowed_next(request, pending_next(request))
                clear_check(request)
                return _finish_customer_login(
                    request,
                    user,
                    next_url,
                    dormant_checked=True,
                )
            messages.error(request, DORMANT_ERROR_MESSAGE)

    return render(
        request,
        "accounts/dormant_check.html",
        {
            "form": form,
            "text": auth_text(),
            "title": str(DORMANT_TITLE),
            "heading": str(DORMANT_HEADING),
            "help": str(DORMANT_HELP),
            "send_button": str(DORMANT_SEND_BUTTON),
            "confirm_button": str(DORMANT_CONFIRM_BUTTON),
        },
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    """Log out on POST only, so a link cannot end the session by accident."""
    logout(request)
    return redirect("home")
