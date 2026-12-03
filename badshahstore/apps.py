"""Project-level Django configuration (D103, Slice 59).

``AdminConfig.default_site`` is the one supported way to swap Django's admin
site class: the admin's ``site`` object is a lazy proxy that builds whatever
this setting names, on first use. Replacing the app entry with this subclass
(and leaving the name and the label alone) keeps ``admin:`` names, the admin's
own migrations and every ``@admin.register`` call working unchanged.
"""

from django.contrib.admin.apps import AdminConfig


class BadshahAdminConfig(AdminConfig):
    """Django's admin, with the shop's login form and password-change hook."""

    default_site = "apps.accounts.admin_site.StaffAdminSite"
