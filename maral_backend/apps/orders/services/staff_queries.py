"""
Staff order list and detail. READ ONLY: nothing here moves an order, calls a payment provider or a carrier.

List rows are annotated with subqueries (payment state, shipment state) so the list costs a fixed number of queries
whatever the page holds. The detail loads one order with its related rows in a handful of queries.

What a viewer may see is decided by the caller's permissions: payment attempt detail needs `payments_view`, profit needs
`dashboard_finance_view`, note CONTENT stays behind the audited notes endpoint (`support_notes_view`).
"""

import uuid

from django.db.models import Exists, OuterRef, Prefetch, Q, Subquery
from django.utils.dateparse import parse_datetime

from apps.administration.services import order_money
from apps.common.exceptions import InvalidFilter
from apps.payments.models import Payment, PaymentRefund, PaymentRefundStatus, PaymentStatus
from apps.shipping.models import Shipment, ShipmentEvent, ShipmentStatus
from apps.shipping.presenters import shipment_out

from .. import labels
from ..models import Order, OrderItem
from ..state import OrderStatus
from . import staff_actions, transitions

PAYMENT_STATES = ("captured", "pending", "failed", "none")
ORDERING = {"placed_at": "placed_at", "total_irr": "total_irr", "code": "code", "status": "status"}
FAILED = (PaymentStatus.FAILED, PaymentStatus.EXPIRED, PaymentStatus.CANCELLED)


def _date(value, field):
    parsed = parse_datetime(str(value))
    if parsed is None:
        raise InvalidFilter(f"Invalid {field} timestamp.")
    return parsed


def order_queryset(p, user=None):
    """
    Orders matching the query parameters `p`. Invalid filters are explained, never silently ignored.

    Search is permission-aware, because a search hit is itself a disclosure: customer phone / email only match for
    holders of `customers_view`, and payment references only for holders of `payments_view`.
    """
    can_contact = user is not None and user.has_perm("accounts.customers_view")
    can_payment_refs = user is not None and user.has_perm("accounts.payments_view")
    payments = Payment.objects.filter(checkout_id=OuterRef("checkout_id"))
    shipments = Shipment.objects.filter(order=OuterRef("pk"))
    qs = Order.objects.select_related("user").annotate(
        _captured=Exists(payments.filter(status=PaymentStatus.CAPTURED)),
        _confirmed=Exists(payments.filter(status=PaymentStatus.CAPTURED, verified_at__isnull=False)),
        _real=Exists(
            payments.filter(status=PaymentStatus.CAPTURED, verified_at__isnull=False, provider_mode=order_money.REAL_MODE)
        ),
        _live=Exists(payments.filter(status__in=(PaymentStatus.INITIATED, PaymentStatus.PENDING))),
        _failed=Exists(payments.filter(status__in=FAILED)),
        _shipment_status=Subquery(shipments.order_by("-created_at", "-id").values("status")[:1]),
    )
    if p.get("status"):
        if p["status"] not in OrderStatus.values:
            raise InvalidFilter(f"status must be one of {', '.join(OrderStatus.values)}.")
        qs = qs.filter(status=p["status"])
    if p.get("order_type"):
        if p["order_type"] not in ("DIRECT_INVENTORY", "PROXY_PURCHASE"):
            raise InvalidFilter("order_type must be DIRECT_INVENTORY or PROXY_PURCHASE.")
        qs = qs.filter(order_type=p["order_type"])
    state = p.get("payment_status")
    if state:
        if state not in PAYMENT_STATES:
            raise InvalidFilter(f"payment_status must be one of {', '.join(PAYMENT_STATES)}.")
        qs = {
            "captured": qs.filter(_captured=True),
            "pending": qs.filter(_captured=False, _live=True),
            "failed": qs.filter(_captured=False, _live=False, _failed=True),
            "none": qs.filter(_captured=False, _live=False, _failed=False),
        }[state]
    ship = p.get("shipping_status")
    if ship:
        if ship == "none":
            qs = qs.filter(_shipment_status__isnull=True)
        elif ship in ShipmentStatus.values:
            qs = qs.filter(Exists(Shipment.objects.filter(order=OuterRef("pk"), status=ship)))
        else:
            raise InvalidFilter(f"shipping_status must be none or one of {', '.join(ShipmentStatus.values)}.")
    if p.get("currency"):
        qs = qs.filter(display_currency=p["currency"].strip().upper())
    if p.get("customer"):
        try:
            qs = qs.filter(user__public_id=uuid.UUID(str(p["customer"])))
        except ValueError:
            raise InvalidFilter("customer must be a customer id.") from None
    for field, lookup in (("date_from", "placed_at__gte"), ("date_to", "placed_at__lte"), ("paid_from", "paid_at__gte"), ("paid_to", "paid_at__lte")):
        if p.get(field):
            qs = qs.filter(**{lookup: _date(p[field], field)})
    if p.get("search"):
        term = p["search"].strip()
        lines = OrderItem.objects.filter(order=OuterRef("pk")).filter(Q(sku__iexact=term) | Q(procurement__source_order_ref=term))
        match = Q(code__icontains=term) | Q(customer_name__icontains=term) | Q(tracking_number=term)
        match |= Exists(Shipment.objects.filter(order=OuterRef("pk"), tracking_number=term)) | Exists(lines)
        if can_contact:
            match |= Q(customer_phone__icontains=term) | Q(customer_email__icontains=term)
        if can_payment_refs:
            match |= Exists(Payment.objects.filter(checkout_id=OuterRef("checkout_id"), provider_ref=term))
        qs = qs.filter(match)
    ordering = p.get("ordering", "-placed_at")
    key = ordering.lstrip("-")
    if key not in ORDERING:
        raise InvalidFilter(f"Unknown ordering {ordering!r}.")
    return qs.order_by(("-" if ordering.startswith("-") else "") + ORDERING[key], "-id")


