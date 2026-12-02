# Security audit: every route and who may open it (Slice 57, D101)

Written by hand in Slice 57. `tests/test_route_inventory.py` walks Django's URL resolver and fails
when a route is missing from this table or an entry here names a route that no longer exists, and
`tests/test_customer_data_access.py` proves that a customer cannot reach another customer's object.
The machine-readable copy of the same list is `apps/core/route_access.py`; this file is the one a
person reads.

**Access classes.** `PUBLIC` a guest may open it; `CUSTOMER` needs a customer sign-in;
`CUSTOMER_OBJECT` needs a customer sign-in **and** the object must belong to that customer;
`STAFF` needs a staff sign-in and the named capability; `ADMIN` is the Django admin (`is_staff`
plus Django's own model permissions); `WEBHOOK` is a provider callback; `HEALTH` is the uptime probe.

**"Writes"** means a request can write a database row or the session. A POST-only action route
answers a GET with 405; a route that writes on a GET carries its reason in the table and in
`apps/core/route_access.py`.

## 1. The route table (78 entries)

| Key | Path | Class | Capability | Writes | Rate limit | CSRF-exempt |
|---|---|---|---|---|---|---|
| `home` | `/` | PUBLIC | — | no | — | no |
| `robots_txt` | `/robots.txt` | PUBLIC | — | no | — | no |
| `sitemap` | `/sitemap.xml` | PUBLIC | — | no | — | no |
| `pwa_manifest` | `/manifest.webmanifest` | PUBLIC | — | no | — | no |
| `pwa_service_worker` | `/sw.js` | PUBLIC | — | no | — | no |
| `pwa_offline` | `/offline/` | PUBLIC | — | no | — | no |
| `switch_language` | `/language/` | PUBLIC | — | POST (cookie) | — | no |
| `product_list` | `/products/` | PUBLIC | — | no | — | no |
| `product_search` | `/search/` | PUBLIC | — | GET (search-word count) | — | no |
| `search_suggest` | `/search/suggest/` | PUBLIC | — | no | — | no |
| `category_detail` | `/category/<slug>/` | PUBLIC | — | no | — | no |
| `brand_detail` | `/brand/<slug>/` | PUBLIC | — | no | — | no |
| `product_detail` | `/product/<slug>/` | PUBLIC | — | no | — | no |
| `health` | `/health/` | HEALTH | — | no | — | no |
| `account_login` | `/account/login/` | PUBLIC | — | POST (session) | otp, password-login | no |
| `account_signup` | `/account/signup/` | PUBLIC | — | POST | signup | no |
| `account_forgot_password` | `/account/forgot-password/` | PUBLIC | — | POST | otp | no |
| `account_reset_password` | `/account/reset-password/` | PUBLIC | — | POST (password) | — | no |
| `account_verify` | `/account/verify/` | PUBLIC | — | POST (session) | — | no |
| `account_logout` | `/account/logout/` | PUBLIC | — | POST (session) | — | no |
| `account_home` | `/account/` | CUSTOMER | — | no | — | no |
| `account_password` | `/account/password/` | CUSTOMER | — | POST (password) | — | no |
| `account_email` | `/account/email/` | CUSTOMER | — | POST | — | no |
| `account_verify_phone` | `/account/verify-phone/` | CUSTOMER | — | POST | otp | no |
| `account_verify_email` | `/account/verify-email/` | CUSTOMER | — | POST | otp | no |
| `address_list` | `/account/addresses/` | CUSTOMER | — | no | — | no |
| `address_add` | `/account/addresses/add/` | CUSTOMER | — | POST | — | no |
| `address_edit` | `/account/addresses/<pk>/edit/` | CUSTOMER_OBJECT | — | POST | — | no |
| `address_archive` | `/account/addresses/<pk>/archive/` | CUSTOMER_OBJECT | — | POST | — | no |
| `address_set_default` | `/account/addresses/<pk>/default/` | CUSTOMER_OBJECT | — | POST | — | no |
| `cart_detail` | `/cart/` | PUBLIC | — | no | — | no |
| `cart_add` | `/cart/add/` | PUBLIC | — | POST | — | no |
| `cart_update` | `/cart/update/` | PUBLIC | — | POST | — | no |
| `cart_remove` | `/cart/remove/` | PUBLIC | — | POST | — | no |
| `delivery_check` | `/delivery/check/` | PUBLIC | — | no | — | no |
| `checkout` | `/checkout/` | CUSTOMER | — | GET (session group), POST | — | no |
| `order_confirmation` | `/checkout/done/<uuid>/` | CUSTOMER_OBJECT | — | no | — | no |
| `order_list` | `/orders/` | CUSTOMER | — | no | — | no |
| `order_detail` | `/orders/<uuid>/` | CUSTOMER_OBJECT | — | no | — | no |
| `order_cancel` | `/orders/<uuid>/cancel/` | CUSTOMER_OBJECT | — | POST | — | no |
| `order_invoice_pdf` | `/orders/<uuid>/invoice.pdf` | CUSTOMER_OBJECT | — | no | — | no |
| `payment_start` | `/payments/start/<number>/` | CUSTOMER_OBJECT | — | POST | — | no |
| `payment_return` | `/payments/return/<number>/` | CUSTOMER_OBJECT | — | GET (provider answer) | — | no |
| `payment_status` | `/payments/status/<number>/` | CUSTOMER_OBJECT | — | no | — | no |
| `payment_webhook` | `/payments/webhook/<provider>/` | WEBHOOK | — | POST | — | **yes** |
| `staff_home` | `/staff/` | STAFF | *(redirects; see §2)* | no | — | no |
| `staff_order_list` | `/staff/orders/` | STAFF | VIEW_ORDERS | no | — | no |
| `staff_pick_list` | `/staff/pick-list/` | STAFF | VIEW_ORDERS | no | — | no |
| `staff_order_detail` | `/staff/orders/<number>/` | STAFF | VIEW_ORDERS | no | — | no |
| `staff_packing_slip` | `/staff/orders/<number>/slip/` | STAFF | VIEW_ORDERS | no | — | no |
| `staff_invoice` | `/staff/orders/<number>/invoice/` | STAFF | VIEW_INVOICES | no | — | no |
| `staff_invoice_pdf` | `/staff/orders/<number>/invoice.pdf` | STAFF | VIEW_INVOICES | no | — | no |
| `staff_delivery_list` | `/staff/delivery/` | STAFF | DELIVER_COD | no | — | no |
| `staff_cash` | `/staff/cash/` | STAFF | DELIVER_COD | no | — | no |
| `staff_credit_dues` | `/staff/credit/` | STAFF | VIEW_CREDIT_DUES | no | — | no |
| `staff_record_credit_payment` | `/staff/credit/<id>/payment/` | STAFF | RECORD_CREDIT_PAYMENT | POST | — | no |
| `staff_send_credit_reminder` | `/staff/credit/<id>/remind/` | STAFF | VIEW_CREDIT_DUES | POST | — | no |
| `staff_start_packing` | `/staff/orders/<number>/start-packing/` | STAFF | START_PACKING | POST | — | no |
| `staff_send_out` | `/staff/orders/<number>/send-out/` | STAFF | SEND_OUT | POST | — | no |
| `staff_cancel` | `/staff/orders/<number>/cancel/` | STAFF | STAFF_CANCEL | POST | — | no |
| `staff_mark_delivered` | `/staff/orders/<number>/deliver/` | STAFF | DELIVER_COD | POST | — | no |
| `staff_send_refund` | `/staff/orders/<number>/refund/send/` | STAFF | REFUND_PAYMENTS | POST | — | no |
| `staff_mark_refunded_by_hand` | `/staff/orders/<number>/refund/by-hand/` | STAFF | REFUND_PAYMENTS | POST | — | no |
| `reports_index` | `/staff/reports/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_sales` | `/staff/reports/sales/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_sales_csv` | `/staff/reports/sales.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_own_brand` | `/staff/reports/own-brand/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_own_brand_csv` | `/staff/reports/own-brand.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_gst` | `/staff/reports/gst/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_gst_csv` | `/staff/reports/gst.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_cod_credit` | `/staff/reports/cod-and-credit/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_cod_credit_csv` | `/staff/reports/cod-and-credit.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_stock_valuation` | `/staff/reports/stock-valuation/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_stock_valuation_csv` | `/staff/reports/stock-valuation.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_search_words` | `/staff/reports/search-words/` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_search_words_csv` | `/staff/reports/search-words.csv` | STAFF | VIEW_REPORTS | no | — | no |
| `reports_cost_prices` | `/staff/reports/cost-prices/` | STAFF | MANAGE_COST_PRICES | POST | — | no |
| `admin:` | `/admin/` | ADMIN | — | POST | — | no |

**Counts per class:** PUBLIC 24, CUSTOMER 9, CUSTOMER_OBJECT 10, STAFF 32, ADMIN 1, WEBHOOK 1,
HEALTH 1. Thirty-three routes can write; sixteen of them are POST-only action routes, which the
tests prove answer a GET with 405.

## 2. Findings

Each line is one thing this slice looked for, where it is, and what was done.

1. **A GET that changes state (accepted, no change).** `payment_return` (`apps/payments/views.py`)
   asks the provider and stores the answer on a GET. It is idempotent and the provider, not the
   browser, supplies the facts (D77). `product_search` (`apps/storefront/views.py`) counts one
   search word on the first page of a search (D89). `checkout` (`apps/orders/views.py`) stores the
   session's one checkout group on GET, which is what makes a double submit return the same order
   (D66). All three are recorded in the inventory with their reason, and a test pins the list to
   exactly these three.
2. **A `next` redirect that is not checked: none found (confirmed).** Every place that honours a
   `next` value checks it against the site first: `_allowed_next` in `apps/accounts/views.py`,
   `_allowed_next` in `apps/cart/views.py`, `safe_next_url` in `apps/core/redirects.py` (the address
   pages), and `url_has_allowed_host_and_scheme` in `switch_language`. The staff login uses
   Django's own `login_required`, which applies the same check. Slice 58 re-proves this with its
   own tests.
3. **An order or invoice lookup by a sequential id or number (deferred to Slice 60).** The customer
   order pages use the random `checkout_group` uuid, not the id. The payment pages take the printed
   order number, which is sequential and easy to guess (`BS/26-27/000001`), but every lookup is
   filtered by the signed-in customer, so a guessed number returns the same 404 as a missing one.
   The number is still visible in a URL; making public ids unguessable (or dropping the number from
   the path) is Slice 60's work on orders and payments.
4. **The `payment_*` views trusting the order number alone: no (confirmed).** `_own_order` in
   `apps/payments/views.py` calls `get_user_order_by_number(user, number)`, which filters on
   `user=user`. `test_payment_start_is_hidden_from_another_customer`,
   `test_payment_return_is_hidden_from_another_customer`,
   `test_payment_status_is_hidden_from_another_customer` and the case/spacing tests prove it.
5. **A view with no login guard that reads `request.user`: none found (confirmed).** The only
   public views that read it are the login and sign-up pages (on purpose, to send a signed-in
   customer home) and `cart_detail`'s default pin-code helper, which checks `is_authenticated`
   first (`apps/cart/views.py`).
6. **An error message that confirms whether a phone or order exists: none found (confirmed).**
   Login, sign-up, forgot-password and reset use one neutral sentence each (D59, D73); the order
   and payment pages answer a plain 404 for a missing object and another customer's object alike.
7. **The `health/` page answering with more than "ok": no (confirmed).** `apps/core/views.py`
   answers `{"status": "ok"}` and, when the database probe fails, `{"status": "error"}` with 503 —
   no version, host, database name or build number. It runs one `SELECT 1`.
8. **A staff export that includes more customer data than its screen: none found (confirmed).** The
   six report CSVs carry figures (sales by day, product, brand and category; own brand against
   third-party; GST by rate; COD and credit totals; stock valuation; search words). No CSV lists a
   customer name, phone or address, and there is no order export.
9. **Another customer's object answering 403 instead of 404: none found (confirmed).** Every
   customer-owned route answers through a helper that filters on `user` and raises a 404: the order
   pages and the payment pages through `get_user_order_by_group` / `get_user_order_by_number`
   (`apps/orders/services.py`), the address pages through `get_address`
   (`apps/accounts/services.py`). The staff 403 page is unchanged and stays a 403.
10. **An archived object readable by its owner: no (confirmed).** `address_edit` and the two POST
    actions answer 404 for an archived address as well as for another customer's
    (`test_an_archived_address_is_hidden_like_a_missing_one`).
11. **Missing login guards on the ten customer-owned routes: none found (confirmed).** All ten are
    behind `login_required` with the shop login, and a guest is sent there from every one of them.
12. **The customer data-access gap in the plan: closed by tests, no product change.** The eleven
    routes above were already right; what was missing was the proof, which now runs forever.

## 3. The twelve gaps from `docs/security_plan.md` section 2

| # | Gap | Status after Slice 57 | Owner slice |
|---|---|---|---|
| 1 | `/admin/` at the default path, staff passwords only | **Confirmed** | 59 |
| 2 | No per-phone daily SMS cap or shop-wide SMS budget | **Confirmed** | 58 |
| 3 | No security event trail | **Confirmed** (this slice adds no logging) | 59 and 63 |
| 4 | No proof that every route checks who may open it, or that customer objects check ownership | **Removed**: the inventory, the matrices and the ten cross-customer tests | done here |
| 5 | No dependency audit, secret scan or code scanning in CI | **Confirmed** | 63 |
| 6 | Privacy duties not built | **Confirmed** | 62 |
| 7 | The server backup token can delete backups | **Confirmed** | 63 |
| 8 | CSV formula injection and stored XSS; the invoice PDF must not fetch a URL | **Confirmed**; the CSVs keep the D46 formula guard, the PDF renderer is unchanged | 61 |
| 9 | Alpine needs `'unsafe-eval'` in the CSP | **Confirmed** | 61 |
| 10 | Business-logic abuse (held stock, coupons, COD, order floods) | **Confirmed**; nothing in this slice limits it | 60 |
| 11 | Pages with personal data must never be cached | **Changed**: every customer page already sends `no-store`, and the inventory now names which routes carry personal data | 61 re-proves the whole set |
| 12 | Denial of service by cheap requests | **Confirmed** | 60 and 64 |

## 4. What a later slice must do because of this slice

- **Slice 58** (customer login): keep every `next` check and add the ones the plan names.
- **Slice 59** (vendor side): the STAFF matrix here is the list to review; `staff_home` is the one
  route without a capability, and it must keep its reason.
- **Slice 60** (orders and payments): the sequential order number in the payment path.
- **Slice 61** (web application): `no-store` on every personal page, and the CSVs and PDF checks.
- **Any slice that adds a route**: the entry in `apps/core/route_access.py` and the row in this
  file go in the same commit, or the suite fails.
