"""The staff second factor: devices, codes, the window and the reset (D103).

Every account that can open the admin or the staff screens proves a password
*and* a code from an authenticator app. The cryptography is the library's
(django-otp); this module only holds the rules the shop needs around it:

* the enrolment window, so a new staff account must set its app up in time,
* ten one-time recovery codes,
* one service, ``reset_staff_two_factor``, that the owner uses from the admin.

No code and no secret is ever logged or stored in a security event.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.core.audit import record_change, snapshot
from apps.core.security_log import record_security_event

# A new staff account, and an owner's reset, get this long to enrol. The
# migration gives every existing staff account 72 hours instead, because the
# owner deploys this slice and then walks each person through it (D103).
ENROL_WINDOW_HOURS = 24
EXISTING_STAFF_WINDOW_HOURS = 72

# Ten one-time codes, as the prompt and the security plan ask (D103).
RECOVERY_CODE_COUNT = 10

# The names of the durable security events this module writes. They are lower
# case with underscores, which is what ``log_security_event`` accepts.
EVENT_SIGN_IN_OK = "staff_sign_in_ok"
EVENT_SIGN_IN_FAILED = "staff_sign_in_failed"
EVENT_SIGN_IN_LOCKED = "staff_sign_in_locked"
EVENT_ENROLLED = "staff_2fa_enrolled"
EVENT_VERIFIED = "staff_2fa_verified"
EVENT_FAILED = "staff_2fa_failed"
EVENT_RECOVERY_USED = "staff_recovery_code_used"
EVENT_RECOVERY_REGENERATED = "staff_recovery_codes_regenerated"
EVENT_RESET = "staff_2fa_reset"
EVENT_SESSION_ENDED = "staff_session_ended"
EVENT_FORBIDDEN = "staff_forbidden"
EVENT_PASSWORD_CHANGED = "staff_password_changed"  # noqa: S105 - an event name
EVENT_ADMIN_PROBE = "admin_probe"
EVENT_EXPORT = "staff_export"
EVENT_COST_UPLOAD = "cost_prices_uploaded"

# The audit action the owner's reset writes (D44 keeps the log for changes).
AUDIT_RESET_ACTION = "STAFF_2FA_RESET"


def two_factor_required() -> bool:
    """True when the second factor is switched on for this run.

    The tests switch it off so the thousands of existing ``force_login`` tests
    keep working; production refuses to start with it off (D103, decision 10).
    """
    return bool(getattr(settings, "STAFF_TWO_FACTOR_REQUIRED", True))


def _totp_model():
    """The library's TOTP device model, imported where it is needed.

    The import sits inside the function so this module can be imported before
    Django's app registry is ready (settings modules and checks read it).
    """
    from django_otp.plugins.otp_totp.models import TOTPDevice

    return TOTPDevice


def _static_model():
    """The library's recovery-code device model, for the same reason."""
    from django_otp.plugins.otp_static.models import StaticDevice

    return StaticDevice


def confirmed_totp_device(user: User):
    """This account's confirmed authenticator device, or None."""
    return _totp_model().objects.filter(user=user, confirmed=True).first()


def is_verified(user) -> bool:
    """True when this session already proved the second factor.

    ``django_otp.middleware.OTPMiddleware`` puts an ``is_verified()`` method on
    ``request.user`` that answers "is a verified device attached to this
    session". ``getattr`` is used because a plain object in a unit test (or a
    request that never went through the middleware) has no such method.
    """
    checker = getattr(user, "is_verified", None)
    return bool(checker()) if callable(checker) else False


def has_confirmed_device(user: User) -> bool:
    """True once the account has proved one authenticator app."""
    return confirmed_totp_device(user) is not None


def enrolment_open(user: User, *, now=None) -> bool:
    """True while this account may still sign in to set its app up.

    ``two_factor_enrol_until`` is None for an existing staff account until the
    migration runs, and it is cleared once a device is confirmed, so a closed
    window is the normal state of a working account.
    """
    moment = now or timezone.now()
    until = user.two_factor_enrol_until
    return until is not None and moment < until


def enrolment_deadline(*, hours: int = ENROL_WINDOW_HOURS):
    """The moment an enrolment window opened now would close."""
    return timezone.now() + timedelta(hours=hours)


def open_enrolment(user: User, *, hours: int = ENROL_WINDOW_HOURS):
    """Open the enrolment window for this many hours and save it."""
    user.two_factor_enrol_until = enrolment_deadline(hours=hours)
    user.save(update_fields=["two_factor_enrol_until", "updated_at"])
    return user.two_factor_enrol_until


def close_enrolment(user: User) -> None:
    """Shut the window once the account has its device."""
    if user.two_factor_enrol_until is None:
        return
    user.two_factor_enrol_until = None
    user.save(update_fields=["two_factor_enrol_until", "updated_at"])


