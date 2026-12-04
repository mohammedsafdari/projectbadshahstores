"""Which admin models a non-owner may open (D104).

The rule after Slice 59b: the Django admin gives a non-owner staff member
nothing, except the short list in ``NON_OWNER_ADMIN_MODELS``. Each of those
models has its own capability gate in its admin class (``STOCK_WRITE`` for the
stock screen, ``EXPORT_CSV`` for the catalogue, ``MANAGE_PROMOTIONS`` for the
coupon screens, ``VIEW_PAYMENTS`` for the gateway events), and
``StaffAdminSite`` refuses anything outside the list before Django runs a view.
A test walks every registered model in both directions, so a model that opens
without being named here fails the suite.

Every other model is owner-only: the user list, the capability matrix, the
security trail, the audit log, the shop settings, the credit and refund models,
the approval queue, the two-factor devices, groups and permissions.
"""

from __future__ import annotations

from django.http import HttpRequest

from apps.accounts.capabilities import ROLE_OWNER
from apps.accounts.models import User

# app_label, model_name pairs a non-owner may still open. Everything else is
# owner-only. Keeping this list short is the point of the slice.
NON_OWNER_ADMIN_MODELS: frozenset[tuple[str, str]] = frozenset(
    {
        # The shelf, behind ``STOCK_WRITE``.
        ("inventory", "stockitem"),
        # The catalogue rows a data file needs, behind ``EXPORT_CSV``.
        ("catalog", "product"),
        ("catalog", "productvariant"),
        # Coupons, banners and featured products, behind ``MANAGE_PROMOTIONS``.
        ("promotions", "coupon"),
        ("promotions", "couponredemption"),
        ("promotions", "banner"),
        ("promotions", "featuredproduct"),
        # The gateway's own events, which carry no customer data, behind
        # ``VIEW_PAYMENTS``.
        ("payments", "webhookevent"),
    }
)


def is_owner_user(user: object) -> bool:
    """True for an active staff superuser or an active staff OWNER.

    ``isinstance`` narrows the type: an anonymous user or a customer object is
    simply not an owner.
    """
    if not isinstance(user, User):
        return False
    if not user.is_active or not user.is_staff:
        return False
    return bool(user.is_superuser or user.role == ROLE_OWNER)


def may_open_admin_model(user: object, app_label: str, model_name: str) -> bool:
    """Whether this person may open one model's admin screens at all."""
    if is_owner_user(user):
        return True
    return (app_label, model_name) in NON_OWNER_ADMIN_MODELS


class OwnerOnlyAdminMixin:
    """Five permission methods that allow an owner and nobody else.

    Django asks these before it renders a list, an add page, a change page or a
    delete page, so overriding all five is what makes the model invisible *and*
    unreachable by URL.
    """

    def has_module_permission(self, request: HttpRequest) -> bool:
        return is_owner_user(request.user)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return is_owner_user(request.user)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return is_owner_user(request.user)

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return is_owner_user(request.user)

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return is_owner_user(request.user)
