"""The login-step routes under ``/staff/2fa/`` (D103, Slice 59).

They sit before the staff screens' include in ``badshahstore/urls.py`` so the
gate can tell them apart by path. Every one of them needs a staff password
sign-in and none of them needs a verified device, which is exactly the access
class ``STAFF_LOGIN_STEP`` in the route inventory.
"""

from django.urls import path

from apps.accounts import staff_2fa_views

urlpatterns = [
    path("", staff_2fa_views.staff_2fa_verify, name="staff_2fa_verify"),
    path("enrol/", staff_2fa_views.staff_2fa_enrol, name="staff_2fa_enrol"),
    path(
        "recovery-codes/",
        staff_2fa_views.staff_2fa_recovery_codes,
        name="staff_2fa_recovery_codes",
    ),
]
