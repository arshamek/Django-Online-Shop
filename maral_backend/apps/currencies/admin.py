from django import forms
from django.contrib import admin
from rest_framework.exceptions import APIException

from apps.audit import services as audit

from .models import (
    ACCOUNTING_CURRENCY,
    Currency,
    ExchangeRate,
    ExchangeRateSource,
    RateFetchLog,
    RateRoute,
    RateRouteSource,
)
from .services import administration

PERM = "accounts.pricing_manage"


class FinancePermissionMixin:
    """Currencies, rates and pricing are managed by holders of `accounts.pricing_manage` (Finance Manager)."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.has_perm(PERM)

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.has_perm(PERM)

    has_add_permission = has_change_permission = has_view_permission

    def has_delete_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)


class AuditedAdminMixin:
    """
    Every save/delete from the admin leaves an audit row naming what changed. Only non-sensitive fields have their
    values recorded (`audit_values`); for the rest the audit row names the field and no value.
    """

    audit_prefix = ""
    audit_values: tuple[str, ...] = ()

    def _audit(self, request, obj, action, form=None, before=None):
        changed = sorted(form.changed_data) if form is not None else []
        audit.record(
            f"{self.audit_prefix}.{action}",
            request=request,
            actor=request.user,
            target=obj,
            changed=changed,
            before={k: str(v) for k, v in (before or {}).items() if k in self.audit_values},
            after={k: str(getattr(obj, k)) for k in changed if k in self.audit_values},
        )

    def save_model(self, request, obj, form, change):
        before = {k: form.initial.get(k) for k in form.changed_data} if change else None
        super().save_model(request, obj, form, change)
        self._audit(request, obj, "updated" if change else "created", form, before)

    def delete_model(self, request, obj):
        self._audit(request, obj, "deleted")
        super().delete_model(request, obj)


class CurrencyForm(forms.ModelForm):
    class Meta:
        model = Currency
        fields = administration.EDITABLE_FIELDS

    def clean(self):
        data = super().clean()
        if self.instance.code == ACCOUNTING_CURRENCY and data.get("is_active") is False:
            raise forms.ValidationError("IRR is the accounting currency and cannot be disabled.")
        return data


@admin.register(Currency)
class CurrencyAdmin(FinancePermissionMixin, admin.ModelAdmin):
    """
    Same rules as the staff API: only name, symbol and the availability flags change, through
    `administration.update_currency` (which audits the previous and new value). Precision and the base-currency relation
    are shown but cannot be edited, currencies cannot be added or deleted here.
    """

    form = CurrencyForm
    list_display = (
        "code",
        "name",
        "is_source",
        "is_display",
        "is_active",
        "decimal_places",
        "base_currency",
        "base_factor",
    )
    list_filter = ("is_source", "is_display", "is_active")
    search_fields = ("code", "name")
    readonly_fields = ("code", "decimal_places", "base_currency", "base_factor")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        # The form has already copied the new values onto `obj`; the service works from the stored row so the
        # audit entry holds the real previous values.
        stored = Currency.objects.get(pk=obj.pk)
        changes = {name: form.cleaned_data[name] for name in form.changed_data}
        try:
            administration.update_currency(stored, changes, actor=request.user, request=request)
        except APIException as exc:
            raise forms.ValidationError(str(exc.detail)) from exc


@admin.register(ExchangeRateSource)
class SourceAdmin(AuditedAdminMixin, FinancePermissionMixin, admin.ModelAdmin):
    audit_prefix = "currencies.source"
    audit_values = ("is_enabled", "kind", "provider_key")
    list_display = (
        "code",
        "provider_key",
        "kind",
        "is_enabled",
        "last_success_at",
        "consecutive_failures",
        "last_error",
    )
    list_filter = ("provider_key", "kind", "is_enabled")
    readonly_fields = ("last_attempt_at", "last_success_at", "last_failure_at", "consecutive_failures", "last_error")


class RouteSourceInline(admin.TabularInline):
    model = RateRouteSource
    extra = 0


@admin.register(RateRoute)
class RouteAdmin(AuditedAdminMixin, FinancePermissionMixin, admin.ModelAdmin):
    audit_prefix = "currencies.route"
    audit_values = ("is_enabled", "allow_stale_fallback", "max_age_seconds")
    list_display = ("base", "quote", "purpose", "max_age_seconds", "allow_stale_fallback", "is_enabled")
    inlines = [RouteSourceInline]


class ManualRateForm(forms.ModelForm):
    """Add form for a manual rate: the same validation as the API (`manual.validate_manual_rate`)."""

    rate_at = forms.DateTimeField(required=False, help_text="Leave empty for now.")
    note = forms.CharField(max_length=300, help_text="Why this rate is being entered (required).")

    class Meta:
        model = ExchangeRate
        fields = ("base", "quote", "rate", "rate_at", "valid_until", "note")

    def clean(self):
        from .services import manual

        data = super().clean()
        if not self.errors:
            try:
                manual.validate_manual_rate(
                    base=data["base"].pk,
                    quote=data["quote"].pk,
                    rate=data["rate"],
                    note=data["note"],
                    rate_at=data.get("rate_at"),
                    valid_until=data.get("valid_until"),
                )
            except APIException as exc:
                raise forms.ValidationError(str(exc.detail)) from exc
        return data


@admin.register(ExchangeRate)
class RateAdmin(FinancePermissionMixin, admin.ModelAdmin):
    """History is append-only: the admin can read it and add manual rows, never edit or delete."""

    list_display = ("base", "quote", "rate", "source", "rate_at", "status", "is_manual")
    list_filter = ("source", "status", "is_manual", "base")
    date_hierarchy = "rate_at"
    readonly_fields = ("public_id", "fetched_at", "created_by")
    search_fields = ("note", "created_by__email")
    list_select_related = ("source", "base", "quote")

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = ManualRateForm
        return super().get_form(request, obj, **kwargs)

    def has_add_permission(self, request):
        return request.user.is_active and request.user.has_perm("accounts.rates_manual_set")

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        from .services import manual

        manual.set_manual_rate(
            base=obj.base_id,
            quote=obj.quote_id,
            rate=obj.rate,
            actor=request.user,
            note=obj.note or "",
            valid_until=obj.valid_until,
            rate_at=form.cleaned_data.get("rate_at"),
            request=request,
        )


@admin.register(RateFetchLog)
class FetchLogAdmin(FinancePermissionMixin, admin.ModelAdmin):
    list_display = ("source", "started_at", "ok", "n_accepted", "n_quarantined", "n_rejected", "error_code")
    list_filter = ("ok", "source")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
