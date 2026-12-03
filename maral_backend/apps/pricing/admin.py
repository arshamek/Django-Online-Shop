from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from rest_framework.exceptions import APIException

from apps.catalog.models import ProductVariant, VariantPrice
from apps.currencies.admin import PERM, FinancePermissionMixin

from .models import PriceHistory, PriceQuote, PricingRule, PricingRuleSet
from .services import manual as manual_pricing
from .services import rulesets


class RuleInline(admin.TabularInline):
    model = PricingRule
    extra = 0
    fields = ("code", "kind", "calc_method", "amount", "currency", "value_status", "charge_mode", "is_enabled")

    def has_change_permission(self, request, obj=None):
        return obj is not None and obj.is_editable and super().has_change_permission(request, obj)

    def has_add_permission(self, request, obj=None):
        return obj is not None and obj.is_editable and super().has_add_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return obj is not None and obj.is_editable and super().has_delete_permission(request, obj)


@admin.register(PricingRuleSet)
class RuleSetAdmin(FinancePermissionMixin, admin.ModelAdmin):
    """Published sets are read-only. Use the 'Clone into a draft' action, edit, then 'Publish'."""

    list_display = (
        "version",
        "name",
        "status",
        "profit_method",
        "target_profit_percent",
        "estimates_policy",
        "published_at",
    )
    inlines = [RuleInline]
    actions = ["clone_into_draft", "publish_draft"]

    def get_readonly_fields(self, request, obj=None):
        base = ("version", "status", "published_at", "published_by", "cloned_from", "created_by", "effective_from")
        if obj is not None and not obj.is_editable:
            return base + tuple(f.name for f in PricingRuleSet._meta.fields if f.name not in base)
        return base

    def has_delete_permission(self, request, obj=None):
        return obj is not None and obj.is_editable and super().has_delete_permission(request, obj)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(description="Clone into a new draft")
    def clone_into_draft(self, request, queryset):
        for rs in queryset:
            draft = rulesets.create_draft(actor=request.user, from_set=rs, request=request)
            self.message_user(request, f"Draft v{draft.version} created from v{rs.version}.", messages.SUCCESS)

    @admin.action(description="Publish selected draft (becomes immutable and active)")
    def publish_draft(self, request, queryset):
        for rs in queryset:
            try:
                rulesets.publish(rs, actor=request.user, request=request)
                self.message_user(request, f"v{rs.version} published.", messages.SUCCESS)
            except Exception as exc:  # noqa: BLE001
                self.message_user(request, f"v{rs.version}: {getattr(exc, 'detail', exc)}", messages.ERROR)


@admin.register(PriceQuote)
class QuoteAdmin(FinancePermissionMixin, admin.ModelAdmin):
    list_display = ("public_id", "status", "rule_version", "total_irr", "display_currency", "created_at", "expires_at")
    list_filter = ("status", "display_currency")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PriceHistory)
class HistoryAdmin(FinancePermissionMixin, admin.ModelAdmin):
    list_display = (
        "variant",
        "sequence",
        "outcome",
        "cause",
        "old_final_irr",
        "new_final_irr",
        "rule_version",
        "created_at",
    )
    list_filter = ("outcome", "cause")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ManualPriceForm(forms.Form):
    original_amount = forms.CharField(max_length=30)
    original_currency = forms.CharField(max_length=3)
    list_irr = forms.CharField(max_length=24)
    final_irr = forms.CharField(max_length=24)
    reason = forms.CharField(max_length=300)

    def clean(self):
        data = super().clean()
        if not self.errors:
            try:  # the same validation the service applies; shown as a form error, not a crash
                manual_pricing.validate_manual_price(**data)
            except APIException as exc:
                raise forms.ValidationError(str(exc.detail)) from exc
        return data


@admin.register(VariantPrice)
class VariantPriceAdmin(FinancePermissionMixin, admin.ModelAdmin):
    """
    Variant prices for finance. Read-only: a price changes through the pricing engine (reprice) or through "Set manual
    price", which validates, appends price history and audits the previous and new value.
    """

    list_display = (
        "variant",
        "original_amount",
        "original_currency",
        "list_irr",
        "final_irr",
        "origin",
        "computed_at",
        "set_price_link",
    )
    list_filter = ("origin", "original_currency", "computed_at")
    search_fields = ("variant__sku", "variant__product__slug")
    list_select_related = ("variant", "variant__product")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Action")
    def set_price_link(self, obj):
        return format_html(
            '<a href="{}">Set manual price</a>', reverse("admin:pricing_variantprice_set_manual", args=[obj.variant_id])
        )

    def get_urls(self):
        return [
            path(
                "<int:variant_id>/set-manual-price/",
                self.admin_site.admin_view(self.set_manual_view),
                name="pricing_variantprice_set_manual",
            ),
            *super().get_urls(),
        ]

    def set_manual_view(self, request, variant_id):
        if not request.user.has_perm(PERM):
            raise Http404
        variant = ProductVariant.objects.filter(pk=variant_id).first()
        if variant is None:
            raise Http404
        current = VariantPrice.objects.filter(variant=variant).first()
        form = ManualPriceForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    manual_pricing.set_manual_price(
                        variant, actor=request.user, request=request, via="django_admin", **form.cleaned_data
                    )
            except APIException as exc:
                messages.error(request, str(exc.detail))
            else:
                messages.success(request, f"Manual price saved for {variant.sku}.")
                return HttpResponseRedirect(reverse("admin:catalog_variantprice_changelist"))
        context = {
            **self.admin_site.each_context(request),
            "variant": variant,
            "current": current,
            "form": form,
            "title": "Set manual price",
        }
        return TemplateResponse(request, "admin/pricing/set_manual_price.html", context)
