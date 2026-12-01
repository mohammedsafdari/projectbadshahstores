"""The staff session and the shop session kept apart (D72, Slice 56j).

Every test switches the split on with ``override_settings``, because the test
settings deliberately use one cookie name so the older ``force_login`` tests
keep working. The staff person signs in through the real admin login form, so
the cookie under test is the one the server sets, not one a test wrote.
"""

from __future__ import annotations

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import User
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

STAFF_COOKIE = "staffsessionid"
SHOP_COOKIE = "sessionid"
STAFF_PHONE = "+919876543220"
STAFF_PASSWORD = "StaffPass1"


def _staff_owner() -> User:
    """A staff account with the OWNER role, which always passes the matrix (D75)."""
    return User.objects.create_user(
        phone=STAFF_PHONE,
        password=STAFF_PASSWORD,
        is_staff=True,
        role=User.ROLE_OWNER,
    )


def _admin_login(client: Client) -> HttpResponse:
    """Sign the staff owner in through the real admin login form."""
    return client.post(
        reverse("admin:login"),
        {"username": STAFF_PHONE, "password": STAFF_PASSWORD, "next": "/admin/"},
    )


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_the_admin_login_sets_only_the_staff_cookie() -> None:
    _staff_owner()

    response = _admin_login(Client())

    # It proves the admin login writes its own cookie and never the shop's.
    assert STAFF_COOKIE in response.cookies
    assert SHOP_COOKIE not in response.cookies


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_the_staff_session_opens_the_staff_page_but_not_the_shop() -> None:
    _staff_owner()
    client = Client()
    _admin_login(client)

    html = client.get(reverse("home")).content.decode()

    # It proves the staff login never shows on the shop: the header is a guest's.
    assert client.get(reverse("staff_order_list")).status_code == 200
    assert reverse("account_logout") not in html
    assert reverse("admin:logout") not in html
    assert reverse("account_login") in html


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_a_shop_cookie_is_a_guest_on_the_staff_page_and_the_admin() -> None:
    client = Client()
    client.force_login(UserFactory())

    # It proves a customer's shop cookie opens neither the staff page nor the admin.
    assert reverse("admin:login") in client.get(reverse("staff_order_list"))["Location"]
    assert reverse("admin:login") in client.get(reverse("admin:index"))["Location"]


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_one_browser_holds_the_shop_and_the_staff_sessions() -> None:
    customer = UserFactory()
    _staff_owner()
    client = Client()
    client.force_login(customer)
    _admin_login(client)

    # It proves one client can be the customer on the shop and the staff on /staff/.
    assert "data-my-orders-link" in client.get(reverse("home")).content.decode()
    assert client.get(reverse("staff_order_list")).status_code == 200


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_neither_side_sets_or_deletes_the_other_cookie() -> None:
    shop_client = Client()
    shop_client.force_login(UserFactory())
    _staff_owner()
    staff_client = Client()
    _admin_login(staff_client)

    # It proves each side writes only its own cookie, so a staff request never deletes the shop's.
    assert SHOP_COOKIE not in shop_client.get(reverse("staff_order_list")).cookies
    assert STAFF_COOKIE not in staff_client.get(reverse("home")).cookies


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_the_staff_logout_ends_only_the_staff_session() -> None:
    customer = UserFactory()
    _staff_owner()
    client = Client()
    client.force_login(customer)
    _admin_login(client)

    client.post(reverse("admin:logout"))

    # It proves the staff logout closes the staff session and leaves the shop's open.
    assert reverse("admin:login") in client.get(reverse("staff_order_list"))["Location"]
    assert "data-my-orders-link" in client.get(reverse("home")).content.decode()


@override_settings(STAFF_SESSION_COOKIE_NAME=STAFF_COOKIE)
def test_every_staff_screen_shows_the_staff_logout() -> None:
    _staff_owner()
    client = Client()
    _admin_login(client)
    logout_url = reverse("admin:logout")

    for screen in ("staff_order_list", "staff_pick_list"):
        html = client.get(reverse(screen)).content.decode()

        # It proves staff screens have their own layout: without it staff could not end the session.
        assert f'action="{logout_url}"' in html
        assert "Staff logout" in html


def test_the_shared_cookie_name_keeps_django_behaviour() -> None:
    client = Client()
    client.force_login(_staff_owner())

    # It proves the test run's one cookie name still opens the staff page after force_login.
    assert settings.STAFF_SESSION_COOKIE_NAME == settings.SESSION_COOKIE_NAME
    assert client.get(reverse("staff_order_list")).status_code == 200
