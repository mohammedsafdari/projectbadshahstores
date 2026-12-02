"""One customer can never reach another customer's data (Slice 57, D101).

For every route that takes an id, uuid or order number of something a customer
owns, two customers are built: A owns the object and B does not. B must get
exactly the same plain 404 page as for an object that does not exist, and none
of A's details may appear in it; A must still reach the page.

The shop has no customer notification page and no customer credit page: notices
go out by SMS or email, and the khata is a staff screen. The ten customer-owned
routes in the inventory are the ones tested here.

This file does not use ``parametrize``: each test names one object, so a failure
says which object and which side (another customer, or its owner).
"""

from __future__ import annotations

from urllib.parse import quote

import pytest
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Address, User
from apps.accounts.services import archive_address, create_address
from apps.core.route_access import CUSTOMER_OBJECT, ROUTES
from apps.orders.models import Order
from apps.orders.tests.factories import OrderFactory, OrderItemFactory
from apps.orders.tests.invoice_helpers import fill_shop_details, sent_out_order
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# A's own details, chosen so no page shown to B can match them by accident.
A_NAME = "ASHA-OWNER-MARKER"
A_PHONE = "+919876500057"
A_LINE = "OWNER-LINE-MARKER"
A_ADDRESS_NAME = "OWNER-ADDRESS-NAME-MARKER"
A_NUMBER = "BS/26-27/57"

# One sample address for the guest matrix, where no object has to exist.
SAMPLE_GROUP = "00000000-0000-4000-8000-000000000057"

OBJECT_ROUTES = [key for key, entry in ROUTES.items() if entry.access == CUSTOMER_OBJECT]


def _customer() -> User:
    return UserFactory()


def _client(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _order(owner: User, **fields: object) -> Order:
    """A's order, with A's own name, phone and address frozen on it."""
    return OrderFactory(
        user=owner,
        order_number=A_NUMBER,
        ship_name=A_NAME,
        ship_phone=A_PHONE,
        ship_line1=A_LINE,
        **fields,
    )


def _order_with_item(owner: User, **fields: object) -> Order:
    order = _order(owner, **fields)
    OrderItemFactory(order=order, product_name="A's line")
    return order


def _saved_address(owner: User, *, line1: str = A_LINE) -> Address:
    return create_address(
        owner,
        recipient_name=A_ADDRESS_NAME,
        recipient_phone="9876543210",
        line1=line1,
        city="Indore",
        state="Madhya Pradesh",
        pincode="452012",
        label="HOME",
    )


def _assert_hidden_from_b(response: HttpResponse) -> None:
    """The answer is a plain 404 and it carries none of A's details."""
    html = response.content.decode()

    assert response.status_code == 404
    for secret in (A_NAME, A_PHONE, A_LINE, A_ADDRESS_NAME, A_NUMBER):
        assert secret not in html


def _assert_same_404(foreign: HttpResponse, missing: HttpResponse) -> None:
    """Another person's object and a missing one give the same page."""
    assert foreign.status_code == missing.status_code
    assert foreign.content == missing.content


# ---------------------------------------------------------------------------
# The order detail
# ---------------------------------------------------------------------------
def test_order_detail_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order_with_item(owner)

    response = _client(other).get(reverse("order_detail", args=[order.checkout_group]))

    _assert_hidden_from_b(response)


def test_order_detail_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order_with_item(owner)

    response = _client(owner).get(reverse("order_detail", args=[order.checkout_group]))

    assert response.status_code == 200
    assert A_LINE in response.content.decode()


def test_the_404_page_for_another_persons_order_is_the_missing_one() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)
    client = _client(other)

    foreign = client.get(reverse("order_detail", args=[order.checkout_group]))
    missing = client.get(reverse("order_detail", args=[SAMPLE_GROUP]))

    _assert_same_404(foreign, missing)


