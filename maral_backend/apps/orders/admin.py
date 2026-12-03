from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from rest_framework.exceptions import APIException

from apps.administration.admin_perms import StaffViewOnlyAdmin, StaffViewOnlyInline
from apps.administration.services import order_money
from apps.shipping.models import Shipment

from .models import Checkout, Order, OrderItem, OrderStatusHistory, ProcurementRecord, Refund
from .services import staff_actions

ORDERS_VIEW = "accounts.orders_view"
CUSTOMERS_VIEW = "accounts.customers_view"  # phone, email and delivery address
PAYMENTS_VIEW = "accounts.payments_view"  # provider references


class ReadOnly(StaffViewOnlyAdmin):
    """
    Orders are changed through the staff API / services (state machine, audit); the admin only looks, and only for
    holders of `orders_view`. Status can NOT be edited here, not even by a superuser. The one action, "Move order", calls
    the same service as the API.
    """

    view_permission = ORDERS_VIEW


class ItemInline(StaffViewOnlyInline):
    model = OrderItem
    view_permission = ORDERS_VIEW
    fields = (
        "product_name",
        "sku",
        "quantity",
        "list_unit_irr",
        "unit_price_irr",
        "discount_unit_irr",
        "line_total_irr",
        "original_amount",
        "original_currency",
        "exchange_rate",
    )
    readonly_fields = fields


class HistoryInline(StaffViewOnlyInline):
    model = OrderStatusHistory
    view_permission = ORDERS_VIEW
    fields = ("created_at", "from_status", "to_status", "actor_type", "actor", "reason")
    readonly_fields = fields
    ordering = ("created_at", "id")


class RefundInline(StaffViewOnlyInline):
    model = Refund
    view_permission = ORDERS_VIEW
    fields = ("created_at", "kind", "status", "amount_irr", "reason", "completed_at")
    readonly_fields = fields


class ShipmentInline(StaffViewOnlyInline):
    model = Shipment
    view_permission = ORDERS_VIEW
    fields = ("created_at", "carrier", "tracking_number", "status", "provider_key", "shipped_at", "delivered_at")
    readonly_fields = fields