def _payment_state(o) -> str:
    return "captured" if o._captured else "pending" if o._live else "failed" if o._failed else "none"


def list_row(o) -> dict:
    return {
        "id": str(o.public_id),
        "code": o.code,
        "customer": {"id": str(o.user.public_id), "name": o.customer_name},
        "order_type": o.order_type,
        "status": o.status,
        "status_label": labels.label(o.status, "en"),
        "currency": "IRR",
        "display_currency": o.display_currency,
        "total_irr": str(o.total_irr),
        "refunded_irr": str(o.refunded_irr),
        "payment": {
            "state": _payment_state(o),
            "provider_confirmed": bool(o._confirmed),
            "real_money": bool(o._real),
            "note": (
                "Derived from local payment records of the checkout. `provider_confirmed` needs a verified capture; "
                "`real_money` additionally needs a live-mode provider (sandbox/mock payments never count)."
            ),
        },
        "shipping_status": o._shipment_status,
        "placed_at": o.placed_at,
        "paid_at": o.paid_at,
    }


def _item_out(i) -> dict:
    return {
        "id": str(i.public_id),
        "sku": i.sku,
        "name": i.product_name,
        "brand": i.brand_name,
        "quantity": i.quantity,
        "fulfillment_type": i.fulfillment_type,
        "source": i.source_code,
        "source_product_id": i.source_product_id,
        "source_variant_id": i.source_variant_id,
        "source_product_url": i.source_product_url,
        "purchase_requirements": i.purchase_requirements,
        "accepted_unit_price_irr": str(i.unit_price_irr),
        "price_snapshot": {
            "list_unit_irr": str(i.list_unit_irr),
            "unit_price_irr": str(i.unit_price_irr),
            "discount_unit_irr": str(i.discount_unit_irr),
            "fees_unit_irr": str(i.fees_unit_irr),
            "freight_unit_irr": str(i.freight_unit_irr),
            "customs_unit_irr": str(i.customs_unit_irr),
            "customs_is_estimate": i.has_estimated_costs,
            "unit_separate_irr": str(i.unit_separate_irr),
            "line_price_irr": str(i.line_price_irr),
            "line_separate_irr": str(i.line_separate_irr),
            "line_total_irr": str(i.line_total_irr),
            "pricing_rule_version": i.pricing_rule_version,
            "note": "Frozen when the order was placed; never recalculated with today's rates.",
        },
        "original": {"amount": str(i.original_amount), "currency": i.original_currency, "rate": str(i.exchange_rate)},
        "exchange_rate": {
            "rate": str(i.exchange_rate),
            "source": i.exchange_rate_source,
            "at": i.exchange_rate_at,
            "is_manual": i.exchange_rate_is_manual,
        },
        "expected_delivery": {
            "min": i.expected_days_min,
            "max": i.expected_days_max,
            "unit": i.expected_days_unit,
            "kind": "estimate_shown_at_checkout",
        },
        "procurement": None
        if not hasattr(i, "procurement")
        else {"status": i.procurement.status, "source_order_ref": i.procurement.source_order_ref},
    }


