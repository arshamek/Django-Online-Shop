from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.audit import access as audit_access
from apps.audit import services as audit
from apps.audit.actor import acting_as
from apps.audit.models import AuditLog

from .models import AccountStatus, Address, CustomerProfile, SessionEnd, User, UserSession
from .roles import ROLE_PERMISSIONS
from .services import sessions as session_service


class UserCreationForm(AdminUserCreationForm):
    class Meta:
        model = User
        fields = ("email", "phone")


class UserForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    """
    Account administration, hardened against privilege escalation:

    * Only a Super Admin can create users here, see or edit staff / superuser accounts, or change `is_staff`,
      `is_superuser`, groups or user permissions. Everybody else is read-limited to customer accounts.
    * Nobody can edit their own access fields (no self-promotion, no accidental self-lockout).
    * Every access change is audited with before/after values, in the same transaction as the change.
    * Group / permission m2m changes additionally pass through the signal guards in `accounts.signals`.
    """

    ACCESS_FIELDS = ("is_staff", "is_superuser", "groups", "user_permissions")
    SENSITIVE_FIELDS = ("is_staff", "is_superuser", "status")

    form = UserForm
    add_form = UserCreationForm
    ordering = ("-created_at",)
    list_display = ("email", "phone", "first_name", "last_name", "status", "is_staff", "created_at")
    list_filter = ("status", "is_staff", "is_superuser", "groups")
    search_fields = ("email", "phone", "first_name", "last_name")
    readonly_fields = (
        "public_id",
        "last_login",
        "created_at",
        "updated_at",
        "password_changed_at",
        "failed_login_count",
        "locked_until",
    )
    fieldsets = (
        (None, {"fields": ("email", "phone", "password")}),
        ("Personal", {"fields": ("first_name", "last_name")}),
        (
            "State",
            {"fields": ("status", "email_verified_at", "phone_verified_at", "failed_login_count", "locked_until")},
        ),
        ("Access", {"fields": ACCESS_FIELDS}),
        ("Dates", {"fields": ("public_id", "last_login", "created_at", "updated_at", "password_changed_at")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "phone", "password1", "password2", "is_staff")}),
    )

    # ------------------------------------------------------------------------------------ who may do what
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(is_staff=False, is_superuser=False)  # staff accounts are invisible to non-superusers

    def has_add_permission(self, request):
        return bool(request.user.is_superuser and super().has_add_permission(request))

    def has_change_permission(self, request, obj=None):
        if obj is not None and (obj.is_staff or obj.is_superuser) and not request.user.is_superuser:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.pk == request.user.pk or obj.is_superuser) and not request.user.is_superuser:
            return False
        if obj is not None and obj.pk == request.user.pk:
            return False  # nobody deletes themselves from the admin
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser or (obj is not None and obj.pk == request.user.pk):
            readonly += list(self.ACCESS_FIELDS)
        if obj is not None and obj.pk == request.user.pk:
            readonly.append("status")  # nobody suspends or deactivates themselves (same rule as the staff API)
        return readonly

    # ------------------------------------------------------------------------------------------- writes
    def save_model(self, request, obj, form, change):
        changed = set(form.changed_data)
        if not request.user.is_superuser and changed & set(self.ACCESS_FIELDS):
            raise PermissionDenied("Only a Super Admin can change access fields.")
        sensitive = [f for f in self.SENSITIVE_FIELDS if f in changed]
        if change:
            self._refuse_removing_last_super_admin(obj)
        obj._access_audit_handled = True  # audited below (the model-save safety net would only duplicate it)
        super().save_model(request, obj, form, change)
        if sensitive or not change:
            audit.record(
                "staff.user.created" if not change else "staff.user.access_changed",
                request=request,
                target=obj,
                fields=sorted(sensitive),
                before={f: str(form.initial.get(f)) for f in sensitive} if change else {},
                after={f: str(getattr(obj, f)) for f in sensitive},
            )

    @staticmethod
    def _refuse_removing_last_super_admin(obj) -> None:
        """The last active Super Admin cannot lose the flag or be suspended / deactivated (same rule as the API)."""
        stored = User.objects.filter(pk=obj.pk).values("is_superuser", "status").first()
        if not stored or not (stored["is_superuser"] and stored["status"] == AccountStatus.ACTIVE):
            return
        if obj.is_superuser and obj.status == AccountStatus.ACTIVE:
            return
        others = User.objects.filter(is_superuser=True, status=AccountStatus.ACTIVE).exclude(pk=obj.pk).exists()
        if not others:
            raise PermissionDenied("The last active Super Admin cannot be demoted, suspended or deactivated.")

    def user_change_password(self, request, id, form_url=""):
        """Setting someone's password here is audited and ends their sessions (unless it is your own password)."""
        with transaction.atomic():
            response = super().user_change_password(request, id, form_url)
            if request.method == "POST" and response.status_code == 302:
                target = User.objects.filter(pk=id).first()
                if target is not None:
                    revoked = 0
                    if target.pk != request.user.pk:
                        revoked = session_service.revoke_user_sessions(target, SessionEnd.PASSWORD_RESET)
                    audit.record(
                        "staff.user.password_set_by_admin",
                        request=request,
                        target=target,
                        target_is_staff=target.is_staff,
                        revoked_sessions=revoked,
                    )
            return response

    def save_related(self, request, form, formsets, change):
        # Groups / permissions are saved here; the m2m signal attributes the audit rows to this actor.
        with acting_as(request.user):
            super().save_related(request, form, formsets, change)

    def delete_model(self, request, obj):
        audit.record("staff.user.deleted", request=request, target=obj, was_staff=obj.is_staff)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        with transaction.atomic():  # admin list actions are not atomic by default
            for obj in queryset:
                audit.record("staff.user.deleted", request=request, target=obj, was_staff=obj.is_staff)
            super().delete_queryset(request, queryset)


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(DjangoGroupAdmin):
    """
    Django's stock group editor let any user holding `auth.change_group` edit permissions without the Super Admin
    check and without an actor on the audit rows. Hardened:

    * the whole module is Super Admin only (no role or ad-hoc grant can open it),
    * the six role groups are read-only here (they are defined in `accounts.roles` and synchronised from code;
      the signal guard refuses manual changes as well),
    * changes are attributed to the acting Super Admin and audited, including create / rename / delete.
    """

    def _super(self, request) -> bool:
        return bool(request.user.is_active and request.user.is_staff and request.user.is_superuser)

    def has_module_permission(self, request):
        return self._super(request)

    def has_view_permission(self, request, obj=None):
        return self._super(request)

    def has_add_permission(self, request):
        return self._super(request)

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.name in ROLE_PERMISSIONS:
            return False  # defined in code: read-only here
        return self._super(request)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.name in ROLE_PERMISSIONS:
            return False
        return self._super(request)

    def save_model(self, request, obj, form, change):
        before = form.initial.get("name") if change else None
        super().save_model(request, obj, form, change)
        if not change:
            audit.record("staff.group.created", request=request, target=("group", obj.pk), group=obj.name)
        elif "name" in form.changed_data:
            audit.record(
                "staff.group.renamed", request=request, target=("group", obj.pk), before=before, after=obj.name
            )

    def save_related(self, request, form, formsets, change):
        with acting_as(request.user):  # the permission m2m signal then audits with this actor
            super().save_related(request, form, formsets, change)

    def delete_model(self, request, obj):
        with transaction.atomic():
            audit.record(
                "staff.group.deleted",
                request=request,
                target=("group", obj.pk),
                group=obj.name,
                members=obj.user_set.count(),
            )
            with acting_as(request.user):
                super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            for obj in queryset:
                audit.record(
                    "staff.group.deleted",
                    request=request,
                    target=("group", obj.pk),
                    group=obj.name,
                    members=obj.user_set.count(),
                )
            with acting_as(request.user):
                super().delete_queryset(request, queryset)


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    """Read-only. Finance / Order Managers see only their own area (server-side scope, see `apps.audit.access`)."""

    list_display = ("created_at", "action", "actor_public_id", "target_type", "target_id", "ip_address")
    list_filter = ("action",)
    search_fields = ("target_id", "request_id", "action")

    def has_module_permission(self, request):
        return audit_access.can_view(request.user)

    def has_view_permission(self, request, obj=None):
        return audit_access.can_view(request.user)

    def get_queryset(self, request):
        return audit_access.scope_queryset(request.user, super().get_queryset(request))


@admin.register(UserSession)
class UserSessionAdmin(ReadOnlyAdmin):
    list_display = ("user", "created_at", "last_seen_at", "ip_address", "revoked_at", "revoked_reason")


admin.site.register(CustomerProfile)
admin.site.register(Address)
_ = forms
