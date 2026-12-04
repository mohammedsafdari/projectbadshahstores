"""Who may open every URL of the shop (Slice 57, D101).

The inventory in ``apps/core/route_access.py`` is the list of routes. This file
proves the list is complete and that every route behaves the way its entry
says: a guest never reaches a protected page, a customer never reaches a staff
one, a staff member without the capability gets the 403 page, only the payment
webhook skips CSRF, and a state-changing route refuses a GET.

Most of these tests are parametrized: ``@pytest.mark.parametrize`` runs the
same function once per value it is given, so one route failing names that route
as its own test id. .NET comparison: ``[Theory]`` with ``[InlineData]``.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.test import Client
from django.urls import URLResolver, get_resolver, reverse

from apps.accounts.capabilities import Capability
from apps.accounts.models import Address, User
from apps.accounts.services import create_address
from apps.core.ratelimit import SCOPE_STAFF_LOGIN
from apps.core.route_access import (
    ACCESS_CLASSES,
    ADMIN,
    ADMIN_KEY,
    CUSTOMER,
    CUSTOMER_OBJECT,
    HEALTH,
    LIMIT_SCOPES,
    PUBLIC,
    ROUTES,
    STAFF,
    STAFF_LOGIN_STEP,
    WEBHOOK,
)
from tests.factories import UserFactory

# The sample value for a ``uuid`` converter. A fixed one keeps a failing URL
# readable; nothing in the shop has this group.
SAMPLE_UUID = UUID("00000000-0000-4000-8000-000000000057")

# The value the generic builder puts into each URL converter's slot. The dict
# keys are Django's own converter class names.
SAMPLE_VALUES = {
    "IntConverter": 1,
    "UUIDConverter": str(SAMPLE_UUID),
    "StringConverter": "sample",
    "SlugConverter": "sample",
    # A ``path`` converter accepts slashes, which is why an order number can
    # contain them without a special URL rule.
    "PathConverter": "X/1",
}


def _walk(patterns: Any) -> Any:
    """Yield ``(key, pattern)`` for every route below these URL patterns.

    Django's resolver nests. ``get_resolver().url_patterns`` is a list holding
    two kinds of object: a URLPattern (one route, with ``.name`` and
    ``.pattern``) and a URLResolver (an ``include()`` that has its own
    ``url_patterns``). We walk into a plain include and stop at a namespace,
    because the admin site is one inventory entry instead of one per page.
    """
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            if pattern.namespace:
                yield f"{pattern.namespace}:", pattern
                continue
            # ``yield from`` forwards every item of the inner generator, which
            # is how one recursion flattens the whole tree. .NET: return the
            # inner IEnumerable with ``yield return`` inside a foreach.
            yield from _walk(pattern.url_patterns)
        else:
            # A route with no name is keyed by its pattern instead.
            yield pattern.name or str(pattern.pattern), pattern


# The walk runs once when the module is imported, so a parametrized test can
# reuse it. ``get_resolver()`` is Django's one cached resolver for the project.
WALKED: dict[str, Any] = dict(_walk(get_resolver().url_patterns))

ALL_KEYS = sorted(ROUTES)
PUBLIC_KEYS = [key for key in ALL_KEYS if ROUTES[key].access in (PUBLIC, HEALTH)]
PROTECTED_KEYS = [key for key in ALL_KEYS if ROUTES[key].access not in (PUBLIC, HEALTH, WEBHOOK)]
STAFF_KEYS = [key for key in ALL_KEYS if ROUTES[key].access == STAFF]
STAFF_GET_KEYS = [key for key in STAFF_KEYS if ROUTES[key].accepts_get]
# The three pages a staff password alone reaches (D103, decision 11).
LOGIN_STEP_KEYS = [key for key in ALL_KEYS if ROUTES[key].access == STAFF_LOGIN_STEP]
POST_ONLY_WRITERS = [
    key for key in ALL_KEYS if ROUTES[key].changes_state and not ROUTES[key].accepts_get
]
RATED_KEYS = [key for key in ALL_KEYS if ROUTES[key].limits]

# The three routes that a GET may write from, each with its reason in the
# inventory. This is the pin: a fourth one must be added here on purpose.
GET_WRITERS = {"checkout", "payment_return", "product_search"}

# The capability every staff route's own view checks (D75). Pinned, so a
# changed capability in the inventory cannot slide past the matrix tests.
STAFF_CAPABILITIES = {
    "staff_order_list": Capability.VIEW_ORDERS,
    "staff_pick_list": Capability.VIEW_ORDERS,
    "staff_order_detail": Capability.VIEW_ORDERS,
    "staff_packing_slip": Capability.VIEW_ORDERS,
    "staff_invoice": Capability.VIEW_INVOICES,
    "staff_invoice_pdf": Capability.VIEW_INVOICES,
    "staff_delivery_list": Capability.DELIVER_COD,
    "staff_cash": Capability.DELIVER_COD,
    "staff_credit_dues": Capability.VIEW_CREDIT_DUES,
    "staff_record_credit_payment": Capability.RECORD_CREDIT_PAYMENT,
    "staff_send_credit_reminder": Capability.VIEW_CREDIT_DUES,
    "staff_start_packing": Capability.START_PACKING,
    "staff_send_out": Capability.SEND_OUT,
    "staff_cancel": Capability.STAFF_CANCEL,
    "staff_mark_delivered": Capability.DELIVER_COD,
    "staff_send_refund": Capability.REFUND_PAYMENTS,
    "staff_mark_refunded_by_hand": Capability.REFUND_PAYMENTS,
}

# The audit document, written by hand and checked below.
AUDIT_PATH = Path(__file__).resolve().parent.parent / "docs" / "security_audit.md"


def _sample_args(key: str) -> dict[str, object]:
    """One value per URL parameter, read from the route's own converters."""
    pattern = WALKED[key]
    # ``converters`` maps each ``<name:kind>`` part to its converter object; a
    # regex route has no such attribute, so ``getattr`` supplies an empty dict.
    converters = getattr(pattern.pattern, "converters", {})
    return {name: SAMPLE_VALUES[type(converter).__name__] for name, converter in converters.items()}