class TransitionForm(forms.Form):
    to_status = forms.ChoiceField()
    reason = forms.CharField(max_length=300, required=False, help_text="Required for cancellation.")
    confirm = forms.BooleanField(required=False, help_text="Tick to confirm an irreversible move.")

    def __init__(self, *args, options=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["to_status"].choices = [(o["to_status"], o["label"]) for o in options]


@admin.register(Order)
class OrderAdmin(ReadOnly):
    list_display = ("code", "order_type", "status", "display_currency", "total_irr", "refunded_irr", "placed_at")
    list_filter = ("status", "order_type", "display_currency", "placed_at")
    search_fields = (
        "code",
        "customer_name",
        "tracking_number",
        "shipments__tracking_number",
        "items__sku",
    )
    list_select_related = ("user",)
    date_hierarchy = "placed_at"
    inlines = [ItemInline, HistoryInline, RefundInline, ShipmentInline]
    contact_search = ("customer_phone", "customer_email")

    def get_search_fields(self, request):
        """Phone / email match only for holders of `customers_view`: a search hit would disclose them."""
        if request.user.has_perm(CUSTOMERS_VIEW):
            return (*self.search_fields, *self.contact_search)
        return tuple(f for f in self.search_fields if f not in self.contact_search)
    fields = (
        "code",
        "status",
        "order_type",
        "customer_name",
        "display_currency",
        "total_irr",
        "refunded_irr",
        "placed_at",
        "paid_at",
    )

    def get_readonly_fields(self, request, obj=None):
        return list(self.fields)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Adds the money classification (and payment attempts for `payments_view` holders) to the detail page."""
        extra = dict(extra_context or {})
        order = Order.objects.filter(pk=object_id).first() if object_id.isdigit() else None
        if order is not None and self.has_view_permission(request, order):
            fin = order_money.order_financials(order, include_payments=False, include_profit=False)
            out = fin["outstanding"]
            extra["money"] = {
                "billed_label": f"Billed (not collected revenue): {fin['order_total']['amount_irr']}",
                "summary": (
                    f"Outstanding: {out['amount_irr'] or 'n/a'} ({out['status']}); refunded (completed): "
                    f"{fin['refunds']['completed_irr']}; open refunds: {fin['refunds']['open_irr']}; "
                    "actual carrier cost: not recorded."
                ),
            }
            if request.user.has_perm("accounts.payments_view"):
                data = order_money.checkout_payments(order)
                extra["payments"] = {
                    "attempts": data["attempts"],
                    "duplicate_capture_suspected": data["duplicate_capture_suspected"],
                    "rows": [
                        {
                            "provider": p["provider"],
                            "status": p["status"],
                            "confirmed": "yes" if p["confirmation"]["provider_confirmed"] else "no",
                            "real": "yes" if p["confirmation"]["counts_as_real_money"] else "no",
                            "test": p["confirmation"]["is_test_payment"],
                        }
                        for p in data["payments"]
                    ],
                }
            else:
                extra["payments_hidden"] = True
            extra["can_move"] = request.user.has_perm(staff_actions.PERMISSION)
        return super().change_view(request, object_id, form_url, extra)

    def get_urls(self):
        return [
            path(
                "<path:object_id>/transition/",
                self.admin_site.admin_view(self.transition_view),
                name="orders_order_transition",
            ),
            *super().get_urls(),
        ]

    def transition_view(self, request, object_id):
        if not request.user.has_perm(staff_actions.PERMISSION):
            raise Http404
        order = Order.objects.filter(pk=object_id).first()
        if order is None:
            raise Http404
        options = [o for o in staff_actions.options(order) if o["via"] == "transition"]
        form = TransitionForm(request.POST or None, options=options)
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    staff_actions.staff_transition(
                        order,
                        form.cleaned_data["to_status"],
                        actor=request.user,
                        request=request,
                        reason=form.cleaned_data["reason"],
                        confirm=form.cleaned_data["confirm"],
                    )
            except APIException as exc:
                messages.error(request, str(exc.detail))
            else:
                messages.success(request, f"Order {order.code} moved to {form.cleaned_data['to_status']}.")
                return HttpResponseRedirect(reverse("admin:orders_order_change", args=[order.pk]))
        context = {
            **self.admin_site.each_context(request),
            "order": order,
            "form": form,
            "options": options,
            "title": "Move order",
        }
        return TemplateResponse(request, "admin/orders/order_transition.html", context)


@admin.register(Checkout)
class CheckoutAdmin(ReadOnly):
    list_display = ("public_id", "user", "status", "display_currency", "created_at")
    list_filter = ("status", "display_currency")
    list_select_related = ("user",)

    def get_exclude(self, request, obj=None):
        """The delivery address and customer contact snapshot are customer PII: `customers_view` holders only."""
        return None if request.user.has_perm(CUSTOMERS_VIEW) else ("address", "address_snapshot", "customer_snapshot")


@admin.register(Refund)
class RefundAdmin(ReadOnly):
    list_display = ("public_id", "order", "kind", "status", "amount_irr", "created_at")
    list_filter = ("status", "kind", "created_at")
    search_fields = ("order__code",)
    list_select_related = ("order",)

    def get_search_fields(self, request):
        """The provider reference is a payment identifier: searchable and visible only with `payments_view`."""
        return (*self.search_fields, "provider_ref") if request.user.has_perm(PAYMENTS_VIEW) else self.search_fields

    def get_exclude(self, request, obj=None):
        return None if request.user.has_perm(PAYMENTS_VIEW) else ("provider_ref",)


@admin.register(OrderStatusHistory)
class HistoryAdmin(ReadOnly):
    list_display = ("order", "from_status", "to_status", "actor_type", "created_at")
    list_filter = ("to_status", "actor_type")
    list_select_related = ("order",)


@admin.register(ProcurementRecord)
class ProcurementAdmin(ReadOnly):
    """Buying a proxy item at the source store. Read-only: it changes through the order services (state machine)."""

    list_display = (
        "order_item",
        "status",
        "source_order_ref",
        "actual_cost_amount",
        "actual_cost_currency",
        "purchased_at",
    )
    list_filter = ("status", "actual_cost_currency")
    search_fields = ("source_order_ref",)
    raw_id_fields = ("order_item", "buyer")
