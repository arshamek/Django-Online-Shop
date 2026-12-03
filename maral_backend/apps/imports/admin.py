"""
Import Center in Django Admin: read-only monitoring of jobs, items, logs and imported listings.

Starting, retrying, cancelling, approving and publishing go through the staff API / services (idempotency,
audit, `products_publish`); the admin never edits these rows directly.
"""

from django.contrib import admin
from django.db import transaction

from apps.audit import services as audit
from apps.common.exceptions import DomainError
from apps.product_sources.models import ExternalProduct

from .models import ImportJob, ImportJobItem, ImportLog
from .services import jobs, pipeline

PERM = "accounts.imports_manage"


class ImportsReadOnlyAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_active and request.user.has_perm(PERM)

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.has_perm(PERM)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ImportJob)
class ImportJobAdmin(ImportsReadOnlyAdmin):
    """Rows are read-only; retry / cancel go through the same services (and audit) as the staff API."""

    actions = ["retry_selected", "cancel_selected"]

    @admin.action(description="Retry selected jobs (failed / partially failed only)")
    def retry_selected(self, request, queryset):
        self._each(request, queryset, jobs.retry_job, "imports.job.retried")

    @admin.action(description="Request cancellation of selected jobs")
    def cancel_selected(self, request, queryset):
        self._each(request, queryset, jobs.request_cancel, "imports.job.cancel_requested")

    def _each(self, request, queryset, service, action):
        for job in queryset.select_related("source"):
            try:
                with transaction.atomic():
                    service(job, request.user)
                    audit.record(action, request=request, actor=request.user, target=("importjob", job.public_id), via="django_admin")
            except DomainError as exc:
                self.message_user(request, f"{job.public_id}: {exc.detail}", level="error")

    list_display = (
        "public_id",
        "source",
        "job_type",
        "trigger",
        "status",
        "provider_mode",
        "n_seen",
        "n_failed",
        "created_at",
    )
    list_filter = ("status", "job_type", "trigger", "provider_mode", "source")
    search_fields = ("public_id", "error_code", "idempotency_key")
    list_select_related = ("source",)
    date_hierarchy = "created_at"
    exclude = ("params", "summary")  # free-form JSON: kept out of the admin


@admin.register(ImportJobItem)
class ImportJobItemAdmin(ImportsReadOnlyAdmin):
    list_display = ("job", "external_id", "action", "status", "error_code", "processed_at")
    list_filter = ("status", "action")
    search_fields = ("external_id", "error_code")
    list_select_related = ("job",)
    raw_id_fields = ("job", "external_product")


@admin.register(ImportLog)
class ImportLogAdmin(ImportsReadOnlyAdmin):
    list_display = ("created_at", "job", "level", "message")
    list_filter = ("level",)
    search_fields = ("message",)
    list_select_related = ("job",)
    raw_id_fields = ("job", "item")


@admin.register(ExternalProduct)
class ExternalProductAdmin(ImportsReadOnlyAdmin):
    """Read-only listings. Rejecting needs `imports_review_matches`; approving and publishing stay in the API."""

    actions = ["reject_selected"]

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.has_perm("accounts.imports_review_matches"):
            actions.pop("reject_selected", None)
        return actions

    @admin.action(description="Reject selected listings (not published ones)")
    def reject_selected(self, request, queryset):
        for ext in queryset.select_related("source"):
            try:
                with transaction.atomic():
                    pipeline.reject(ext, request.user, "rejected in Django Admin")
                    audit.record(
                        "imports.product.rejected",
                        request=request,
                        actor=request.user,
                        target=("externalproduct", ext.public_id),
                        via="django_admin",
                    )
            except DomainError as exc:
                self.message_user(request, f"{ext.external_id}: {exc.detail}", level="error")

    list_display = (
        "raw_title",
        "source",
        "external_id",
        "pipeline_status",
        "match_status",
        "status",
        "data_origin",
        "last_seen_at",
    )
    list_filter = ("pipeline_status", "match_status", "status", "data_origin", "source")
    search_fields = ("raw_title", "raw_brand", "external_id")
    list_select_related = ("source",)
    raw_id_fields = ("canonical_product",)
