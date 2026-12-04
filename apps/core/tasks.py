"""Scheduled core jobs (D94, D104).

Two jobs: Django's own session clean-up, which deletes the expired rows of the
session table, and the nightly expiry of approval requests older than 48 hours.
"""

from __future__ import annotations

from celery import shared_task
from django.core.management import call_command


@shared_task
def clear_expired_sessions() -> None:
    """Delete every session row whose expiry has passed (D94).

    The project keeps its sessions in the database (Django's default), and a
    guest cart lives inside its session, so without this job the table only
    grows and old guest carts are never forgotten.

    ``clearsessions`` is Django's own management command; ``call_command`` runs
    a management command as a plain function, which is what a task needs (a
    task cannot type a command into a terminal).
    """
    call_command("clearsessions")


@shared_task
def expire_approval_requests() -> int:
    """Mark every approval request older than 48 hours EXPIRED (D104).

    A request that nobody decided must never run later by accident, so the
    nightly run gives it a final state. The task is idempotent: a second run
    finds nothing to do.
    """
    # Imported inside the task so the Celery worker does not load the whole
    # approval module until this job actually runs.
    from apps.core.approvals import expire_requests

    return expire_requests()
