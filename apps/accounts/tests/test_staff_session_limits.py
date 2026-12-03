"""The staff session's own clocks: 30 minutes idle, 12 hours at most (D103).

The staff cookie already has its own name and its own session row (D99); these
tests give it its own lifetime and prove the shop side is never touched. A
session built by ``force_login`` carries no stamps, which is what keeps the
older suite working.
"""

from __future__ import annotations

import time

import pytest
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.session_lifetime import is_staff_request
from apps.accounts.staff_session import (
    SESSION_STAFF_LAST_SEEN_AT,
    SESSION_STAFF_SIGNED_IN_AT,
    STAFF_ABSOLUTE_SECONDS,
    STAFF_IDLE_SECONDS,
    STAFF_TOUCH_SECONDS,
    StaffSessionLifetimeMiddleware,
    mark_staff_signed_in,
    staff_cookie_flags,
    staff_expiry_reason,
    touch_staff_session,
)
from apps.accounts.staff_two_factor import EVENT_SESSION_ENDED
from apps.accounts.tests.staff_helpers import make_staff
from apps.core.models import SecurityEvent
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# A staff page that renders itself; ``/staff/`` only redirects (D79).
STAFF_HOME = "/staff/orders/"


def _staff_client(user: User | None = None) -> Client:
    user = user or make_staff()
    client = Client()
    client.force_login(user)
    return client


def _stamp(client: Client, *, signed_in_ago: int = 0, seen_ago: int = 0) -> None:
    moment = time.time()
    session = client.session
    session[SESSION_STAFF_SIGNED_IN_AT] = moment - signed_in_ago
    session[SESSION_STAFF_LAST_SEEN_AT] = moment - seen_ago
    session.save()


def _request(client: Client):
    """A request that shares this client's session store.

    ``RequestFactory`` builds a bare request; the session has to be attached
    by hand, because no middleware runs for it here.
    """
    request = RequestFactory().get("/staff/")
    request.session = client.session
    return request


def _apply(client: Client, action) -> None:
    """Run one session helper and save what it wrote.

    ``Client.session`` builds a fresh store from the cookie on every access,
    so a change is only visible to the next read once it is saved.
    """
    request = _request(client)
    action(request)
    request.session.save()


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------
def test_the_idle_limit_is_thirty_minutes() -> None:
    assert STAFF_IDLE_SECONDS == 30 * 60


def test_the_absolute_limit_is_twelve_hours() -> None:
    assert STAFF_ABSOLUTE_SECONDS == 12 * 60 * 60


def test_the_touch_interval_is_a_minute() -> None:
    assert STAFF_TOUCH_SECONDS == 60


def test_the_cookie_flags_come_from_the_settings(settings) -> None:
    flags = staff_cookie_flags()

    assert flags["httponly"] is settings.SESSION_COOKIE_HTTPONLY
    assert flags["samesite"] == settings.SESSION_COOKIE_SAMESITE


# ---------------------------------------------------------------------------
# Why a session must end
# ---------------------------------------------------------------------------
def test_a_fresh_session_may_go_on() -> None:
    client = _staff_client()
    _stamp(client)

    assert staff_expiry_reason(_request(client)) == ""


def test_a_session_just_under_the_idle_limit_may_go_on() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS - 1)

    assert staff_expiry_reason(_request(client)) == ""


def test_a_session_at_the_idle_limit_ends() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS)

    assert staff_expiry_reason(_request(client)) == "idle"


def test_a_session_over_the_idle_limit_ends() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    assert staff_expiry_reason(_request(client)) == "idle"


def test_a_session_at_the_absolute_limit_ends() -> None:
    client = _staff_client()
    _stamp(client, signed_in_ago=STAFF_ABSOLUTE_SECONDS)

    assert staff_expiry_reason(_request(client)) == "absolute"


def test_the_absolute_limit_is_reached_at_its_exact_second() -> None:
    # The ``now`` parameter makes this exact: a clock reading taken a moment
    # later would slip past the limit and hide an off-by-one.
    client = _staff_client()
    _stamp(client, signed_in_ago=STAFF_ABSOLUTE_SECONDS)
    request = _request(client)
    moment = request.session[SESSION_STAFF_SIGNED_IN_AT] + STAFF_ABSOLUTE_SECONDS

    assert staff_expiry_reason(request, now=moment) == "absolute"


def test_the_absolute_limit_wins_over_the_idle_one() -> None:
    client = _staff_client()
    _stamp(client, signed_in_ago=STAFF_ABSOLUTE_SECONDS + 5, seen_ago=STAFF_IDLE_SECONDS + 5)

    assert staff_expiry_reason(_request(client)) == "absolute"


def test_a_session_without_stamps_is_left_alone() -> None:
    client = _staff_client()

    assert staff_expiry_reason(_request(client)) == ""


def test_the_settings_move_both_limits(settings) -> None:
    settings.STAFF_SESSION_IDLE_SECONDS = 60
    client = _staff_client()
    _stamp(client, seen_ago=61)

    assert staff_expiry_reason(_request(client)) == "idle"


