from django.contrib import admin

from apps.administration.admin_perms import StaffViewOnlyAdmin

from .models import (
    Payment,
    PaymentProviderConfig,
    PaymentRefund,
    PaymentTransaction,
    ProviderCallback,
    ReconciliationRun,
)


class ReadOnlyAdmin(StaffViewOnlyAdmin):
    """Payment records are read-only and visible to `payments_view` holders (Finance Manager, Super Admin)."""

    view_permission = "accounts.payments_view"


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("public_id", "provider", "amount_irr", "charge_currency", "status", "needs_review", "created_at")
    list_filter = ("status", "provider", "charge_currency", "needs_review", "created_at")
    search_fields = ("public_id", "provider_ref", "checkout__orders__code")
    list_select_related = ("checkout",)
    # A live hosted-payment link and the idempotency key are credentials-like: never shown in the admin.
    exclude = ("redirect_url", "idempotency_key")


@admin.register(PaymentTransaction)
class PaymentTransactionAdmin(ReadOnlyAdmin):
    list_display = ("payment", "kind", "amount_irr", "event_id", "created_at")
    list_filter = ("kind",)
    list_select_related = ("payment",)
    exclude = ("raw",)  # provider payloads are not shown in the admin


@admin.register(PaymentRefund)
class PaymentRefundAdmin(ReadOnlyAdmin):
    list_display = ("public_id", "payment", "status", "amount_irr", "charge_currency", "created_at")
    list_filter = ("status", "charge_currency")
    list_select_related = ("payment",)
    exclude = ("idempotency_key",)


@admin.register(ProviderCallback)
class ProviderCallbackAdmin(ReadOnlyAdmin):
    list_display = ("provider", "outcome", "reason", "event_id", "received_at")
    list_filter = ("provider", "outcome")


@admin.register(ReconciliationRun)
class ReconciliationRunAdmin(ReadOnlyAdmin):
    list_display = ("started_at", "provider", "scanned", "applied", "errors")


@admin.register(PaymentProviderConfig)
class PaymentProviderConfigAdmin(admin.ModelAdmin):
    """Configuration only. There is deliberately no credential field; secrets live in the environment."""

    list_display = ("key", "is_enabled", "mode", "eligibility_status", "sandbox_verified_at")
    list_filter = ("is_enabled", "eligibility_status", "mode")
