"""The code-check lock after repeated wrong codes (D102, Slice 58).

Ten wrong codes for one phone within an hour stop every code check for that
phone for thirty minutes. The count comes from the ``attempts`` column of the
challenges created in the last hour, so it spans the challenges a new request
replaced, and it survives a restart.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import OtpChallenge, PhoneVerifyLock
from apps.core.security_log import log_security_event

# Wrong codes for one phone within ``WRONG_WINDOW`` that start the lock.
MAX_WRONG_CODES = 10
WRONG_WINDOW = timedelta(hours=1)
# How long the phone is refused for once the lock starts.
LOCK_DURATION = timedelta(minutes=30)

SECURITY_EVENT_LOCKED = "verify_locked"


def _now(now: datetime | None) -> datetime:
    """The moment to measure from: the caller's value in a test, else now."""
    return now if now is not None else timezone.now()


def wrong_code_count(phone: str, *, now: datetime | None = None) -> int:
    """Wrong codes tried for this phone in the last hour, across challenges.

    ``Sum("attempts")`` adds the counter of every challenge that is still in
    the window, so a code that was replaced by a newer one still counts.
    ``or 0`` turns the ``None`` of an empty sum into zero.
    """
    since = _now(now) - WRONG_WINDOW
    total = OtpChallenge.objects.filter(phone=phone, created_at__gte=since).aggregate(
        total=Sum("attempts")
    )["total"]
    return int(total or 0)


def is_locked(phone: str, *, now: datetime | None = None) -> bool:
    """True while this phone's code checks are refused."""
    row = PhoneVerifyLock.objects.filter(phone=phone).first()
    return row is not None and row.locked_until > _now(now)


def lock_phone(phone: str, *, now: datetime | None = None) -> PhoneVerifyLock:
    """Start or restart the thirty-minute lock for this phone."""
    moment = _now(now)
    row, created = PhoneVerifyLock.objects.get_or_create(
        phone=phone,
        defaults={"locked_until": moment + LOCK_DURATION},
    )
    if not created and row.locked_until <= moment:
        row.locked_until = moment + LOCK_DURATION
        # ``updated_at`` is named explicitly: auto_now only moves when the
        # field is part of update_fields (D44).
        row.save(update_fields=["locked_until", "updated_at"])
    return row


def lock_after_wrong_code(phone: str, *, now: datetime | None = None) -> bool:
    """Lock the phone once it has tried ten wrong codes in the hour."""
    moment = _now(now)
    count = wrong_code_count(phone, now=moment)
    if count < MAX_WRONG_CODES:
        return False
    lock_phone(phone, now=moment)
    # The count only: the phone number itself is never written to a log.
    minutes = int(LOCK_DURATION.total_seconds() // 60)
    log_security_event(SECURITY_EVENT_LOCKED, count=count, minutes=minutes)
    return True
