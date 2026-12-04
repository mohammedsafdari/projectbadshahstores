"""Admin registration for the custom User model and the capability matrix."""

from typing import cast

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import UserChangeForm as AuthUserChangeForm
from django.contrib.auth.forms import UserCreationForm as AuthUserCreationForm
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse

from apps.accounts.capabilities import (
    MATRIX_ROLES,
    ROLE_OWNER,
    Capability,
    default_allowed,
)
from apps.accounts.capability_services import RoleCapabilityError, set_role_capabilities
from apps.accounts.models import RoleCapability, User
from apps.accounts.owner_protection import (
    RIGHTS_FIELDS,
    OwnerProtectionError,
    StaffRightsError,
    change_staff_rights,
    guard_last_owner,
    guard_owner_device_reset,
    record_refusal,
)
from apps.accounts.staff_two_factor import enrolment_deadline, reset_staff_two_factor
from apps.accounts.verification import invalidate_email_codes
from apps.core.phone import normalise_phone


class UserChangeForm(AuthUserChangeForm):
    """Change form that shows the password read-only with a change-password link."""

    class Meta:
        model = User
        fields = "__all__"

    def clean_phone(self):
        return self._clean_phone(self.cleaned_data.get("phone"))

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if not email:
            return email
        if not email.strip():
            return None
        return email.strip().lower()

    def clean(self):
        # The uniqueness check runs here, not inside clean_phone, because the
        # account space (is_staff) is only reliable once every field is clean.
        # Two accounts with one phone may exist when one is staff and one is a
        # customer (D72).
        cleaned = super().clean()
        self._check_duplicates(cleaned)
        return cleaned

    def _clean_phone(self, raw_phone):
        if raw_phone is None:
            return raw_phone
        try:
            normalised = normalise_phone(raw_phone)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return normalised

    def _check_duplicates(self, cleaned):
        # Only the same account space is compared: a staff account and a
        # customer account may share a phone and an email (D72).
        is_staff = bool(cleaned.get("is_staff", self.instance.is_staff))
        phone = cleaned.get("phone")
        email = cleaned.get("email")
        if phone:
            query = User.objects.filter(phone=phone, is_active=True, is_staff=is_staff)
            if self.instance and self.instance.pk:
                query = query.exclude(pk=self.instance.pk)
            if query.exists():
                self.add_error("phone", "A user with this phone number already exists.")
        if email:
            query = User.objects.filter(email=email, is_active=True, is_staff=is_staff)
            if self.instance and self.instance.pk:
                query = query.exclude(pk=self.instance.pk)
            if query.exists():
                self.add_error("email", "A user with this email address already exists.")