# ---------------------------------------------------------------------------
# The order confirmation page
# ---------------------------------------------------------------------------
def test_order_confirmation_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order_with_item(owner)

    response = _client(other).get(reverse("order_confirmation", args=[order.checkout_group]))

    _assert_hidden_from_b(response)


def test_order_confirmation_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order_with_item(owner)

    response = _client(owner).get(reverse("order_confirmation", args=[order.checkout_group]))

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------
def test_order_cancel_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)

    response = _client(other).get(reverse("order_cancel", args=[order.checkout_group]))

    _assert_hidden_from_b(response)


def test_order_cancel_post_by_another_customer_changes_nothing() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)

    response = _client(other).post(
        reverse("order_cancel", args=[order.checkout_group]), {"reason": "trying"}
    )

    _assert_hidden_from_b(response)
    order.refresh_from_db()
    assert order.status == Order.Status.PLACED
    assert order.status_logs.count() == 0


def test_order_cancel_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order(owner)

    response = _client(owner).get(reverse("order_cancel", args=[order.checkout_group]))

    assert response.status_code == 200


def test_a_second_cancel_post_changes_nothing() -> None:
    owner = _customer()
    order = _order(owner)
    client = _client(owner)
    url = reverse("order_cancel", args=[order.checkout_group])

    client.post(url, {"reason": "changed my mind"})
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED
    cancelled_at = order.cancelled_at

    client.post(url, {"reason": "changed my mind"})

    order.refresh_from_db()
    assert order.cancelled_at == cancelled_at
    assert order.status_logs.filter(to_status=Order.Status.CANCELLED).count() == 1


# ---------------------------------------------------------------------------
# The invoice PDF
# ---------------------------------------------------------------------------
def _sent_out(owner: User) -> Order:
    """A really sent-out order, so it has the one tax invoice a PDF needs."""
    fill_shop_details()
    order, _invoice = sent_out_order(customer=owner)
    return order


def test_order_invoice_pdf_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _sent_out(owner)

    response = _client(other).get(reverse("order_invoice_pdf", args=[order.checkout_group]))

    _assert_hidden_from_b(response)


def test_order_invoice_pdf_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _sent_out(owner)

    response = _client(owner).get(reverse("order_invoice_pdf", args=[order.checkout_group]))

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/pdf")


# ---------------------------------------------------------------------------
# The address book
# ---------------------------------------------------------------------------
def test_address_edit_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    address = _saved_address(owner)

    response = _client(other).get(reverse("address_edit", args=[address.pk]))

    _assert_hidden_from_b(response)


def test_address_edit_is_open_to_its_owner() -> None:
    owner = _customer()
    address = _saved_address(owner)

    response = _client(owner).get(reverse("address_edit", args=[address.pk]))

    assert response.status_code == 200
    assert A_ADDRESS_NAME in response.content.decode()


def test_address_archive_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    address = _saved_address(owner)

    response = _client(other).post(reverse("address_archive", args=[address.pk]))

    _assert_hidden_from_b(response)
    address.refresh_from_db()
    assert address.is_active is True


def test_address_archive_is_open_to_its_owner() -> None:
    owner = _customer()
    address = _saved_address(owner)

    response = _client(owner).post(reverse("address_archive", args=[address.pk]))

    assert response.status_code == 302
    address.refresh_from_db()
    assert address.is_active is False


def test_address_set_default_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    _saved_address(owner)
    address = _saved_address(owner, line1="99 Second Road")

    response = _client(other).post(reverse("address_set_default", args=[address.pk]))

    _assert_hidden_from_b(response)
    address.refresh_from_db()
    assert address.is_default is False


def test_address_set_default_is_open_to_its_owner() -> None:
    owner = _customer()
    _saved_address(owner)
    address = _saved_address(owner, line1="99 Second Road")

    response = _client(owner).post(reverse("address_set_default", args=[address.pk]))

    assert response.status_code == 302
    address.refresh_from_db()
    assert address.is_default is True


