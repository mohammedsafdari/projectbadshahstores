"""The two SMS budgets, the pause switch, the email cap and the owner alerts (D102).

The budgets count the ``OtpChallenge`` rows that were really sent, so every
test builds those rows directly with an explicit ``created_at``: that is the
one way to stand at the boundary of a rolling 24 hours.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.auth_presentation import codes_paused_message
from apps.accounts.models import OtpChallenge
from apps.accounts.otp import (
    REASON_DAILY_CAP,
    REASON_EMAIL_CAP,
    REASON_OK,
    REASON_PAUSED,
    REASON_SEND_FAILED,
    request_code,
)
from apps.accounts.sms_budget import (
    EMAIL_CODE_DAILY_CAP,
    EVENT_CEILING_REACHED,
    EVENT_CEILING_WARNING,
    check_ceiling_alerts,
    phone_code_count,
    shop_code_count,
)
from apps.core.models import ShopSettings
from apps.notifications.messages import EVENT_PLACED
from apps.notifications.models import NotificationLog
from apps.notifications.order_notices import notify_order_event
from apps.notifications.sms import SmsBackend
from apps.notifications.tests.recording import RecordingSmsBackend
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings, set_settings
from apps.orders.tests.factories import OrderFactory
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
OTHER_PHONE = "+919876543211"
RECORDING_BACKEND = "apps.notifications.tests.recording.RecordingSmsBackend"
FAILING_BACKEND = f"{__name__}.FailingOtpBackend"
SHOP_EMAIL = "shop@example.com"


class FailingOtpBackend(SmsBackend):
    """Refuse every one-time code, the way a provider outage does."""

    def send_otp(self, phone: str, code: str) -> None:
        raise RuntimeError("provider down")


@pytest.fixture(autouse=True)
def notice_environment(settings):
    """A fresh settings row, an empty cache and a recording SMS backend."""
    reset_settings()
    RecordingSmsBackend.codes.clear()
    RecordingSmsBackend.messages.clear()
    settings.SMS_BACKEND = RECORDING_BACKEND
    settings.ALLOWED_HOSTS = ["testserver"]
    yield
    RecordingSmsBackend.codes.clear()
    RecordingSmsBackend.messages.clear()
    clear_settings()


def _code(
    phone: str = PHONE,
    *,
    hours_ago: float = 2,
    channel: str = OtpChallenge.Channel.SMS,
    purpose: str = OtpChallenge.Purpose.LOGIN,
) -> OtpChallenge:
    """One challenge row that stands for a code that was really sent.

    The default is two hours old: inside the 24-hour budget, outside the hour
    and the thirty-second resend rule, so a test controls one limit at a time.
    """
    created_at = timezone.now() - timedelta(hours=hours_ago)
    return OtpChallenge.objects.create(
        phone=phone,
        purpose=purpose,
        channel=channel,
        code_hmac="0" * 64,
        created_at=created_at,
        expires_at=created_at + timedelta(minutes=5),
    )


def _send_once(phone: str = PHONE):
    """Ask for one code without sending an SMS, and return the result."""
    return request_code(phone, send=lambda code: None)


# ---------------------------------------------------------------------------
# The per-phone daily cap
# ---------------------------------------------------------------------------
def test_seven_codes_for_the_day_still_let_the_eighth_go() -> None:
    for _index in range(7):
        _code()

    result = _send_once()

    assert result.sent is True
    assert result.reason == REASON_OK


def test_eight_codes_for_the_day_refuse_the_ninth() -> None:
    for _index in range(8):
        _code()

    result = _send_once()

    assert result.sent is False
    assert result.reason == REASON_DAILY_CAP


def test_the_cap_belongs_to_one_phone_only() -> None:
    for _index in range(8):
        _code(PHONE)

    assert _send_once(OTHER_PHONE).sent is True


def test_a_code_older_than_a_day_no_longer_counts() -> None:
    for _index in range(8):
        _code(hours_ago=25)

    result = _send_once()

    assert result.sent is True
    assert phone_code_count(PHONE) == 1


def test_a_refused_request_writes_no_challenge() -> None:
    for _index in range(8):
        _code()
    before = OtpChallenge.objects.count()

    _send_once()

    assert OtpChallenge.objects.count() == before


def test_a_failed_send_does_not_count_and_can_be_tried_again(settings) -> None:
    for _index in range(7):
        _code()
    settings.SMS_BACKEND = FAILING_BACKEND

    failed = request_code(PHONE)
    # The row of a code that never arrived is deleted, so the day is still at 7.
    assert failed.reason == REASON_SEND_FAILED
    assert phone_code_count(PHONE) == 7

    assert _send_once().sent is True


# ---------------------------------------------------------------------------
# The shop-wide ceiling
# ---------------------------------------------------------------------------
def test_the_ceiling_blocks_the_request_that_would_exceed_it() -> None:
    set_settings(otp_shop_daily_ceiling=10)
    # Nine codes across other phones, so only the ceiling is in play.
    for index in range(9):
        _code(f"+9198765432{index:02d}")

    allowed = _send_once()
    blocked = _send_once(OTHER_PHONE)

    # Nine sent, the tenth allowed to reach the ceiling, the next one refused.
    assert allowed.sent is True
    assert blocked.reason == REASON_PAUSED


def test_the_ceiling_counts_every_phone() -> None:
    set_settings(otp_shop_daily_ceiling=2)
    _code(PHONE)
    _code(OTHER_PHONE)

    result = _send_once("+919876543299")

    assert result.reason == REASON_PAUSED
    assert shop_code_count() == 2


def test_the_ceiling_rolls_over_after_a_day() -> None:
    set_settings(otp_shop_daily_ceiling=2)
    _code(hours_ago=25)
    _code(hours_ago=26)

    result = _send_once()

    assert result.sent is True


# ---------------------------------------------------------------------------
# The pause switch
# ---------------------------------------------------------------------------
def test_the_pause_switch_stops_codes_at_once() -> None:
    set_settings(otp_codes_paused=True)

    result = _send_once()

    assert result.sent is False
    assert result.reason == REASON_PAUSED
    assert RecordingSmsBackend.codes == []


def test_a_paused_request_writes_no_row() -> None:
    set_settings(otp_codes_paused=True)

    _send_once()

    assert OtpChallenge.objects.count() == 0


def test_the_paused_answer_is_the_same_for_a_known_and_an_unknown_phone() -> None:
    UserFactory(phone=PHONE)
    set_settings(otp_codes_paused=True)

    known = _send_once(PHONE)
    unknown = _send_once(OTHER_PHONE)

    assert (known.sent, known.reason) == (unknown.sent, unknown.reason)
    assert known.reason == REASON_PAUSED


def test_the_paused_sentence_names_the_shop_phone() -> None:
    set_settings(otp_codes_paused=True, phone="0731 2345678")

    assert "0731 2345678" in codes_paused_message()


def test_the_paused_sentence_without_a_shop_phone_still_reads_well() -> None:
    set_settings(otp_codes_paused=True, phone="")

    message = codes_paused_message()

    assert "call the shop." in message
    assert "  " not in message


def test_the_login_page_says_codes_are_paused(settings) -> None:
    set_settings(otp_codes_paused=True, phone="0731 2345678")

    response = Client().post(reverse("account_login"), {"phone": PHONE})

    assert response.status_code == 200
    assert "0731 2345678" in response.content.decode()


def test_a_paused_shop_still_lets_a_password_login_work() -> None:
    user = UserFactory(phone=PHONE)
    user.set_password("kabuli-chana-42")
    user.save(update_fields=["password", "updated_at"])
    set_settings(otp_codes_paused=True)

    response = Client().post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": "kabuli-chana-42"},
    )

    assert response.status_code == 302
    assert response["Location"] == reverse("home")


# ---------------------------------------------------------------------------
# The email-code cap
# ---------------------------------------------------------------------------
def test_six_email_codes_stop_the_seventh() -> None:
    for _index in range(EMAIL_CODE_DAILY_CAP):
        _code(channel=OtpChallenge.Channel.EMAIL, purpose=OtpChallenge.Purpose.EMAIL_VERIFY)

    result = request_code(
        PHONE,
        purpose=OtpChallenge.Purpose.EMAIL_VERIFY,
        channel=OtpChallenge.Channel.EMAIL,
        send=lambda code: None,
    )

    assert result.reason == REASON_EMAIL_CAP


def test_the_email_cap_does_not_stop_an_sms_code() -> None:
    for _index in range(EMAIL_CODE_DAILY_CAP):
        _code(channel=OtpChallenge.Channel.EMAIL)

    assert _send_once().sent is True


def test_an_email_code_counts_toward_the_phone_cap() -> None:
    for _index in range(8):
        _code(channel=OtpChallenge.Channel.EMAIL)

    result = request_code(
        PHONE,
        purpose=OtpChallenge.Purpose.EMAIL_VERIFY,
        channel=OtpChallenge.Channel.EMAIL,
        send=lambda code: None,
    )

    assert result.reason == REASON_DAILY_CAP


# ---------------------------------------------------------------------------
# The owner's alerts
# ---------------------------------------------------------------------------
def test_the_warning_email_goes_out_at_eighty_percent(mailoutbox) -> None:
    set_settings(otp_shop_daily_ceiling=10, email=SHOP_EMAIL)
    for _index in range(8):
        _code()

    sent = check_ceiling_alerts()

    assert sent == [EVENT_CEILING_WARNING]
    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == [SHOP_EMAIL]


def test_the_warning_is_sent_once_a_day(mailoutbox) -> None:
    set_settings(otp_shop_daily_ceiling=10, email=SHOP_EMAIL)
    for _index in range(8):
        _code()

    check_ceiling_alerts()
    second = check_ceiling_alerts()

    assert second == []
    assert len(mailoutbox) == 1
    assert NotificationLog.objects.filter(event=EVENT_CEILING_WARNING).count() == 1


def test_the_reached_email_goes_out_at_the_ceiling(mailoutbox) -> None:
    set_settings(otp_shop_daily_ceiling=4, email=SHOP_EMAIL)
    for _index in range(4):
        _code()

    sent = check_ceiling_alerts()

    assert sent == [EVENT_CEILING_REACHED]
    assert len(mailoutbox) == 1


def test_nothing_is_sent_below_eighty_percent(mailoutbox) -> None:
    set_settings(otp_shop_daily_ceiling=10, email=SHOP_EMAIL)
    for _index in range(7):
        _code()

    assert check_ceiling_alerts() == []
    assert mailoutbox == []


def test_the_alert_falls_back_to_the_admins(mailoutbox, settings) -> None:
    set_settings(otp_shop_daily_ceiling=2, email="")
    settings.ADMINS = [("Owner", "owner@example.com")]
    _code()
    _code()

    check_ceiling_alerts()

    assert mailoutbox[0].to == ["owner@example.com"]


def test_a_security_line_is_written_with_numbers_only(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")
    set_settings(otp_shop_daily_ceiling=2, email=SHOP_EMAIL)
    _code()
    _code()

    check_ceiling_alerts()

    assert "event=otp_ceiling_reached" in caplog.text
    assert "count=2" in caplog.text
    assert PHONE not in caplog.text


def test_the_phone_cap_writes_a_security_line(caplog) -> None:
    caplog.set_level(logging.INFO, logger="badshah.security")
    for _index in range(8):
        _code()

    _send_once()

    assert "event=otp_phone_cap" in caplog.text
    assert "cap=8" in caplog.text
    assert PHONE not in caplog.text


# ---------------------------------------------------------------------------
# An order notice is never blocked by the OTP ceiling
# ---------------------------------------------------------------------------
def test_an_order_notice_is_not_blocked_by_the_ceiling(settings) -> None:
    settings.ORDER_SMS_ENABLED = True
    set_settings(otp_shop_daily_ceiling=1)
    _code()
    order = OrderFactory(user=UserFactory())

    notify_order_event(order.pk, EVENT_PLACED)

    assert len(RecordingSmsBackend.messages) == 1
    assert RecordingSmsBackend.messages[0][0] == order.user.phone


def test_the_ceiling_does_not_count_an_order_notice() -> None:
    set_settings(otp_shop_daily_ceiling=5)
    _code()
    order = OrderFactory(user=UserFactory())

    notify_order_event(order.pk, EVENT_PLACED)

    assert shop_code_count() == 1


# ---------------------------------------------------------------------------
# The defaults and the model
# ---------------------------------------------------------------------------
def test_the_defaults_are_the_numbers_the_slice_promised() -> None:
    row = ShopSettings.load()

    assert row.otp_phone_daily_cap == 8
    assert row.otp_shop_daily_ceiling == 300
    assert row.otp_codes_paused is False


def test_a_zero_budget_is_refused_by_the_database() -> None:
    from django.db import IntegrityError, transaction

    row = ShopSettings.load()
    with pytest.raises(IntegrityError), transaction.atomic():
        ShopSettings.objects.filter(pk=row.pk).update(otp_phone_daily_cap=0)


def test_raising_the_cap_lets_a_ninth_code_go() -> None:
    for _index in range(8):
        _code()

    set_settings(otp_phone_daily_cap=9)

    assert _send_once().sent is True
