"""The two SMS budgets, the email-code cap and the pause switch (D102, Slice 58).

Both budgets count the ``OtpChallenge`` rows that were really sent, so a
restart, a second worker or a cleared cache cannot reset them. A challenge row
is deleted when the provider refuses the code (D89), which is why the count is
"really sent" and not "asked for".

Order notices never pass through this module: they follow a real order and are
only counted in the report, so the OTP ceiling never stops one.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from apps.accounts.models import OtpChallenge
from apps.core.security_log import log_security_event
from apps.core.services import get_shop_settings
from apps.notifications.delivery import deliver
from apps.notifications.models import NotificationLog

# The window both budgets and the email cap are counted over.
BUDGET_WINDOW = timedelta(hours=24)

# Email codes sent to one address in 24 hours (D102, decision 11). It is a
# constant, not a shop setting: it is a cost guard a customer never needs to
# raise, unlike the two budgets the owner can change.
EMAIL_CODE_DAILY_CAP = 6

# Why a code was not sent. The views turn these into one neutral sentence each.
BLOCKED_PAUSED = "paused"
BLOCKED_CEILING = "ceiling"
BLOCKED_PHONE_CAP = "phone_cap"
BLOCKED_EMAIL_CAP = "email_cap"

# The percent of the ceiling at which the owner is told, before it is reached.
WARNING_PERCENT = 80

# The notification-log events (upper case, like every stored event) and the
# security-log names (lower case, like every security event).
EVENT_CEILING_WARNING = "OTP_CEILING_WARNING"
EVENT_CEILING_REACHED = "OTP_CEILING_REACHED"
SECURITY_EVENT_CEILING_WARNING = "otp_ceiling_warning"
SECURITY_EVENT_CEILING_REACHED = "otp_ceiling_reached"
SECURITY_EVENT_PHONE_CAP = "otp_phone_cap"

ALERT_SUBJECT = "Badshah Stores: login code budget"


def _now(now: datetime | None) -> datetime:
    """The moment to measure from: the caller's value in a test, else now."""
    return now if now is not None else timezone.now()


def phone_code_count(
    phone: str,
    *,
    channel: str | None = None,
    now: datetime | None = None,
) -> int:
    """Codes sent to one phone in the rolling 24 hours.

    ``channel`` narrows the count to SMS or email; without it, every code for
    the phone counts against the daily cap.
    """
    since = _now(now) - BUDGET_WINDOW
    query = OtpChallenge.objects.filter(phone=phone, created_at__gte=since)
    if channel is not None:
        query = query.filter(channel=channel)
    return query.count()


def shop_code_count(*, now: datetime | None = None) -> int:
    """Codes sent by the whole shop in the rolling 24 hours."""
    since = _now(now) - BUDGET_WINDOW
    return OtpChallenge.objects.filter(created_at__gte=since).count()


def budget_refusal(
    phone: str,
    *,
    channel: str = OtpChallenge.Channel.SMS,
    now: datetime | None = None,
) -> str:
    """The reason a code must not be sent now, or an empty string.

    The pause switch comes first: when the owner has stopped codes, nothing
    else matters. Then the shop's ceiling, then the one phone's daily cap.
    """
    row = get_shop_settings()
    moment = _now(now)
    if row.otp_codes_paused:
        return BLOCKED_PAUSED
    if shop_code_count(now=moment) >= row.otp_shop_daily_ceiling:
        return BLOCKED_CEILING
    if phone_code_count(phone, now=moment) >= row.otp_phone_daily_cap:
        # One security line for the hit, with numbers only: never the phone.
        log_security_event(
            SECURITY_EVENT_PHONE_CAP,
            count=phone_code_count(phone, now=moment),
            cap=row.otp_phone_daily_cap,
        )
        return BLOCKED_PHONE_CAP
    if channel == OtpChallenge.Channel.EMAIL:
        sent = phone_code_count(phone, channel=OtpChallenge.Channel.EMAIL, now=moment)
        if sent >= EMAIL_CODE_DAILY_CAP:
            return BLOCKED_EMAIL_CAP
    return ""


def alert_recipient() -> str:
    """The address an owner alert goes to: the shop's, else ``ADMINS``.

    ``settings.ADMINS`` is Django's own list of ``(name, email)`` pairs, so the
    second item is the address. An empty result means there is nowhere to send.
    """
    row = get_shop_settings()
    if row.email:
        return row.email
    admins = getattr(settings, "ADMINS", ())
    return str(admins[0][1]) if admins else ""


def _already_alerted_today(event: str, *, now: datetime) -> bool:
    """True when this alert was already sent today (one per kind per day).

    The notification log is the record: a row written today for this event
    means the owner has been told, so the next request stays quiet.
    """
    local = timezone.localtime(_now(now))
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return NotificationLog.objects.filter(
        purpose=NotificationLog.Purpose.STAFF,
        event=event,
        created_at__gte=day_start,
    ).exists()


def _send_mail(recipient: str, body: str) -> None:
    """Send the one message; ``deliver`` wants a send that returns nothing."""
    send_mail(ALERT_SUBJECT, body, settings.DEFAULT_FROM_EMAIL, [recipient])


def _send_alert(event: str, count: int, ceiling: int, recipient: str) -> None:
    """Send the one email and write its log row; never raise."""
    body = (
        f"The shop has sent {count} login codes in the last 24 hours.\n"
        f"The daily ceiling is {ceiling}.\n\n"
        "You can raise the ceiling or pause codes under Shop settings in the admin.\n"
    )
    deliver(
        channel=NotificationLog.Channel.EMAIL,
        purpose=NotificationLog.Purpose.STAFF,
        event=event,
        order_id=None,
        recipient=recipient,
        send=lambda: _send_mail(recipient, body),
    )


def check_ceiling_alerts(*, now: datetime | None = None) -> list[str]:
    """Send the 80% and 100% alerts when they are due, and return their names.

    It is called after a code went out, so the count includes the one just
    sent. Each alert is sent at most once a day per kind.
    """
    row = get_shop_settings()
    moment = _now(now)
    count = shop_code_count(now=moment)
    ceiling = row.otp_shop_daily_ceiling
    if ceiling <= 0 or count * 100 < ceiling * WARNING_PERCENT:
        return []

    reached = count >= ceiling
    event = EVENT_CEILING_REACHED if reached else EVENT_CEILING_WARNING
    security_event = SECURITY_EVENT_CEILING_REACHED if reached else SECURITY_EVENT_CEILING_WARNING
    if _already_alerted_today(event, now=moment):
        return []

    recipient = alert_recipient()
    if recipient:
        _send_alert(event, count, ceiling, recipient)
    # The line carries numbers only: no phone, no address, no customer id.
    log_security_event(security_event, count=count, ceiling=ceiling)
    return [event]
