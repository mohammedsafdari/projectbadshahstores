"""Reset one staff member's second factor from the server (D103).

The owner uses this when the admin itself cannot be reached: their own phone is
lost, or the only account with the reset action is the one locked out. It does
exactly what the admin action does, with no signed-in actor:

    python manage.py reset_staff_2fa 9876543210
    python manage.py reset_staff_2fa 9876543210 --hours 48

Never print the phone number back: the command confirms the account by the
staff member's name only, and the runbook tells the owner what to do next.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext_lazy as _

from apps.accounts.staff_login import find_staff_user
from apps.accounts.staff_two_factor import ENROL_WINDOW_HOURS, reset_staff_two_factor


class Command(BaseCommand):
    """Remove the devices and open a new enrolment window for one staff account."""

    help = "Reset a staff member's authenticator app and recovery codes."

    def add_arguments(self, parser) -> None:
        # A positional phone is what the owner reads off the staff list; the
        # window is an option because 24 hours is the normal answer.
        parser.add_argument("phone", help="The staff account's phone number.")
        parser.add_argument(
            "--hours",
            type=int,
            default=ENROL_WINDOW_HOURS,
            help="How long the new enrolment window stays open.",
        )

    def handle(self, *args, **options) -> None:
        user = find_staff_user(str(options["phone"]))
        if user is None:
            # The message names no phone and no account: it says what to fix.
            raise CommandError(_("No active staff account was found for that phone number."))
        hours = int(options["hours"])
        if hours < 1:
            raise CommandError(_("--hours must be at least 1."))
        reset_staff_two_factor(actor=None, user=user, hours=hours)
        self.stdout.write(
            self.style.SUCCESS(
                f"Two-factor authentication was reset for {user.full_name or 'that account'}. "
                f"The window is open for {hours} hour(s); the person must enrol again."
            )
        )