def _failed_operations(order: Order, *, include_payments: bool, shipments) -> list[dict]:
    """Things that went wrong, recorded by earlier operations. Payment details only for `payments_view` holders."""
    out = []
    if include_payments:
        for p in Payment.objects.filter(checkout_id=order.checkout_id, status__in=FAILED).order_by("-created_at"):
            out.append({"kind": "payment", "status": p.status, "code": p.failure_code, "message": p.failure_reason, "at": p.created_at})
        for r in PaymentRefund.objects.filter(order_refund__order=order, status=PaymentRefundStatus.FAILED):
            out.append({"kind": "provider_refund", "status": r.status, "code": r.error_code, "message": r.error_message, "at": r.created_at})
    for s in shipments:
        for e in s.events.all():
            if e.status in (ShipmentStatus.FAILED_ATTEMPT, ShipmentStatus.EXCEPTION):
                out.append({"kind": "shipment", "status": e.status, "code": "", "message": e.description, "at": e.occurred_at})
    return out


def detail(order: Order, user) -> dict:
    """Full staff view of one order, limited to what `user` may see. Never triggers a provider call."""
    can_payments = user.has_perm("accounts.payments_view")
    can_profit = user.has_perm("accounts.dashboard_finance_view")
    can_notes = user.has_perm("accounts.support_notes_view")
    can_contact = user.has_perm("accounts.customers_view")  # phone, email, delivery address (customer PII)
    items = list(order.items.select_related("procurement"))
    shipments = list(
        Shipment.objects.filter(order=order)
        .select_related("order")
        .prefetch_related(Prefetch("events", queryset=ShipmentEvent.objects.order_by("occurred_at", "id")))
    )
    checkout = order.checkout
    history = list(order.history.select_related("actor").order_by("created_at", "id"))
    return {
        "id": str(order.public_id),
        "code": order.code,
        "customer": {
            "id": str(order.user.public_id),
            "name": order.customer_name,
            "contact_visible": can_contact,
            **({"phone": order.customer_phone, "email": order.customer_email} if can_contact else {}),
        },
        "order_type": order.order_type,
        "status": order.status,
        "status_label": labels.label(order.status, "en"),
        "allowed_next": transitions.next_options(order),
        "transition_options": staff_actions.options(order),
        "currency": "IRR",
        "display_currency": order.display_currency,
        "display_rate": {"rate": str(order.display_rate), "source": order.display_rate_source},
        "total_irr": str(order.total_irr),
        "refunded_irr": str(order.refunded_irr),
        "placed_at": order.placed_at,
        "paid_at": order.paid_at,
        "shipped_at": order.shipped_at,
        "delivered_at": order.delivered_at,
        "cancelled_at": order.cancelled_at,
        "cancel_reason": order.cancel_reason,
        "shipping_address": order.shipping_address if can_contact else None,
        "shipping_address_visible": can_contact,
        "items": [_item_out(i) for i in items],
        "financial": order_money.order_financials(order, include_payments=can_payments, include_profit=can_profit),
        "shipping": {
            "method": order.shipping_label or order.shipping_method_code,
            "charged_to_customer_irr": str(order.shipping_irr),
            "charge_status": checkout.shipping_value_status or None,
            "charge_is_estimate": order.has_estimated_costs,
            "actual_carrier_cost": {
                "status": "unavailable",
                "note": "The system records no actual carrier cost for shipments; nothing is inferred.",
            },
            "tracking": {"carrier": order.tracking_carrier or None, "number": order.tracking_number or None},
            "shipments": [shipment_out(s, "en", staff=True) for s in shipments],
        },
        "failed_operations": _failed_operations(order, include_payments=can_payments, shipments=shipments),
        "history": [
            {
                "from": h.from_status,
                "to": h.to_status,
                "actor_type": h.actor_type,
                "actor": h.actor.email if h.actor_id and h.actor.email else None,
                "reason": h.reason,
                "metadata": h.metadata,
                "at": h.created_at,
            }
            for h in history
        ],
        "support_notes": {"available": can_notes, "url": f"/staff/orders/{order.public_id}/notes" if can_notes else None},
    }
