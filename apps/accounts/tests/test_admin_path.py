"""One admin door, read from one setting (D103, Slice 59).

The helpers, the probe middleware, the admin site, robots.txt and the
worker's never-intercept list all have to follow ``ADMIN_URL_PATH``. The URL
pattern itself is read when the URLconf is imported, so a test cannot move it;
the helpers and the production refusal in ``tests/test_settings_staff_admin.py``
cover the other values.
"""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.accounts.session_middleware import SplitSessionMiddleware
from apps.accounts.staff_gate import AdminProbeMiddleware
from apps.core.models import SecurityEvent
from apps.core.staff_paths import (
    ADMIN_SLUG_PATTERN,
    DEFAULT_ADMIN_SLUG,
    STAFF_PREFIX,
    admin_path_is_the_default,
    admin_prefix,
    admin_probe_prefix,
    admin_slug,
    is_admin_path,
    is_staff_path,
    staff_prefixes,
)
from apps.storefront import pwa, seo

MOVED_PATH = "staff-door-example-1234/"


def _next_layer(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def test_the_default_door_is_admin() -> None:
    assert DEFAULT_ADMIN_SLUG == "admin"
    assert admin_slug() == DEFAULT_ADMIN_SLUG


def test_the_prefix_ends_with_a_slash() -> None:
    assert admin_prefix() == "/admin/"
    assert admin_prefix().endswith("/")


def test_the_staff_prefix_is_public_knowledge() -> None:
    assert STAFF_PREFIX == "/staff/"


def test_the_two_prefixes_are_the_staff_area() -> None:
    assert staff_prefixes() == ("/admin/", "/staff/")


def test_the_door_is_read_from_the_setting(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH

    assert admin_slug() == "staff-door-example-1234"
    assert admin_prefix() == "/staff-door-example-1234/"


def test_a_value_without_slashes_is_accepted(settings) -> None:
    settings.ADMIN_URL_PATH = "secret-door-value-1"

    assert admin_slug() == "secret-door-value-1"
    assert admin_prefix() == "/secret-door-value-1/"


def test_a_value_with_spaces_is_trimmed(settings) -> None:
    settings.ADMIN_URL_PATH = "  secret-door-value-1/  "

    assert admin_slug() == "secret-door-value-1"


def test_an_empty_door_falls_back_to_the_default(settings) -> None:
    settings.ADMIN_URL_PATH = ""

    assert admin_slug() == DEFAULT_ADMIN_SLUG


def test_a_door_of_only_slashes_falls_back_to_the_default(settings) -> None:
    settings.ADMIN_URL_PATH = "/"

    assert admin_slug() == DEFAULT_ADMIN_SLUG


def test_a_missing_door_falls_back_to_the_default(settings) -> None:
    del settings.ADMIN_URL_PATH

    assert admin_slug() == DEFAULT_ADMIN_SLUG


def test_the_admin_path_is_recognised() -> None:
    assert is_admin_path("/admin/login/") is True
    assert is_admin_path("/admin/") is True


def test_a_shop_path_is_not_the_admin() -> None:
    assert is_admin_path("/products/") is False
    assert is_admin_path("/adminish/") is False


def test_the_staff_path_is_recognised() -> None:
    assert is_staff_path("/staff/") is True
    assert is_staff_path("/staff/orders/") is True


def test_a_shop_path_is_not_the_staff_area() -> None:
    assert is_staff_path("/") is False
    assert is_staff_path("/staffing/") is False


def test_the_default_door_is_told_apart(settings) -> None:
    assert admin_path_is_the_default() is True

    settings.ADMIN_URL_PATH = MOVED_PATH

    assert admin_path_is_the_default() is False


def test_the_probe_always_tries_the_usual_word() -> None:
    assert admin_probe_prefix() == "/admin/"


def test_the_probe_does_not_follow_the_setting(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH

    assert admin_probe_prefix() == "/admin/"


def test_the_pattern_wants_sixteen_characters() -> None:
    assert ADMIN_SLUG_PATTERN.fullmatch("sixteen-char-123") is not None
    assert ADMIN_SLUG_PATTERN.fullmatch("fifteen-chars-1") is None


def test_the_pattern_refuses_the_usual_word() -> None:
    assert ADMIN_SLUG_PATTERN.fullmatch("admin") is None


def test_the_pattern_refuses_a_space() -> None:
    assert ADMIN_SLUG_PATTERN.fullmatch("space in the value") is None


# ---------------------------------------------------------------------------
# The probe middleware
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_the_probe_answers_a_plain_404_once_the_door_moves(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    response = middleware(RequestFactory().get("/admin/login/"))

    assert response.status_code == 404


@pytest.mark.django_db
def test_the_probe_writes_one_event(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    middleware(RequestFactory().get("/admin/login/"))

    event = SecurityEvent.objects.get(event="admin_probe")
    assert event.user_id is None
    assert event.detail == ""


@pytest.mark.django_db
def test_the_probe_writes_no_session_cookie(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    response = middleware(RequestFactory().get("/admin/login/"))

    assert "sessionid" not in response.cookies


@pytest.mark.django_db
def test_the_probe_looks_like_any_missing_page(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    probed = middleware(RequestFactory().get("/admin/login/"))
    missing = Client().get("/no-such-page-at-all/")

    assert probed.content == missing.content


@pytest.mark.django_db
def test_the_probe_leaves_the_staff_screens_alone(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    response = middleware(RequestFactory().get("/staff/orders/"))

    assert response.content == b"ok"


@pytest.mark.django_db
def test_the_probe_leaves_the_shaped_prefix_alone(settings) -> None:
    # "/adminish/" only starts with the letters, not with the path.
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = AdminProbeMiddleware(_next_layer)

    response = middleware(RequestFactory().get("/adminish/"))

    assert response.content == b"ok"


@pytest.mark.django_db
def test_the_probe_does_nothing_at_the_default_door() -> None:
    middleware = AdminProbeMiddleware(_next_layer)

    response = middleware(RequestFactory().get("/admin/login/"))

    assert response.content == b"ok"
    assert SecurityEvent.objects.filter(event="admin_probe").count() == 0


# ---------------------------------------------------------------------------
# Where the routes are built from
# ---------------------------------------------------------------------------
def test_the_admin_site_is_the_project_one() -> None:
    assert admin.site.__class__.__name__ == "StaffAdminSite"
    assert admin.site.login_form is not None


def test_the_admin_is_registered_at_the_configured_path() -> None:
    assert reverse("admin:login") == admin_prefix() + "login/"


def test_the_admin_keeps_its_namespace() -> None:
    assert reverse("admin:index").startswith(f"/{DEFAULT_ADMIN_SLUG}/")


def test_the_staff_login_step_pages_sit_before_the_staff_screens() -> None:
    assert reverse("staff_2fa_verify") == "/staff/2fa/"


# ---------------------------------------------------------------------------
# robots.txt, the worker and the session cookie
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_robots_still_keeps_the_search_engines_out_of_the_staff_area(client) -> None:
    body = client.get(reverse("robots_txt")).content.decode()

    assert "/staff/" in body


@pytest.mark.django_db
def test_robots_never_names_the_admin(client) -> None:
    body = client.get(reverse("robots_txt")).content.decode()

    assert "Disallow: /admin/" not in body
    assert admin_slug() not in body


def test_the_private_prefix_list_has_no_admin() -> None:
    assert "/admin/" not in seo.ROBOTS_PRIVATE_PREFIXES


def test_the_worker_never_answers_the_admin() -> None:
    assert admin_prefix() in pwa.never_intercept_prefixes()


def test_the_worker_follows_a_moved_door(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH

    assert "/staff-door-example-1234/" in pwa.never_intercept_prefixes()


def test_the_worker_still_keeps_the_payment_pages_out() -> None:
    assert "/payments/" in pwa.never_intercept_prefixes()


def test_the_staff_cookie_splits_on_the_configured_path(settings) -> None:
    settings.ADMIN_URL_PATH = MOVED_PATH
    middleware = SplitSessionMiddleware(lambda request: None)
    moved = RequestFactory().get("/staff-door-example-1234/index/")

    assert middleware._is_staff_request(moved) is True


def test_the_staff_cookie_leaves_a_shop_path_with_its_own_cookie() -> None:
    middleware = SplitSessionMiddleware(lambda request: None)

    assert middleware._is_staff_request(RequestFactory().get("/products/")) is False