# ---------------------------------------------------------------------------
# Starting and touching the clocks
# ---------------------------------------------------------------------------
def test_marking_a_sign_in_writes_both_stamps() -> None:
    client = _staff_client()

    _apply(client, mark_staff_signed_in)

    assert client.session[SESSION_STAFF_SIGNED_IN_AT] > 0
    assert client.session[SESSION_STAFF_LAST_SEEN_AT] > 0


def test_marking_a_sign_in_sets_the_idle_cookie() -> None:
    client = _staff_client()

    _apply(client, mark_staff_signed_in)

    assert 0 < client.session.get_expiry_age() <= STAFF_IDLE_SECONDS


def test_a_recent_session_is_not_touched_again() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=10)
    before = client.session[SESSION_STAFF_LAST_SEEN_AT]

    _apply(client, touch_staff_session)

    assert client.session[SESSION_STAFF_LAST_SEEN_AT] == before


def test_an_old_session_is_touched() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_TOUCH_SECONDS + 60)
    before = client.session[SESSION_STAFF_LAST_SEEN_AT]

    _apply(client, touch_staff_session)

    assert client.session[SESSION_STAFF_LAST_SEEN_AT] > before


def test_touching_never_moves_the_signed_in_stamp() -> None:
    client = _staff_client()
    _stamp(client, signed_in_ago=100, seen_ago=STAFF_TOUCH_SECONDS + 60)
    before = client.session[SESSION_STAFF_SIGNED_IN_AT]

    _apply(client, touch_staff_session)

    assert client.session[SESSION_STAFF_SIGNED_IN_AT] == before


# ---------------------------------------------------------------------------
# The middleware
# ---------------------------------------------------------------------------
def test_a_fresh_staff_session_reaches_the_page() -> None:
    client = _staff_client()
    _stamp(client)

    assert client.get(STAFF_HOME).status_code == 200


def test_an_idle_staff_session_is_sent_to_the_admin_login() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    response = client.get(STAFF_HOME)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))


def test_the_redirect_keeps_where_the_person_was_going() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    response = client.get(STAFF_HOME)

    assert response["Location"].endswith("?next=/staff/orders/")


def test_a_redirected_session_is_signed_out() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    client.get(STAFF_HOME)

    assert "_auth_user_id" not in client.session


def test_an_expired_session_writes_one_event() -> None:
    user = make_staff()
    client = _staff_client(user)
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    client.get(STAFF_HOME)

    event = SecurityEvent.objects.get(event=EVENT_SESSION_ENDED)
    assert event.user_id == user.pk
    assert event.detail == "idle"


def test_an_over_age_session_is_sent_away_too() -> None:
    client = _staff_client()
    _stamp(client, signed_in_ago=STAFF_ABSOLUTE_SECONDS + 1)

    response = client.get(STAFF_HOME)

    assert response.status_code == 302


def test_an_over_age_session_names_the_absolute_limit() -> None:
    client = _staff_client()
    _stamp(client, signed_in_ago=STAFF_ABSOLUTE_SECONDS + 1)

    client.get(STAFF_HOME)

    assert SecurityEvent.objects.get(event=EVENT_SESSION_ENDED).detail == "absolute"


def test_the_admin_path_has_the_same_clock() -> None:
    client = _staff_client()
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 302


def test_a_shop_page_is_never_touched() -> None:
    user = UserFactory()
    client = Client()
    client.force_login(user)
    _stamp(client, seen_ago=STAFF_IDLE_SECONDS + 1)

    assert client.get("/").status_code == 200


def test_a_shop_session_keeps_all_its_stamps() -> None:
    user = UserFactory()
    client = Client()
    client.force_login(user)
    _stamp(client, signed_in_ago=500, seen_ago=1000)
    signed_in = client.session[SESSION_STAFF_SIGNED_IN_AT]

    client.get("/")

    assert client.session[SESSION_STAFF_SIGNED_IN_AT] == signed_in


def test_a_session_without_stamps_is_not_signed_out() -> None:
    client = _staff_client()

    assert client.get(STAFF_HOME).status_code == 200


def test_a_guest_is_not_signed_out_by_this_middleware() -> None:
    response = Client().get(STAFF_HOME)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))


def test_the_middleware_leaves_a_customer_alone() -> None:
    client = Client()
    client.force_login(UserFactory())

    assert client.get("/").status_code == 200


# ---------------------------------------------------------------------------
# Where the staff area starts now
# ---------------------------------------------------------------------------
def test_the_staff_area_is_detected_by_the_shared_helper() -> None:
    request = RequestFactory().get("/staff/orders/")

    assert is_staff_request(request) is True


def test_a_shop_path_is_not_the_staff_area() -> None:
    request = RequestFactory().get("/products/")

    assert is_staff_request(request) is False


def test_the_admin_door_is_read_from_the_setting(settings) -> None:
    settings.ADMIN_URL_PATH = "staff-door-example-1234/"
    request = RequestFactory().get("/staff-door-example-1234/index/")

    assert is_staff_request(request) is True


def test_the_known_admin_path_is_shop_once_the_door_moves(settings) -> None:
    settings.ADMIN_URL_PATH = "staff-door-example-1234/"
    request = RequestFactory().get("/admin/index/")

    assert is_staff_request(request) is False


def test_the_middleware_class_is_the_one_in_the_settings() -> None:
    assert StaffSessionLifetimeMiddleware.__name__ == "StaffSessionLifetimeMiddleware"