def url_for(key: str) -> str:
    """The sample address of one inventory entry."""
    if key == ADMIN_KEY:
        # The namespace needs one real page; this is the one every walk uses.
        return reverse("admin:index")
    args = _sample_args(key)
    # Passing kwargs to a route with no parameters makes ``reverse`` fail, so
    # the arguments are only handed over when the route takes some.
    return reverse(key, kwargs=args) if args else reverse(key)


def _client_allowed(access: str) -> Client:
    """A client that may open a route, so the guard under test is what answers."""
    client = Client()
    if access in (CUSTOMER, CUSTOMER_OBJECT):
        client.force_login(UserFactory())
    elif access in (STAFF, STAFF_LOGIN_STEP):
        client.force_login(UserFactory(is_staff=True, role=User.ROLE_OWNER))
    return client


def _customer() -> Client:
    client = Client()
    client.force_login(UserFactory())
    return client


def _staff(role: str) -> Client:
    client = Client()
    client.force_login(UserFactory(is_staff=True, role=role))
    return client


def _saved_address(user: User, line1: str = "12 Test Road") -> Address:
    """One saved address, so the archive route has a real row to write."""
    return create_address(
        user,
        recipient_name="Asha Sharma",
        recipient_phone="9876543210",
        line1=line1,
        city="Indore",
        state="Madhya Pradesh",
        pincode="452012",
        label="HOME",
    )


# ---------------------------------------------------------------------------
# The inventory matches the URL configuration
# ---------------------------------------------------------------------------
def test_every_route_is_in_the_inventory() -> None:
    missing = sorted(set(WALKED) - set(ROUTES))

    assert missing == [], f"Routes with no inventory entry: {missing}"


def test_inventory_has_no_stale_entries() -> None:
    stale = sorted(set(ROUTES) - set(WALKED))

    assert stale == [], f"Inventory entries with no route: {stale}"


