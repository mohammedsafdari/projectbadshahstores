"""URLs of the Approvals screen (D104).

They sit under ``/staff/`` and are included before the wider staff include, so
the fixed prefix wins over the empty storefront pattern.
"""

from django.urls import path

from apps.core import approval_views

urlpatterns = [
    path("", approval_views.approvals_page, name="staff_approvals"),
    path(
        "<int:request_id>/approve/",
        approval_views.approve_view,
        name="staff_approval_approve",
    ),
    path(
        "<int:request_id>/reject/",
        approval_views.reject_view,
        name="staff_approval_reject",
    ),
]