class UserAddForm(AuthUserCreationForm):
    """Add form that provides password1/password2 and all add_fieldsets fields."""

    class Meta:
        model = User
        fields = (
            "phone",
            "full_name",
            "email",
            "role",
            "is_active",
            "is_staff",
            "is_superuser",
            "groups",
        )

    def clean_phone(self):
        return self._clean_phone(self.cleaned_data.get("phone"))

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if not email:
            return email
        email = email.strip().lower()
        if not email:
            return None
        return email

    def clean(self):
        # Same reason as UserChangeForm: a staff account may share a phone or
        # an email with a customer account, so the duplicate check must know
        # the account space (D72).
        # clean() can be None in django-stubs, so fall back to an empty dict.
        cleaned = super().clean() or {}
        is_staff = bool(cleaned.get("is_staff"))
        phone = cleaned.get("phone")
        email = cleaned.get("email")
        if phone and User.objects.filter(phone=phone, is_active=True, is_staff=is_staff).exists():
            self.add_error("phone", "A user with this phone number already exists.")
        if email and User.objects.filter(email=email, is_active=True, is_staff=is_staff).exists():
            self.add_error("email", "A user with this email address already exists.")
        return cleaned

    def _clean_phone(self, raw_phone):
        try:
            normalised = normalise_phone(raw_phone)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return normalised


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = UserChangeForm
    add_form = UserAddForm

    list_display = ("phone", "full_name", "role", "is_staff", "is_active")
    list_filter = ("role", "is_staff", "is_active")
    search_fields = ("phone", "email", "full_name")
    ordering = ("phone",)

    fieldsets = (
        (None, {"fields": ("phone", "password")}),
        ("Personal info", {"fields": ("full_name", "email", "role")}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        (
            "Important dates",
            {"fields": ("created_at", "updated_at", "phone_verified_at", "email_verified_at")},
        ),
        (
            # The second factor is reset with the action below, never typed:
            # the window is read-only and the flag is cleared by the reset (D103).
            "Staff security",
            {"fields": ("must_change_password", "two_factor_enrol_until")},
        ),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "phone",
                    "password1",
                    "password2",
                    "full_name",
                    "email",
                    "role",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                ),
            },
        ),
    )

    readonly_fields = (
        "created_at",
        "updated_at",
        "phone_verified_at",
        "email_verified_at",
        "two_factor_enrol_until",
    )

    # The Django admin gives a non-owner nothing (D104): the user list holds
    # every phone number and every role, so only an owner may open it at all.
    def has_module_permission(self, request: HttpRequest) -> bool:
        return _can_manage_capabilities(request.user)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return _can_manage_capabilities(request.user)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return _can_manage_capabilities(request.user)

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return _can_manage_capabilities(request.user)

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        # Accounts are deactivated, never deleted (D72).
        return False

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return self.readonly_fields
        return (*self.readonly_fields, "is_superuser", "groups", "user_permissions")

    def get_fieldsets(self, request, obj=None):
        # On the add page, non-superusers must not be able to create a
        # superuser, so remove is_superuser and user_permissions from the add
        # form for them. Django admin renders add_fieldsets for obj=None.
        if not request.user.is_superuser and obj is None:
            add_fieldsets = []
            for label, options in self.add_fieldsets:
                fields = tuple(
                    f for f in options["fields"] if f not in ("is_superuser", "user_permissions")
                )
                add_fieldsets.append((label, {**options, "fields": fields}))
            return add_fieldsets
        return super().get_fieldsets(request, obj)

    @admin.action(description="Reset two-factor authentication")
    def reset_two_factor(self, request, queryset):
        """Remove a staff member's devices and open a fresh 24-hour window.

        The owner is the only person who may run it; the reset also ends that
        person's open sessions and writes one audit row and one event (D103).
        """
        actor = request.user
        if not _can_manage_capabilities(actor):
            messages.error(request, "Only the owner can reset two-factor authentication.")
            return
        changed = 0
        # ``queryset.filter(is_staff=True)`` skips a customer row by mistake:
        # a customer has no second factor to reset.
        for user in queryset.filter(is_staff=True):
            try:
                # The last owner cannot reset their own devices into a lock-out
                # (D104); somebody else may always reset them.
                guard_owner_device_reset(actor=cast(User, actor), user=user)
            except OwnerProtectionError as error:
                # The event is written here, outside any transaction, so it
                # survives the refusal.
                record_refusal(cast(User, actor), user, error.reason)
                messages.error(request, str(error))
                continue
            reset_staff_two_factor(actor=cast(User, actor), user=user)
            changed += 1
        messages.success(request, f"Reset two-factor authentication for {changed} account(s).")

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        """Refuse a last-owner change BEFORE Django opens its transaction.

        Django wraps the whole change form in ``transaction.atomic()``, so an
        event written inside ``save_model`` would roll back with the refusal.
        This method runs outside that block: it checks the posted values first,
        records ``owner_protection_refused`` and answers 403 (D104).
        """
        if request.method == "POST" and object_id is not None:
            target = self.get_object(request, unquote(object_id))
            if target is not None:
                self._guard_posted_rights(request, target)
        return super().changeform_view(request, object_id, form_url, extra_context)

    def _guard_posted_rights(self, request, target: User) -> None:
        """Check the posted rights against the last-owner rule (D104)."""
        actor = request.user if isinstance(request.user, User) else None
        posted_role = request.POST.get("role", target.role)
        try:
            # A checkbox that is absent means "off": that is how the admin form
            # sends an unticked is_active or is_staff box.
            guard_last_owner(
                target,
                actor=actor,
                deactivating=target.is_active and "is_active" not in request.POST,
                demoting=target.role == ROLE_OWNER and posted_role != ROLE_OWNER,
                unstaffing=target.is_staff and "is_staff" not in request.POST,
            )
        except OwnerProtectionError as error:
            if actor is not None:
                record_refusal(actor, target, error.reason)
            raise PermissionDenied(str(error)) from error

    def save_model(self, request, obj, form, change):
        """Route a rights change through the owner-only service (D104).

        A role, ``is_staff`` or ``is_active`` change is the one thing this page
        may not write by itself: the service protects the last owner, writes
        the audit row and ends that person's sessions. Everything else on the
        form is saved by Django as usual.
        """
        if change:
            # ``changed_data`` lists the field names the person really edited,
            # so an untouched form changes no rights and bumps no session.
            posted = {field: getattr(obj, field) for field in RIGHTS_FIELDS}
            edited = {field: value for field, value in posted.items() if field in form.changed_data}
            if edited:
                try:
                    change_staff_rights(request.user, obj, note="Staff rights (admin)", **edited)
                except (OwnerProtectionError, StaffRightsError) as error:
                    # A refusal is a 403 page: the change never happens.
                    messages.error(request, str(error))
                    raise PermissionDenied(str(error)) from error
        # A staff account the owner creates starts with a forced password change
        # and a 24-hour window to set up its app (D103, decision 8): the owner
        # hands over a first password, and the person chooses their own and
        # enrols before any screen answers.
        if not change and obj.is_staff:
            obj.must_change_password = True
            obj.two_factor_enrol_until = enrolment_deadline()
        # A changed contact detail must be verified again (D71). The verified
        # times are read-only, so the form can never set them directly.
        if "phone" in form.changed_data:
            obj.phone_verified_at = None
        if "email" in form.changed_data:
            obj.email_verified_at = None
            # A code asked for before the change must not verify the new
            # address (D71 limit, closed by D73).
            invalidate_email_codes(obj)
        super().save_model(request, obj, form, change)