def test_the_access_class_counts_are_pinned() -> None:
    # Counter counts how often each access class appears. A changed class moves
    # the count, so a route silently reclassified fails here.
    counts = Counter(entry.access for entry in ROUTES.values())

    assert counts == {
        PUBLIC: 25,
        CUSTOMER: 11,
        CUSTOMER_OBJECT: 10,
        # Three more in 59b: the Approvals page and its two buttons (D104).
        STAFF: 35,
        STAFF_LOGIN_STEP: 3,
        ADMIN: 1,
        WEBHOOK: 1,
        HEALTH: 1,
    }


def test_the_state_changing_routes_are_pinned() -> None:
    # 39 before 59b; the approve and reject POSTs are the two new writers (D104).
    assert sum(1 for entry in ROUTES.values() if entry.changes_state) == 41


@pytest.mark.parametrize("key", ALL_KEYS)
def test_every_entry_has_a_known_access_class(key: str) -> None:
    assert ROUTES[key].access in ACCESS_CLASSES


def test_entries_using_a_reason_stay_few() -> None:
    with_reason = [key for key in ALL_KEYS if ROUTES[key].reason]

    # ``staff_home`` is the only deliberate exception: it takes any staff
    # sign-in and then redirects, so no single capability describes it.
    assert with_reason == ["staff_home"]


def test_only_the_known_routes_write_on_a_get() -> None:
    with_reason = {key for key in ALL_KEYS if ROUTES[key].writes_on_get_reason}

    assert with_reason == GET_WRITERS
    for key in sorted(GET_WRITERS):
        assert ROUTES[key].accepts_get
        assert "GET" in ROUTES[key].writes_on


# ---------------------------------------------------------------------------
# The staff capability names
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("key", STAFF_KEYS)
def test_staff_entries_name_a_real_capability(key: str) -> None:
    entry = ROUTES[key]

    if not entry.capability:
        # The one staff route without a capability must carry its reason.
        assert entry.reason
        return
    assert entry.capability in Capability.values


def test_staff_routes_name_the_capability_their_view_requires() -> None:
    for key, capability in STAFF_CAPABILITIES.items():
        assert ROUTES[key].capability == capability


# ---------------------------------------------------------------------------
# Guests
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("key", PROTECTED_KEYS)
@pytest.mark.parametrize("method", ["get", "post"])
def test_guest_never_gets_200_on_protected_routes(key: str, method: str) -> None:
    response = getattr(Client(), method)(url_for(key))

    assert response.status_code != 200, f"{key} answered 200 to a guest {method.upper()}"
    assert response.status_code < 500, f"{key} answered {response.status_code}"


@pytest.mark.django_db
@pytest.mark.parametrize("key", PROTECTED_KEYS)
def test_a_guest_is_sent_to_a_login_on_every_protected_route(key: str) -> None:
    response = Client().get(url_for(key))

    # The shop login admits customers, the admin login admits staff (D99).
    logins = {reverse("account_login"), reverse("admin:login")}
    assert response.status_code == 302
    assert response["Location"].split("?")[0] in logins


@pytest.mark.django_db
@pytest.mark.parametrize("key", PUBLIC_KEYS)
def test_guest_never_gets_5xx_on_public_routes(key: str) -> None:
    response = Client().get(url_for(key))

    assert response.status_code < 500, f"{key} answered {response.status_code}"
    if not ROUTES[key].accepts_get:
        # A public form that only accepts POST answers 405 and nothing else.
        assert response.status_code == 405
        return
    # 200, a redirect or a plain 404 are all fine for a public page.
    assert response.status_code in (200, 301, 302, 303, 404)


# ---------------------------------------------------------------------------
# A customer on a staff route, and a staff member without the capability
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("key", [*STAFF_KEYS, *LOGIN_STEP_KEYS, ADMIN_KEY])
def test_customer_cannot_open_staff_or_admin_routes(key: str) -> None:
    response = _customer().get(url_for(key))

    assert response.status_code != 200
    assert response.status_code < 500