def test_an_archived_address_is_hidden_like_a_missing_one() -> None:
    owner = _customer()
    address = _saved_address(owner)
    archive_address(owner, address.pk)
    client = _client(owner)

    archived = client.get(reverse("address_edit", args=[address.pk]))
    missing = client.get(reverse("address_edit", args=[999999]))

    _assert_same_404(archived, missing)


def test_the_404_page_for_another_persons_address_is_the_missing_one() -> None:
    owner, other = _customer(), _customer()
    address = _saved_address(owner)
    client = _client(other)

    foreign = client.get(reverse("address_edit", args=[address.pk]))
    missing = client.get(reverse("address_edit", args=[999999]))

    _assert_same_404(foreign, missing)


# ---------------------------------------------------------------------------
# The payment pages, which take an order number in the path
# ---------------------------------------------------------------------------
def test_payment_start_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)

    response = _client(other).post(reverse("payment_start", args=[order.order_number]))

    _assert_hidden_from_b(response)
    assert order.payments.count() == 0


def test_payment_start_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order(owner)

    response = _client(owner).post(reverse("payment_start", args=[order.order_number]))

    # Nothing is due online on this order, so the page sends the customer back
    # to the order with a message instead of starting a payment.
    assert response.status_code == 302
    assert response["Location"] == reverse("order_detail", args=[order.checkout_group])


def test_payment_return_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)

    response = _client(other).get(reverse("payment_return", args=[order.order_number]))

    _assert_hidden_from_b(response)


def test_payment_return_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order(owner)

    response = _client(owner).get(reverse("payment_return", args=[order.order_number]))

    assert response.status_code == 200


def test_payment_status_is_hidden_from_another_customer() -> None:
    owner, other = _customer(), _customer()
    order = _order(owner)

    response = _client(other).get(reverse("payment_status", args=[order.order_number]))

    _assert_hidden_from_b(response)


def test_payment_status_is_open_to_its_owner() -> None:
    owner = _customer()
    order = _order(owner)

    response = _client(owner).get(reverse("payment_status", args=[order.order_number]))

    assert response.status_code == 200


def test_an_order_number_that_differs_only_in_case_is_404() -> None:
    owner = _customer()
    order = _order(owner)
    path = f"/payments/status/{quote(order.order_number.lower())}/"

    response = _client(owner).get(path)

    assert response.status_code == 404


def test_an_order_number_that_differs_only_in_spacing_is_404() -> None:
    owner = _customer()
    order = _order(owner)
    path = f"/payments/status/{quote(order.order_number)}%20/"

    response = _client(owner).get(path)

    assert response.status_code == 404


def test_another_customers_order_with_a_similar_number_stays_hidden() -> None:
    owner, other = _customer(), _customer()
    _order(owner)
    theirs = OrderFactory(user=other, order_number="BS/26-27/570")

    response = _client(owner).get(reverse("payment_status", args=[theirs.order_number]))

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# A guest on every customer-owned route
# ---------------------------------------------------------------------------
def _sample_url(key: str) -> str:
    """One address for a customer-owned route, with sample arguments."""
    if key.startswith("address_"):
        return reverse(key, args=[1])
    if key.startswith("payment_"):
        return reverse(key, args=[A_NUMBER])
    return reverse(key, args=[SAMPLE_GROUP])


@pytest.mark.parametrize("key", OBJECT_ROUTES)
def test_a_guest_is_sent_to_the_shop_login(key: str) -> None:
    response = Client().get(_sample_url(key))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_customer_object_list_is_the_ten_routes_the_slice_names() -> None:
    assert sorted(OBJECT_ROUTES) == [
        "address_archive",
        "address_edit",
        "address_set_default",
        "order_cancel",
        "order_confirmation",
        "order_detail",
        "order_invoice_pdf",
        "payment_return",
        "payment_start",
        "payment_status",
    ]
