"""The route inventory: who may open every URL of the shop (D101, Slice 57).

One entry per route, keyed by the route's URL name. ``tests/test_route_inventory.py``
walks Django's URL resolver and fails when a route has no entry here, and when an
entry names a route that no longer exists, so this file is the one place that
says what a route is for. A new route is not done until its entry is here.

Each entry is a frozen dataclass (``@dataclass(frozen=True)`` makes an object
that cannot be changed after it is built, like a record). The access class is
the answer to "who may open this page"; the other fields say what the route
does to the data and what guards it already has.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.accounts.capabilities import Capability
from apps.core.ratelimit import (
    SCOPE_ACCOUNT_EMAIL,
    SCOPE_ACCOUNT_PASSWORD,
    SCOPE_LOGIN,
    SCOPE_OTP,
    SCOPE_RESET,
    SCOPE_SIGNUP,
    SCOPE_STAFF_LOGIN,
    SCOPE_STEP_UP,
    SCOPE_VERIFY,
    SCOPE_VERIFY_CONTACT,
)

# The seven access classes. A guest may open a PUBLIC route; everything else
# needs a sign-in, a capability or a provider signature.
PUBLIC = "PUBLIC"
CUSTOMER = "CUSTOMER"
# A route that takes an id, uuid or order number of something one customer
# owns. Another customer's object must answer exactly like a missing one: 404.
CUSTOMER_OBJECT = "CUSTOMER_OBJECT"
STAFF = "STAFF"
# A login step: a staff password sign-in is enough, a verified device is not.
# Only the three 2FA pages carry this class (D103, decision 11).
STAFF_LOGIN_STEP = "STAFF_LOGIN_STEP"
ADMIN = "ADMIN"
WEBHOOK = "WEBHOOK"
HEALTH = "HEALTH"

# ``frozenset`` is an immutable set: cheap to test with ``in`` and impossible to
# change by accident.
ACCESS_CLASSES = frozenset(
    {PUBLIC, CUSTOMER, CUSTOMER_OBJECT, STAFF, STAFF_LOGIN_STEP, ADMIN, WEBHOOK, HEALTH}
)

# The admin site carries its own namespace, so its hundreds of routes are one
# inventory entry under this key instead of one entry each.
ADMIN_KEY = "admin:"

# The rate-limit scopes that exist in ``apps/core/ratelimit.py``. A scope named
# here but not defined there would be a silent "no limit", so a test checks it.
LIMIT_SCOPES = frozenset(
    {
        SCOPE_OTP,
        SCOPE_SIGNUP,
        SCOPE_LOGIN,
        SCOPE_RESET,
        SCOPE_VERIFY,
        SCOPE_VERIFY_CONTACT,
        SCOPE_ACCOUNT_PASSWORD,
        SCOPE_ACCOUNT_EMAIL,
        SCOPE_STEP_UP,
        SCOPE_STAFF_LOGIN,
    }
)


@dataclass(frozen=True)
class RouteAccess:
    """What one route is allowed to do, and who is allowed to ask for it.

    ``access``: one of the seven class strings above.
    ``writes_on``: the HTTP methods whose request can write a row or the
    session. An empty tuple means the route only reads.
    ``accepts_get``: False for a POST-only action route (it answers 405).
    ``limits``: the rate-limit scopes guarding this route; empty means none.
    ``csrf_exempt``: True only for the payment webhook.
    ``capability``: the staff capability a STAFF route needs.
    ``sample_args``: URL arguments for a route the generic builder cannot guess
    (empty for every route today; the builder reads the URL converters).
    ``reason``: why this entry is not shaped like its neighbours.
    ``writes_on_get_reason``: why a GET that writes is allowed here anyway.
    """

    access: str
    writes_on: tuple[str, ...] = ()
    accepts_get: bool = True
    limits: tuple[str, ...] = ()
    csrf_exempt: bool = False
    capability: str = ""
    # ``field(default_factory=dict)`` builds a new dict for every entry; a plain
    # ``= {}`` would be one dict shared by every RouteAccess (a classic Python
    # trap), which is why a frozen dataclass refuses it.
    sample_args: dict[str, object] = field(default_factory=dict)
    reason: str = ""
    writes_on_get_reason: str = ""

    @property
    def changes_state(self) -> bool:
        """True when any request to this route can write."""
        return bool(self.writes_on)


def _staff_page(capability: str) -> RouteAccess:
    """A staff screen that only reads: GET, no write."""
    return RouteAccess(STAFF, capability=capability)


def _staff_action(capability: str) -> RouteAccess:
    """A staff action: POST only, and it writes."""
    return RouteAccess(STAFF, capability=capability, accepts_get=False, writes_on=("POST",))


def _public_form(*, writes: bool = True, limits: tuple[str, ...] = ()) -> RouteAccess:
    """A public page with a form. Its POST can write the session or a row."""
    return RouteAccess(PUBLIC, writes_on=("POST",) if writes else (), limits=limits)


# One entry per route, grouped by the URL module that declares it.
ROUTES: dict[str, RouteAccess] = {
    # -- apps/storefront/urls.py: the public shop ---------------------------
    "home": RouteAccess(PUBLIC),
    "robots_txt": RouteAccess(PUBLIC),
    "sitemap": RouteAccess(PUBLIC),
    "pwa_manifest": RouteAccess(PUBLIC),
    "pwa_service_worker": RouteAccess(PUBLIC),
    "pwa_offline": RouteAccess(PUBLIC),
    # The language form writes Django's language cookie, so it is POST only.
    "switch_language": RouteAccess(PUBLIC, writes_on=("POST",), accepts_get=False),
    "product_list": RouteAccess(PUBLIC),
    # The first page of a search writes one search-word count (D89). It is a
    # GET on purpose: the counting is a read of the visitor, not a change the
    # visitor asked for.
    "product_search": RouteAccess(
        PUBLIC,
        writes_on=("GET",),
        writes_on_get_reason="the first page of a search counts one search word (D89)",
    ),
    "search_suggest": RouteAccess(PUBLIC),
    "category_detail": RouteAccess(PUBLIC),
    "brand_detail": RouteAccess(PUBLIC),
    "product_detail": RouteAccess(PUBLIC),
    # -- apps/core/urls.py ---------------------------------------------------
    "health": RouteAccess(HEALTH),
    # -- apps/accounts/urls.py: the public forms ----------------------------
    # The login form writes the session and merges a guest cart (D59, D60).
    "account_login": _public_form(limits=(SCOPE_OTP, SCOPE_LOGIN)),
    "account_signup": _public_form(limits=(SCOPE_SIGNUP,)),
    "account_forgot_password": _public_form(limits=(SCOPE_OTP,)),
    # The reset form writes a password; an unknown phone and a known one get
    # the same answer (D73).
    "account_reset_password": _public_form(limits=(SCOPE_RESET,)),
    # The code form logs the customer in, so it writes the session.
    "account_verify": _public_form(limits=(SCOPE_VERIFY,)),
    # A dormant account proves its email here before the login finishes (D102).
    "account_dormant": _public_form(limits=(SCOPE_VERIFY, SCOPE_OTP)),
    "account_logout": RouteAccess(PUBLIC, writes_on=("POST",), accepts_get=False),
    # -- apps/accounts/urls.py: the signed-in pages -------------------------
    "account_home": RouteAccess(CUSTOMER),
    "account_password": RouteAccess(
        CUSTOMER, writes_on=("POST",), limits=(SCOPE_ACCOUNT_PASSWORD,)
    ),
    "account_email": RouteAccess(CUSTOMER, writes_on=("POST",), limits=(SCOPE_ACCOUNT_EMAIL,)),
    # The "confirm it is you" page sends a code and then a proof (D102).
    "account_step_up": RouteAccess(
        CUSTOMER, writes_on=("POST",), limits=(SCOPE_STEP_UP, SCOPE_OTP)
    ),
    # One POST signs out every other session (D102).
    "account_sign_out_everywhere": RouteAccess(CUSTOMER, writes_on=("POST",), accepts_get=False),
    "account_verify_phone": RouteAccess(
        CUSTOMER, writes_on=("POST",), limits=(SCOPE_OTP, SCOPE_VERIFY_CONTACT)
    ),
    "account_verify_email": RouteAccess(
        CUSTOMER, writes_on=("POST",), limits=(SCOPE_OTP, SCOPE_VERIFY_CONTACT)
    ),
    "address_list": RouteAccess(CUSTOMER),
    "address_add": RouteAccess(CUSTOMER, writes_on=("POST",)),
    "address_edit": RouteAccess(CUSTOMER_OBJECT, writes_on=("POST",)),
    "address_archive": RouteAccess(CUSTOMER_OBJECT, writes_on=("POST",), accepts_get=False),
    "address_set_default": RouteAccess(CUSTOMER_OBJECT, writes_on=("POST",), accepts_get=False),
    # -- apps/cart/urls.py: the cart works for a guest too ------------------
    "cart_detail": RouteAccess(PUBLIC),
    "cart_add": RouteAccess(PUBLIC, writes_on=("POST",), accepts_get=False),
    "cart_update": RouteAccess(PUBLIC, writes_on=("POST",), accepts_get=False),
    "cart_remove": RouteAccess(PUBLIC, writes_on=("POST",), accepts_get=False),
    # -- apps/delivery/urls.py ----------------------------------------------
    "delivery_check": RouteAccess(PUBLIC),
    # -- apps/orders/urls.py: checkout and the confirmation -----------------
    # The checkout GET creates the session's one checkout group (D66), which is
    # what makes a double submit return the same order.
    "checkout": RouteAccess(
        CUSTOMER,
        writes_on=("GET", "POST"),
        writes_on_get_reason="the first GET stores the session's checkout group (D66)",
    ),
    "order_confirmation": RouteAccess(CUSTOMER_OBJECT),
    # -- apps/orders/order_urls.py ------------------------------------------
    "order_list": RouteAccess(CUSTOMER),
    "order_detail": RouteAccess(CUSTOMER_OBJECT),
    "order_cancel": RouteAccess(CUSTOMER_OBJECT, writes_on=("POST",)),
    "order_invoice_pdf": RouteAccess(CUSTOMER_OBJECT),
    # -- apps/payments/urls.py ----------------------------------------------
    # The order number is in the path, so these three are customer objects too.
    "payment_start": RouteAccess(CUSTOMER_OBJECT, writes_on=("POST",), accepts_get=False),
    # The provider's answer is read on a GET, and recording it writes (D77).
    "payment_return": RouteAccess(
        CUSTOMER_OBJECT,
        writes_on=("GET",),
        writes_on_get_reason="the return page asks the provider and stores the answer (D77)",
    ),
    "payment_status": RouteAccess(CUSTOMER_OBJECT),
    "payment_webhook": RouteAccess(
        WEBHOOK, writes_on=("POST",), accepts_get=False, csrf_exempt=True
    ),
    # -- apps/orders/staff_urls.py: the staff screens -----------------------
    # ``staff_home`` takes any staff sign-in and then redirects to the first
    # screen the role opens, or shows the 403 page when the role has none.
    "staff_home": RouteAccess(
        STAFF,
        reason="any staff sign-in; it redirects to the first screen the role opens",
    ),
    "staff_order_list": _staff_page(Capability.VIEW_ORDERS),
    "staff_pick_list": _staff_page(Capability.VIEW_ORDERS),
    "staff_order_detail": _staff_page(Capability.VIEW_ORDERS),
    "staff_packing_slip": _staff_page(Capability.VIEW_ORDERS),
    "staff_invoice": _staff_page(Capability.VIEW_INVOICES),
    "staff_invoice_pdf": _staff_page(Capability.VIEW_INVOICES),
    "staff_delivery_list": _staff_page(Capability.DELIVER_COD),
    "staff_cash": _staff_page(Capability.DELIVER_COD),
    "staff_credit_dues": _staff_page(Capability.VIEW_CREDIT_DUES),
    # The credit payment page shows its form on GET and saves on the confirm POST.
    "staff_record_credit_payment": RouteAccess(
        STAFF, writes_on=("POST",), capability=Capability.RECORD_CREDIT_PAYMENT
    ),
    "staff_send_credit_reminder": _staff_action(Capability.VIEW_CREDIT_DUES),
    "staff_start_packing": _staff_action(Capability.START_PACKING),
    "staff_send_out": _staff_action(Capability.SEND_OUT),
    "staff_cancel": _staff_action(Capability.STAFF_CANCEL),
    "staff_mark_delivered": _staff_action(Capability.DELIVER_COD),
    "staff_send_refund": _staff_action(Capability.REFUND_PAYMENTS),
    "staff_mark_refunded_by_hand": _staff_action(Capability.REFUND_PAYMENTS),
    # -- apps/core/approval_urls.py: the second pair of eyes (D104) --------
    # The queue shows every requester's amount, so only an approver may open
    # it; a packer or a delivery account is refused with the 403 page.
    "staff_approvals": _staff_page(Capability.APPROVE_SENSITIVE),
    "staff_approval_approve": _staff_action(Capability.APPROVE_SENSITIVE),
    "staff_approval_reject": _staff_action(Capability.APPROVE_SENSITIVE),
    # -- apps/reports/urls.py: every report and its CSV download -----------
    "reports_index": _staff_page(Capability.VIEW_REPORTS),
    "reports_sales": _staff_page(Capability.VIEW_REPORTS),
    "reports_sales_csv": _staff_page(Capability.VIEW_REPORTS),
    "reports_own_brand": _staff_page(Capability.VIEW_REPORTS),
    "reports_own_brand_csv": _staff_page(Capability.VIEW_REPORTS),
    "reports_gst": _staff_page(Capability.VIEW_REPORTS),
    "reports_gst_csv": _staff_page(Capability.VIEW_REPORTS),
    "reports_cod_credit": _staff_page(Capability.VIEW_REPORTS),
    "reports_cod_credit_csv": _staff_page(Capability.VIEW_REPORTS),
    "reports_stock_valuation": _staff_page(Capability.VIEW_REPORTS),
    "reports_stock_valuation_csv": _staff_page(Capability.VIEW_REPORTS),
    "reports_search_words": _staff_page(Capability.VIEW_REPORTS),
    "reports_search_words_csv": _staff_page(Capability.VIEW_REPORTS),
    # The cost price upload writes with its Apply POST.
    "reports_cost_prices": RouteAccess(
        STAFF, writes_on=("POST",), capability=Capability.MANAGE_COST_PRICES
    ),
    # -- apps/accounts/staff_2fa_urls.py: the login steps -------------------
    # A staff password sign-in reaches these three and nothing else until a
    # device is verified (D103, decision 11).
    "staff_2fa_verify": RouteAccess(STAFF_LOGIN_STEP, writes_on=("POST",)),
    "staff_2fa_enrol": RouteAccess(STAFF_LOGIN_STEP, writes_on=("POST",)),
    "staff_2fa_recovery_codes": RouteAccess(STAFF_LOGIN_STEP, writes_on=("POST",)),
    # -- the Django admin ---------------------------------------------------
    # One entry for the whole site: ``is_staff`` decides who may open it at all
    # (D72), and every model screen keeps Django's own permissions. The login
    # POST carries the per-address limit of decision 5.
    ADMIN_KEY: RouteAccess(ADMIN, limits=(SCOPE_STAFF_LOGIN,)),
}


def routes_for(access: str) -> list[str]:
    """The keys of every entry in one access class, in the file's order."""
    return [key for key, entry in ROUTES.items() if entry.access == access]