ROLE_LABELS: dict[str, str] = dict(User.ROLE_CHOICES)


def _can_manage_capabilities(user: object) -> bool:
    """Only an active staff superuser or OWNER may open or save the matrix."""
    if not isinstance(user, User):
        return False
    return user.is_active and user.is_staff and (user.is_superuser or user.role == ROLE_OWNER)


def _stored_overrides() -> dict[tuple[str, str], bool]:
    """Every stored cell in one query, keyed by (role, capability)."""
    return {(row.role, row.capability): row.allowed for row in RoleCapability.objects.all()}


def _matrix_rows(stored: dict[tuple[str, str], bool]) -> list[dict[str, object]]:
    """One row per capability, with one cell per editable role."""
    rows: list[dict[str, object]] = []
    for capability in Capability.values:
        cells = []
        for role in MATRIX_ROLES:
            # A missing row falls back to the documented default, so the box
            # always shows the value that is actually in force (D75).
            allowed = stored.get(
                (role, capability),
                default_allowed(role, capability),
            )
            cells.append(
                {
                    "role": role,
                    "allowed": allowed,
                    "input_name": f"cap_{role}_{capability}",
                }
            )
        rows.append(
            {
                "capability": capability,
                "label": Capability(capability).label,
                "cells": cells,
            }
        )
    return rows


@admin.register(RoleCapability)
class RoleCapabilityAdmin(admin.ModelAdmin):
    """The owner-editable capability matrix (D75).

    The raw rows are never edited one by one: every visit opens the matrix, and
    every save goes through ``set_role_capabilities`` so an unchanged submit
    writes nothing.
    """

    list_display = ("role", "capability", "allowed", "updated_by", "updated_at")

    def has_module_permission(self, request: HttpRequest) -> bool:
        return _can_manage_capabilities(request.user)

    def has_view_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return _can_manage_capabilities(request.user)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

    def get_urls(self) -> list[URLPattern]:
        # Custom pages come first, like the Stock screens (D45).
        custom = [
            path(
                "matrix/",
                self.admin_site.admin_view(self.matrix_view),
                name="accounts_rolecapability_matrix",
            ),
        ]
        return custom + super().get_urls()

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, object] | None = None,
    ) -> HttpResponse:
        """There is only the matrix, so the list URL opens it.

        The permission is checked here as well: without it a non-owner would
        get a redirect instead of the 403 the admin lockdown promises (D104).
        """
        if not _can_manage_capabilities(request.user):
            raise PermissionDenied
        return HttpResponseRedirect(reverse("admin:accounts_rolecapability_matrix"))

    def matrix_view(self, request: HttpRequest) -> HttpResponse:
        """Show and save the whole matrix; each changed cell gets an audit row."""
        if not _can_manage_capabilities(request.user):
            raise PermissionDenied

        if request.method == "POST":
            return self._save_matrix(request)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Role capabilities",
            "roles": [(role, ROLE_LABELS[role]) for role in MATRIX_ROLES],
            "owner_label": ROLE_LABELS[ROLE_OWNER],
            "rows": _matrix_rows(_stored_overrides()),
            "owner_checked": True,
        }
        return TemplateResponse(
            request,
            "admin/accounts/rolecapability/matrix.html",
            context,
        )

    def _save_matrix(self, request: HttpRequest) -> HttpResponse:
        """Turn the posted boxes into one service call per editable role."""
        # The caller checked the matrix permission, so request.user is a real User.
        actor = cast(User, request.user)
        changed = 0
        for role in MATRIX_ROLES:
            # A cleared checkbox is simply absent from POST, so read every
            # capability and treat absence as "not allowed".
            posted = {
                capability: request.POST.get(f"cap_{role}_{capability}") == "on"
                for capability in Capability.values
            }
            try:
                changed += len(set_role_capabilities(actor, role, posted))
            except RoleCapabilityError as error:
                messages.error(request, str(error))
                return HttpResponseRedirect(reverse("admin:accounts_rolecapability_matrix"))

        if changed:
            messages.success(request, f"Saved {changed} capability change(s).")
        else:
            messages.info(request, "Nothing changed.")
        return HttpResponseRedirect(reverse("admin:accounts_rolecapability_matrix"))