def pending_totp_device(user: User):
    """The unconfirmed device an enrolment page is showing, or None.

    Reusing the pending row means a customer who reloads the page sees the same
    secret instead of invalidating the one already half-typed into the app.
    """
    return _totp_model().objects.filter(user=user, confirmed=False).first()


def start_enrolment(user: User):
    """The device whose QR code the enrolment page shows."""
    device = pending_totp_device(user)
    if device is None:
        # ``name`` is only a label in the admin; the key is generated by the
        # library, so this project never invents its own cryptography.
        # ``confirmed=False`` is required: the library's default is True, and a
        # device nobody has proved must not open the admin (D103).
        device = _totp_model().objects.create(user=user, name="Authenticator app", confirmed=False)
    return device


def confirm_device(user: User, device, code: str) -> list[str] | None:
    """Mark the pending device confirmed when one code is right.

    Returns the ten new recovery codes, or None when the code was wrong. The
    caller shows the codes in that one response and never stores them.
    """
    if not device.verify_token(code):
        return None
    device.confirmed = True
    device.save(update_fields=["confirmed"])
    close_enrolment(user)
    return create_recovery_codes(user)


def verify_totp(user: User, code: str) -> bool:
    """True when this code opens any confirmed authenticator of this account."""
    for device in _totp_model().objects.filter(user=user, confirmed=True):
        # ``verify_token`` applies the library's own throttling for wrong codes
        # (D103, decision 1), which is set explicitly in the settings.
        if device.verify_token(code):
            return True
    return False


def create_recovery_codes(user: User) -> list[str]:
    """Make a fresh static device with ten one-time codes and return the codes.

    The old device is deleted first, which is what makes regenerating a real
    replacement: a code from before the call stops working.
    """
    # The code rows hang off the device through ``token_set`` (the library's
    # own ``related_name``), and ``random_token`` lives on the token model.
    from django_otp.plugins.otp_static.models import StaticToken

    static_device_model = _static_model()
    static_device_model.objects.filter(user=user).delete()
    device = static_device_model.objects.create(user=user, name="Recovery codes")
    codes: list[str] = []
    for _index in range(RECOVERY_CODE_COUNT):
        # ``random_token`` is the library's own generator; the project never
        # writes its own random string for a credential.
        code = StaticToken.random_token()
        device.token_set.create(token=code)
        codes.append(code)
    return codes


def use_recovery_code(user: User, code: str) -> bool:
    """Spend one recovery code. A second use of the same code fails.

    The token row is deleted in the same transaction as the check, so two
    requests at the same moment cannot both spend it.
    """
    token = str(code or "").strip()
    if not token:
        return False
    # StaticToken is the one-code-one-row table behind a static device; the
    # lookup walks both foreign keys in one query and locks the row it finds.
    from django_otp.plugins.otp_static.models import StaticToken

    with transaction.atomic():
        match = (
            StaticToken.objects.select_for_update().filter(device__user=user, token=token).first()
        )
        if match is None:
            return False
        # Deleting the row is what makes the code single use: the next attempt
        # finds nothing, even if the same code is typed again.
        match.delete()
        return True


def verify_second_factor(user: User, *, token: str = "", recovery_code: str = "") -> bool:
    """True when either a fresh app code or an unused recovery code is right."""
    if recovery_code:
        return use_recovery_code(user, recovery_code)
    if token:
        return verify_totp(user, token)
    return False


def reset_staff_two_factor(
    *,
    actor: User | None,
    user: User,
    hours: int = ENROL_WINDOW_HOURS,
) -> bool:
    """Remove a staff member's devices, open a new window and end their sessions.

    The owner runs this from the admin user page, or through the management
    command when the owner is the one locked out. It returns True once the
    reset is stored, so the caller can count it.
    """
    from apps.accounts.account_security import bump_session_epoch

    old = snapshot(user, ("two_factor_enrol_until",))
    with transaction.atomic():
        removed = _totp_model().objects.filter(user=user).delete()[0]
        removed += _static_model().objects.filter(user=user).delete()[0]
        user.two_factor_enrol_until = timezone.now() + timedelta(hours=hours)
        user.must_change_password = False
        user.save(update_fields=["two_factor_enrol_until", "must_change_password", "updated_at"])
        # Bumping the counter changes the session hash, so every session this
        # person has open stops working on its next request (D102).
        bump_session_epoch(user)
        record_change(
            actor=actor,
            action=AUDIT_RESET_ACTION,
            target=user,
            old=old,
            new={"two_factor_enrol_until": user.two_factor_enrol_until},
            note=f"devices removed: {removed}",
        )
    record_security_event(EVENT_RESET, user=user.pk, actor=getattr(actor, "pk", "-"), hours=hours)
    return True
