"""
Badshah Store — URL configuration.

Minimal for now; expanded in later phases.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from apps.core.staff_paths import admin_prefix

urlpatterns = [
    # The admin path comes from ADMIN_URL_PATH, so the door every scanner tries
    # first is not the door (D103). The leading slash form is what ``path``
    # expects without, hence ``[1:]``.
    path(admin_prefix()[1:], admin.site.urls),
    # The cart prefix must come before the storefront include, because that
    # include starts with the empty pattern and matches every path.
    path("cart/", include("apps.cart.urls")),
    # Checkout also starts with a fixed prefix, so it must come before the
    # storefront include for the same reason as the cart.
    path("checkout/", include("apps.orders.urls")),
    # The customer order list also starts with a fixed prefix, so it must come
    # before the storefront include for the same reason as the cart.
    path("orders/", include("apps.orders.order_urls")),
    # Online payment pages and the provider webhook (D77), also before the
    # empty storefront include.
    path("payments/", include("apps.payments.urls")),
    # The three login-step pages sit before the staff screens, so the gate can
    # allow them by name (D103). They are not secret; they are only reachable
    # with a staff password sign-in.
    path("staff/2fa/", include("apps.accounts.staff_2fa_urls")),
    # The reports sit under /staff/reports/ and must come before the wider
    # staff include, which starts with the empty pattern (D85).
    path("staff/reports/", include("apps.reports.urls")),
    # The Approvals screen is its own include under the same prefix and must
    # come before the wider staff include (D104).
    path("staff/approvals/", include("apps.core.approval_urls")),
    # The staff screens also start with a fixed prefix (D79), so they come
    # before the empty storefront include too.
    path("staff/", include("apps.orders.staff_urls")),
    path("delivery/", include("apps.delivery.urls")),
    path("", include("apps.storefront.urls")),
    path("", include("apps.core.urls")),
    path("account/", include("apps.accounts.urls")),
    # Dev only: serve uploaded files from MEDIA_ROOT. static() returns an empty
    # list when DEBUG is False, so production is unaffected. The * unpacks that
    # list into urlpatterns.
    *static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT),
]
