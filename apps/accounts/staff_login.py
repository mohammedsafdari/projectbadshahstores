"""The staff password-and-code throttle (D103, decision 5).

Five wrong tries in fifteen minutes lock that staff account for fifteen
minutes, counted in the cache exactly like the customer password lock (D72),
but under its own key prefix so one lock can never move the other. The answer
is the same for every failure, which is what keeps an attacker from learning
whether a phone, a password or a code was the wrong part.
"""

from __future__ import annotations

from django.core.cache import cache

from apps.accounts.models import User
from apps.core.phone import normalise_phone

# Five wrong passwords or codes, then fifteen minutes of refusal (D103).
STAFF_LOGIN_MAX_FAILURES = 5
STAFF_LOGIN_LOCK_SECONDS = 15 * 60

# The prefix keeps this counter apart from the customer's ``password-login``.
CACHE_KEY_PREFIX = "staff-login"

REASON_OK = "ok"
REASON_WRONG = "wrong"
REASON_LOCKED = "locked"


def _cache_key(user: User) -> str:
    """One counter per staff account: ``staff-login:user:<pk>``."""
    return f"{CACHE_KEY_PREFIX}:user:{user.pk}"


def staff_login_locked(user: User) -> bool:
    """Whether this account has used up its five wrong tries."""
    return cache.get(_cache_key(user), 0) >= STAFF_LOGIN_MAX_FAILURES


def record_staff_login_failure(user: User) -> int:
    """Count one wrong try and return the new count.

    ``cache.add`` only sets the key when it is missing, so the window starts at
    the first failure and later failures never extend it.
    """
    key = _cache_key(user)
    cache.add(key, 0, STAFF_LOGIN_LOCK_SECONDS)
    try:
        return int(cache.incr(key))
    except ValueError:
        # The key expired between add and incr: start a fresh window rather
        # than raise in the middle of a login.
        cache.set(key, 1, STAFF_LOGIN_LOCK_SECONDS)
        return 1


def clear_staff_login_failures(user: User) -> None:
    """Forget the count after a complete sign-in."""
    cache.delete(_cache_key(user))


def find_staff_user(identifier: str) -> User | None:
    """The active staff account for this phone, or None.

    ``normalise_phone`` refuses text that is not a phone number, and a staff
    account is the only row this may return (D72 keeps the two spaces apart).
    """
    try:
        phone = normalise_phone(str(identifier or "").strip())
    except ValueError:
        return None
    return User.objects.filter(is_active=True, phone=phone, is_staff=True).first()
