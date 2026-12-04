"""The bulk-read alarm: a quiet export of customer records leaves a trail (D104).

A staff account with a legitimate screen can page through the credit dues list
or download the COD-and-credit report. Sixty customer records in one hour is
normal for a shop; a few hundred is not. This module counts the records a staff
member opens and writes ONE ``staff_bulk_read`` event per account per hour once
the count passes the limit.

It only records. Nothing is blocked, because a real stock-take day must not stop
work; the owner reads the event list.
"""

from __future__ import annotations

from django.core.cache import cache
from django.utils import timezone

from apps.accounts.models import User
from apps.core.security_log import record_security_event

# One event after this many customer records in one hour.
CUSTOMER_READ_LIMIT = 60

# The window the counter lives in: one hour, keyed by the clock hour as well, so
# a cache that loses a key can never let a total leak into the next hour.
WINDOW_SECONDS = 3600

EVENT_STAFF_BULK_READ = "staff_bulk_read"


def _hour_key(user: User) -> str:
    """The cache key of this account's counter for the current clock hour."""
    return f"core.bulk_read.{user.pk}.{timezone.now():%Y%m%d%H}"


def note_customer_read(user: object, count: int) -> int:
    """Count ``count`` customer records opened by this staff member.

    Returns the running hourly total. ``cache.add`` only writes when the key is
    missing, and ``cache.incr`` adds atomically, so two requests in the same
    second cannot lose a record.
    """
    if not isinstance(user, User) or not user.is_active or not user.is_staff:
        return 0
    if count <= 0:
        return 0

    key = _hour_key(user)
    # A first read in this hour sets the counter to zero, then the incr below
    # adds the real count; the timeout starts now.
    cache.add(key, 0, WINDOW_SECONDS)
    try:
        total = cache.incr(key, count)
    except ValueError:
        # The key expired between add and incr: start the hour again.
        cache.set(key, count, WINDOW_SECONDS)
        total = count

    # One event per account per hour: the flag key is set with add(), which
    # only succeeds for the first caller, and the limit is checked first so a
    # quiet hour never even writes the flag.
    if total > CUSTOMER_READ_LIMIT and cache.add(f"{key}.notified", True, WINDOW_SECONDS):
        record_security_event(
            EVENT_STAFF_BULK_READ,
            user=user,
            detail="customers",
            count=total,
        )
    return total
