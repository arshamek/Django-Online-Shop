from django.contrib import admin
from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.catalog.admin import CatalogPermissionMixin
from apps.catalog.models import ProductTranslation

from .errors import TranslationValidationError
from .models import ProtectedTerm, TranslationCache, TranslationJob, TranslationRecord
from .services import translate

APPROVE = "accounts.translations_approve"


@admin.register(TranslationJob)
class JobAdmin(CatalogPermissionMixin, admin.ModelAdmin):
    list_display = ("id", "entity_type", "entity_id", "target_language", "status", "attempts", "provider", "error_code")
    list_filter = ("status", "entity_type", "target_language")
    readonly_fields = [f.name for f in TranslationJob._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(TranslationRecord)
class RecordAdmin(CatalogPermissionMixin, admin.ModelAdmin):
    """Read-only: statuses change through the Translation Center API / approve action (permission + audit)."""

    list_display = ("entity_type", "entity_id", "language", "origin", "status", "provider", "model")
    list_filter = ("entity_type", "origin", "status", "language")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProductTranslation)
class ProductTranslationAdmin(CatalogPermissionMixin, admin.ModelAdmin):
    """
    Translation Center in Django Admin: every product translation with its status. Text is edited on the product page
    (or through the API); here it is read-only, and approval is an action that needs `translations_approve`.
    """

    list_display = ("product", "language", "name", "status", "origin", "reviewed_at", "updated_at")
    list_filter = ("language", "status", "origin")
    search_fields = ("product__slug", "name")
    list_select_related = ("product",)
    date_hierarchy = "updated_at"
    actions = ["approve_selected"]
    raw_id_fields = ("product", "reviewed_by")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        if not request.user.has_perm(APPROVE):
            actions.pop("approve_selected", None)
        return actions

    @admin.action(description="Approve selected translations (reviewed)")
    def approve_selected(self, request, queryset):
        for row in queryset.select_related("product"):
            try:
                with transaction.atomic():
                    translate.approve("product", row.product_id, row.language, "row", user=request.user)
                    audit.record(
                        "translations.approved",
                        request=request,
                        actor=request.user,
                        target=row.product,
                        language=row.language,
                        via="django_admin",
                    )
            except (TranslationValidationError, PermissionDenied) as exc:
                self.message_user(request, f"{row.product.slug}/{row.language}: {exc}", level="error")


@admin.register(ProtectedTerm)
class ProtectedTermAdmin(CatalogPermissionMixin, admin.ModelAdmin):
    list_display = ("term", "note", "is_active")


@admin.register(TranslationCache)
class CacheAdmin(CatalogPermissionMixin, admin.ModelAdmin):
    list_display = ("target_language", "provider", "model", "hit_count", "last_used_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
