"""A short notice after every account change (D102, Slice 58).

The notice goes to the verified email. The old address is told too when the
email itself was changed, because that is the address the owner still reads.
Only when there is no verified email is one SMS sent instead, capped at three
per phone per day.

The text names what changed and the shop's phone number. It never carries a
link and never carries a code, and it is never retried: the change already
happened, so an old notice is not worth sending twice (D88).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.core.services import get_shop_settings
from apps.notifications.delivery import deliver, mask_recipient
from apps.notifications.models import NotificationLog
from apps.notifications.sms import get_sms_backend

# The five things a customer is told about. The values are also the
# NotificationLog event names, so one row says exactly what happened.
EVENT_PASSWORD_CHANGED = "PASSWORD_CHANGED"  # noqa: S105 - an event name, not a password
EVENT_PASSWORD_RESET = "PASSWORD_RESET"  # noqa: S105 - an event name, not a password
EVENT_EMAIL_CHANGED = "EMAIL_CHANGED"
EVENT_SIGNED_OUT_EVERYWHERE = "SIGNED_OUT_EVERYWHERE"
EVENT_DORMANT_SIGN_IN = "DORMANT_SIGN_IN"

SUBJECT = "Badshah Stores: your account changed"

# ``gettext_lazy`` keeps the sentence translatable; ``str()`` turns it into
# text when the notice is built.
NOTICE_SENTENCES = {
    EVENT_PASSWORD_CHANGED: _("The password on your Badshah Stores account was changed."),
    EVENT_PASSWORD_RESET: _("The password on your Badshah Stores account was reset."),
    EVENT_EMAIL_CHANGED: _("The email address on your Badshah Stores account was changed."),
    EVENT_SIGNED_OUT_EVERYWHERE: _(
        "Every other device was signed out of your Badshah Stores account."
    ),
    EVENT_DORMANT_SIGN_IN: _("Your Badshah Stores account was signed in to after a long time."),
}

SMS_NOTICES_PER_PHONE_PER_DAY = 3
NOTICE_WINDOW = timedelta(hours=24)


def _now(now: datetime | None) -> datetime:
    """The moment to measure from: the caller's value in a test, else now."""
    return now if now is not None else timezone.now()


def notice_body(event: str, shop_phone: str) -> str:
    """The one sentence a notice says, with how to reach the shop."""
    sentence = str(NOTICE_SENTENCES[event])
    contact = f"call the shop on {shop_phone}" if shop_phone else "call the shop"
    return f"{sentence}\nIf this was not you, {contact}.\n"


def sms_notices_sent(phone: str, *, now: datetime | None = None) -> int:
    """SMS notices sent to this phone in the last 24 hours.

    The send log keeps only a masked contact, so the count uses the same mask:
    the country code and the last four digits. A collision would only make the
    cap stricter for a different number with the same ending.
    """
    since = _now(now) - NOTICE_WINDOW
    hint = mask_recipient(NotificationLog.Channel.SMS, phone)
    return NotificationLog.objects.filter(
        channel=NotificationLog.Channel.SMS,
        purpose=NotificationLog.Purpose.ACCOUNT,
        recipient_hint=hint,
        created_at__gte=since,
    ).count()


def _send_mail(address: str, body: str) -> None:
    """Send the one message; ``deliver`` wants a send that returns nothing."""
    send_mail(SUBJECT, body, settings.DEFAULT_FROM_EMAIL, [address])


def _send_email(address: str, event: str, body: str) -> None:
    """Send one notice email and write its log row."""
    deliver(
        channel=NotificationLog.Channel.EMAIL,
        purpose=NotificationLog.Purpose.ACCOUNT,
        event=event,
        order_id=None,
        recipient=address,
        send=lambda: _send_mail(address, body),
    )


def _send_sms(phone: str, event: str, body: str) -> None:
    """Send one notice SMS, if the day's three are not used up."""
    deliver(
        channel=NotificationLog.Channel.SMS,
        purpose=NotificationLog.Purpose.ACCOUNT,
        event=event,
        order_id=None,
        recipient=phone,
        send=lambda: get_sms_backend().send_message(phone, body),
    )


def notify_account_change(
    user: User,
    event: str,
    *,
    old_email: str = "",
    old_email_verified: bool = False,
    now: datetime | None = None,
) -> int:
    """Tell the customer what changed; return how many notices went out.

    A verified email is the first choice. The old address is added when it was
    verified and is different, which is the email-change case. With no verified
    address at all, one SMS is sent instead, at most three a day.
    """
    shop_phone = (get_shop_settings().phone or "").strip()
    body = notice_body(event, shop_phone)

    recipients: list[str] = []
    if user.email and user.email_verified_at is not None:
        recipients.append(user.email)
    if old_email and old_email_verified and old_email not in recipients:
        recipients.append(old_email)
    for address in recipients:
        _send_email(address, event, body)
    if recipients:
        return len(recipients)

    if sms_notices_sent(user.phone, now=now) >= SMS_NOTICES_PER_PHONE_PER_DAY:
        # The cap is reached: the notice is skipped rather than sent a fourth
        # time, and the change itself is already recorded by the caller.
        return 0
    _send_sms(user.phone, event, body)
    return 1