@pytest.mark.django_db
@pytest.mark.parametrize("key", STAFF_KEYS)
def test_staff_without_the_capability_gets_403(key: str) -> None:
    # A MEMBER role has no capability at all, so every staff screen refuses it.
    response = _staff(User.ROLE_MEMBER).get(url_for(key))

    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("key", STAFF_GET_KEYS)
def test_staff_with_the_capability_is_not_refused(key: str) -> None:
    # The OWNER always passes the matrix, so the page itself must answer.
    response = _staff(User.ROLE_OWNER).get(url_for(key))

    assert response.status_code != 403
    assert response.status_code < 500


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------
def test_only_the_webhook_is_csrf_exempt() -> None:
    # ``csrf_exempt`` is an attribute on the view function, so the flag can be
    # read from the URL pattern's callback; a class-based view's ``as_view()``
    # result carries it too.
    exempt_in_code = {
        key
        for key, pattern in WALKED.items()
        if getattr(getattr(pattern, "callback", None), "csrf_exempt", False)
    }
    exempt_in_inventory = {key for key in ALL_KEYS if ROUTES[key].csrf_exempt}

    assert exempt_in_code == exempt_in_inventory
    assert exempt_in_inventory == {"payment_webhook"}


# ---------------------------------------------------------------------------
# A state-changing route refuses a GET
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("key", POST_ONLY_WRITERS)
def test_state_changing_routes_refuse_get(key: str) -> None:
    client = _client_allowed(ROUTES[key].access)

    response = client.get(url_for(key))

    assert response.status_code == 405, f"{key} answered {response.status_code} to a GET"


@pytest.mark.django_db
def test_a_get_on_the_archive_route_writes_nothing() -> None:
    user = UserFactory()
    address = _saved_address(user)
    client = Client()
    client.force_login(user)
    before = Address.objects.filter(user=user, is_active=True).count()

    response = client.get(reverse("address_archive", args=[address.pk]))

    assert response.status_code == 405
    assert Address.objects.filter(user=user, is_active=True).count() == before


# ---------------------------------------------------------------------------
# Rate limits and the audit document
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("key", RATED_KEYS)
def test_rate_limited_entries_name_an_existing_scope(key: str) -> None:
    entry = ROUTES[key]

    assert entry.limits
    assert set(entry.limits) <= LIMIT_SCOPES


def test_the_login_step_routes_need_no_capability() -> None:
    # These three only need a staff password; the gate sends everything else to
    # the same pages (D103, decision 11).
    for key in LOGIN_STEP_KEYS:
        assert not ROUTES[key].capability


def test_the_admin_login_carries_the_staff_limit() -> None:
    assert ADMIN_KEY in RATED_KEYS
    assert ROUTES[ADMIN_KEY].limits == (SCOPE_STAFF_LOGIN,)


def test_every_login_step_route_accepts_a_post() -> None:
    for key in LOGIN_STEP_KEYS:
        assert ROUTES[key].changes_state is True
        assert ROUTES[key].accepts_get is True


def test_the_rate_limited_routes_are_the_ones_the_plan_names() -> None:
    assert set(RATED_KEYS) == {
        ADMIN_KEY,
        "account_login",
        "account_signup",
        "account_forgot_password",
        "account_reset_password",
        "account_verify",
        "account_dormant",
        "account_verify_phone",
        "account_verify_email",
        "account_password",
        "account_email",
        "account_step_up",
    }


# ---------------------------------------------------------------------------
# The staff second factor (D103)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("key", ["staff_home", "staff_order_list", "staff_cash"])
def test_an_unverified_staff_member_reaches_only_the_two_factor_page(key: str, settings) -> None:
    settings.STAFF_TWO_FACTOR_REQUIRED = True
    client = Client()
    client.force_login(UserFactory(is_staff=True, role=User.ROLE_OWNER))

    response = client.get(url_for(key))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("staff_2fa_verify"))


def test_the_audit_file_lists_every_route() -> None:
    text = AUDIT_PATH.read_text(encoding="utf-8")

    missing = [key for key in ALL_KEYS if f"`{key}`" not in text]

    assert missing == [], f"Routes missing from docs/security_audit.md: {missing}"
