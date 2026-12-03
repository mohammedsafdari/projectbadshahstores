"""The shop's language middleware (D92).

Django's ``LocaleMiddleware`` reads the language from the language cookie and
from the ``Accept-Language`` header. The shop keeps that rule everywhere except
the staff and admin areas, which always stay English so the people who run the
shop work in one language whatever a visitor chose. No URL carries a language
prefix, so the sitemap, the canonical links, robots.txt and the PWA keep their
addresses.
"""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest
from django.middleware.locale import LocaleMiddleware
from django.utils import translation

from apps.core.staff_paths import is_staff_path

# The prefixes of badshahstore/urls.py that must stay English are read from
# ADMIN_URL_PATH and the fixed staff prefix by the shared helper (D103).
# The staff reports sit under /staff/, so that prefix covers them too.


class ShopLocaleMiddleware(LocaleMiddleware):
    """Django's language choice, except the staff and admin pages stay English."""

    def process_request(self, request: HttpRequest) -> None:
        super().process_request(request)
        if is_staff_path(request.path_info):
            # Django has already read the cookie and the header. Putting the
            # shop's own language back means every staff page renders in
            # English, and process_response then reports that same language.
            translation.activate(settings.LANGUAGE_CODE)
            request.LANGUAGE_CODE = translation.get_language()
