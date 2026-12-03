from django.contrib import admin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.brands.models import Brand, BrandAlias, BrandTranslation
from apps.categories.models import Category, CategoryTranslation
from apps.product_sources.models import ProductSource
from apps.reviews.models import Review

from .models import (
    AttributeOption,
    AttributeOptionTranslation,
    DeliveryEstimateRule,
    Product,
    ProductAttribute,
    ProductAttributeTranslation,
    ProductAttributeValue,
    ProductImage,
    ProductTranslation,
    ProductVariant,
    ProductVariantOption,
    VariantAvailability,
    VariantPrice,
)

PERM = "accounts.catalog_manage"


class CatalogPermissionMixin:
    """Every catalogue model is managed by holders of `accounts.catalog_manage` only (no per-model perms)."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.has_perm(PERM)

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.has_perm(PERM)

    has_add_permission = has_change_permission = has_delete_permission = has_view_permission


class Base(CatalogPermissionMixin, admin.ModelAdmin):
    pass


class TabularBase(CatalogPermissionMixin, admin.TabularInline):
    extra = 0


APPROVE_PERMISSION = "accounts.translations_approve"
CONTENT_FIELDS = ("name", "short_description", "description", "seo_title", "seo_description")


class ProductTranslationInline(TabularBase):
    """
    Edit translation TEXT only. Origin and status are shown read-only: approving is a separate decision
    (`translations_approve`), so the form must not be a way to mark text approved. Changing or deleting an approved
    translation needs that permission, and an approver's edit returns the text to `human` (approval is dropped).
    """

    model = ProductTranslation
    fields = ("language", "name", "short_description", "origin", "status")
    readonly_fields = ("origin", "status")

    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        base_form = formset.form

        class GuardedForm(base_form):
            def clean(inner):  # noqa: N805
                cleaned = super().clean()
                row = inner.instance
                if (
                    row.pk
                    and inner.has_changed()
                    and not request.user.has_perm(APPROVE_PERMISSION)
                    and ProductTranslation.objects.filter(pk=row.pk, status="approved").exists()
                ):
                    raise ValidationError("This translation is approved; only a translation approver can change it.")
                return cleaned

        formset.form = GuardedForm
        return formset


class ProductImageInline(TabularBase):
    model = ProductImage
    fields = ("image", "alt", "sort_order", "rights", "source", "attribution", "is_published")


class ProductAttributeValueInline(TabularBase):
    model = ProductAttributeValue


@admin.register(Product)
class ProductAdmin(Base):
    list_display = ("slug", "brand", "category", "status", "translation_status", "updated_at")
    list_filter = ("status", "brand", "category")
    search_fields = ("slug", "translations__name", "variants__sku")
    list_select_related = ("brand", "category")
    inlines = [ProductTranslationInline, ProductImageInline, ProductAttributeValueInline]
    actions = ["activate", "archive"]
    # Status is changed only through the actions below (publishing rules + products_publish permission + audit);
    # an editable status field would let the change form skip all three.
    readonly_fields = ("status", "published_at")

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("translations")

    @admin.display(description="Translations")
    def translation_status(self, obj):
        from apps.common.languages import SUPPORTED_LANGUAGES

        rows = {t.language: t.status for t in obj.translations.all()}
        return " ".join(f"{lang}:{rows.get(lang, 'missing')}" for lang in SUPPORTED_LANGUAGES)

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)  # products are archived, not bulk-deleted
        if not request.user.has_perm("accounts.products_publish"):
            actions.pop("activate", None)
        return actions

    def has_delete_permission(self, request, obj=None):
        """Module-level permission is unchanged; per object only a draft that no order refers to can be deleted."""
        if obj is None:
            return super().has_delete_permission(request, obj)
        if obj.status != "draft":
            return False
        from apps.orders.models import OrderItem

        return super().has_delete_permission(request, obj) and not OrderItem.objects.filter(variant__product=obj).exists()

    def save_formset(self, request, form, formset, change):
        if formset.model is not ProductTranslation:
            return super().save_formset(request, form, formset, change)
        approver = request.user.has_perm(APPROVE_PERMISSION)
        for row in formset.save(commit=False):
            previous = ProductTranslation.objects.filter(pk=row.pk).first() if row.pk else None
            if previous is not None and previous.status == "approved":
                if any(getattr(previous, f) != getattr(row, f) for f in CONTENT_FIELDS):
                    row.status, row.origin, row.reviewed_by, row.reviewed_at = "human", "human", None, None
            row.save()
        for row in formset.deleted_objects:
            if row.status == "approved" and not approver:
                raise PermissionDenied("Only a translation approver can delete an approved translation.")
            row.delete()
        formset.save_m2m()

    @admin.action(description="Activate (publish) selected products", permissions=["publish"])
    def activate(self, request, queryset):
        self._change_status(request, queryset, "active")

    @admin.action(description="Archive selected products")
    def archive(self, request, queryset):
        self._change_status(request, queryset, "archived")

    def has_publish_permission(self, request):
        return request.user.has_perm("accounts.products_publish")

    def _change_status(self, request, queryset, new_status):
        from apps.audit import services as audit

        from .services import publishing

        for product in queryset:
            try:
                with transaction.atomic():  # status change and its audit row stay together
                    before = product.status
                    publishing.change_status(product, new_status, actor=request.user)
                    audit.record(
                        "catalog.product.status_changed",
                        request=request,
                        actor=request.user,
                        target=product,
                        before=before,
                        after=product.status,
                        via="django_admin",
                    )
            except Exception as exc:  # surfaced to the operator, one message per product
                self.message_user(request, f"{product.slug}: {exc}", level="error")


class VariantOptionInline(TabularBase):
    model = ProductVariantOption


class VariantPriceInline(CatalogPermissionMixin, admin.StackedInline):
    """
    The price is shown, not edited, here: a direct edit would skip validation, price history and the audit trail.
    Change it through the catalogue API, the pricing engine, or Pricing > "Set manual price" in the admin.
    """

    model = VariantPrice
    can_delete = False
    verbose_name_plural = "price (read-only here; use Variant prices > Set manual price)"

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class VariantAvailabilityInline(CatalogPermissionMixin, admin.StackedInline):
    model = VariantAvailability


@admin.register(ProductVariant)
class ProductVariantAdmin(Base):
    list_display = ("sku", "product", "fulfillment_type", "source", "is_active")
    list_filter = ("fulfillment_type", "source", "is_active")
    search_fields = ("sku", "product__slug")
    inlines = [VariantOptionInline, VariantPriceInline, VariantAvailabilityInline]


class CategoryTranslationInline(TabularBase):
    model = CategoryTranslation


@admin.register(Category)
class CategoryAdmin(Base):
    list_display = ("slug", "parent", "sort_order", "is_active")
    inlines = [CategoryTranslationInline]


class BrandTranslationInline(TabularBase):
    model = BrandTranslation


class BrandAliasInline(TabularBase):
    model = BrandAlias


@admin.register(Brand)
class BrandAdmin(Base):
    list_display = ("name", "slug", "is_active")
    search_fields = ("name", "slug")
    inlines = [BrandTranslationInline, BrandAliasInline]


@admin.register(ProductSource)
class ProductSourceAdmin(Base):
    list_display = ("code", "name", "integration_type", "base_currency", "allows_image_copy", "is_active")


class AttributeTranslationInline(TabularBase):
    model = ProductAttributeTranslation


@admin.register(ProductAttribute)
class ProductAttributeAdmin(Base):
    list_display = ("code", "value_type", "is_variant_axis")
    inlines = [AttributeTranslationInline]


class OptionTranslationInline(TabularBase):
    model = AttributeOptionTranslation


@admin.register(AttributeOption)
class AttributeOptionAdmin(Base):
    list_display = ("attribute", "code", "swatch", "sort_order")
    list_filter = ("attribute",)
    inlines = [OptionTranslationInline]


@admin.register(DeliveryEstimateRule)
class DeliveryEstimateRuleAdmin(Base):
    list_display = ("fulfillment_type", "source", "min_days", "max_days", "unit", "is_active")


@admin.register(Review)
class ReviewAdmin(Base):
    list_display = ("product", "rating", "status", "publication_rights", "created_at")
    list_filter = ("status", "publication_rights")
