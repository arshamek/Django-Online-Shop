from django.contrib import admin

from apps.administration.admin_perms import StaffViewOnlyAdmin, StaffViewOnlyInline

from .models import (
    CountryShippingPolicy,
    Shipment,
    ShipmentEvent,
    ShippingMethod,
    ShippingRate,
    ShippingZone,
)


class RateInline(admin.TabularInline):
    model = ShippingRate
    extra = 0


@admin.register(ShippingMethod)
class ShippingMethodAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "kind",
        "provider_key",
        "fee_irr",
        "free_over_irr",
        "value_status",
        "requires_tracking",
        "is_active",
        "sort_order",
    )
    inlines = [RateInline]


@admin.register(ShippingZone)
class ShippingZoneAdmin(admin.ModelAdmin):
    list_display = ("code", "countries", "priority", "is_active")


@admin.register(CountryShippingPolicy)
class CountryShippingPolicyAdmin(admin.ModelAdmin):
    list_display = ("country", "is_shippable", "customs_mode", "is_active")


class EventInline(StaffViewOnlyInline):
    model = ShipmentEvent
    view_permission = "accounts.orders_view"
    readonly_fields = [f.name for f in ShipmentEvent._meta.fields]
    exclude = ("raw",)  # carrier payloads are not shown in the admin


@admin.register(Shipment)
class ShipmentAdmin(StaffViewOnlyAdmin):
    """Shipments change only through the shipment service (status machine + audit); the admin only looks."""

    view_permission = "accounts.orders_view"
    list_display = ("public_id", "order", "carrier", "tracking_number", "status", "provider_key", "created_at")
    list_filter = ("status", "provider_key", "created_at")
    search_fields = ("tracking_number", "carrier_reference", "order__code")
    list_select_related = ("order",)
    readonly_fields = [f.name for f in Shipment._meta.fields]
    inlines = [EventInline]
