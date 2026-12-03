"""
Financial reports. Every function returns plain, JSON-ready data (Decimals as strings) and is shared by the API and the
Django Admin pages. Money rules and definitions: see `finance.py` and docs/administration/FINANCIAL_DEFINITIONS.md.
"""

from django.db.models import BooleanField, Case, Count, DecimalField, ExpressionWrapper, F, Max, Q, Sum, Value, When
from django.db.models.functions import TruncDate, TruncMonth

from apps.common.exceptions import InvalidFilter
from apps.orders.models import (
    Order,
    OrderItem,
    OrderStatus,
    OrderType,
    ProcurementRecord,
    ProcurementStatus,
    Refund,
    RefundItem,
    RefundKind,
    RefundStatus,
)
from apps.payments.models import Payment, PaymentRefund, PaymentRefundStatus, PaymentStatus
from apps.shipping.models import Shipment

from ..money import CONFIRMED, ESTIMATED, PROVISIONAL, UNAVAILABLE, dec, metric, percent, text
from . import finance
from .order_money import real_money_exists, real_payment_q

BIG = DecimalField(max_digits=30, decimal_places=4)


def _order_type(params) -> str | None:
    value = params.get("order_type")
    if value and value not in OrderType.values:
        raise InvalidFilter(f"`order_type` must be one of: {', '.join(OrderType.values)}.")
    return value or None


# ---------------------------------------------------------------------------------------------- revenue
def revenue_report(rng, params) -> dict:
    granularity = params.get("granularity", "day")
    if granularity not in ("day", "month"):
        raise InvalidFilter("`granularity` must be `day` or `month`.")
    order_type = _order_type(params)
    trunc = TruncMonth if granularity == "month" else TruncDate
    width = 7 if granularity == "month" else 10

    def key(value):
        return value.isoformat()[:width]

    series: dict[str, dict] = {}
    paid = (
        finance.paid_orders(rng, order_type)
        .annotate(period=trunc("paid_at"))
        .values("period")
        .annotate(orders=Count("pk"), gross=Sum("total_irr"))
        .order_by("period")
    )
    for row in paid:
        series[key(row["period"])] = {"orders_paid": row["orders"], "gross": dec(row["gross"]), "refunds": dec(0)}
    refunds = Refund.objects.filter(
        status=RefundStatus.COMPLETED,
        completed_at__gte=rng.start,
        completed_at__lt=rng.end,
    ).filter(real_money_exists("order__checkout_id"))  # refunds of revenue orders only (real collected money)
    if order_type:
        refunds = refunds.filter(order__order_type=order_type)
    for row in (
        refunds.annotate(period=trunc("completed_at"))
        .values("period")
        .annotate(total=Sum("amount_irr"))
        .order_by("period")
    ):
        point = series.setdefault(key(row["period"]), {"orders_paid": 0, "gross": dec(0), "refunds": dec(0)})
        point["refunds"] = dec(row["total"])
    return {
        "report": "revenue",
        "summary": {
            **finance.revenue_summary(rng, order_type),
            "outstanding": finance.outstanding(order_type=order_type),
        },
        "granularity": granularity,
        "series": [
            {
                "period": period,
                "orders_paid": p["orders_paid"],
                "gross_revenue_irr": text(p["gross"]),
                "refunds_completed_irr": text(p["refunds"]),
                "net_revenue_irr": text(p["gross"] - p["refunds"]),
            }
            for period, p in sorted(series.items())
        ],
    }


# ------------------------------------------------------------------------------------------------ orders
def orders_queryset(rng, params):
    qs = Order.objects.filter(placed_at__gte=rng.start, placed_at__lt=rng.end)
    status = params.get("status")
    if status:
        if status not in OrderStatus.values:
            raise InvalidFilter("Unknown order status.")
        qs = qs.filter(status=status)
    order_type = _order_type(params)
    if order_type:
        qs = qs.filter(order_type=order_type)
    paid = params.get("paid")
    if paid in ("true", "false"):
        qs = qs.filter(paid_at__isnull=(paid == "false"))
    elif paid:
        raise InvalidFilter("`paid` must be `true` or `false`.")
    if params.get("q"):
        qs = qs.filter(code__icontains=params["q"].strip()[:20])
    return qs


def orders_page_queryset(qs):
    return qs.annotate(_refunded=finance.refunded_completed_sq(), _real=real_money_exists("checkout_id")).order_by(
        "-placed_at", "-id"
    )


def order_row(order) -> dict:
    refunded = dec(order._refunded)
    real = bool(order._real)  # captured + verified + live (order_money.real_payment_q)
    marked_paid = order.paid_at is not None
    return {
        "id": str(order.public_id),
        "code": order.code,
        "status": order.status,
        "order_type": order.order_type,
        "placed_at": order.placed_at,
        "paid_at": order.paid_at,
        "order_value_irr": text(order.total_irr),
        "refunded_completed_irr": text(refunded),
        # Real collected money only (net of completed refunds). 0 means "no confirmed real money", not "free".
        "net_collected_irr": text(max(dec(0), order.total_irr - refunded)) if real else text(0),
        "real_money": real,
        "collection_status": "real_money_collected"
        if real
        else ("paid_not_confirmed_as_real_money" if marked_paid else "not_paid"),
        "has_estimated_costs": order.has_estimated_costs,
    }


def orders_summary(qs) -> dict:
    qs = qs.annotate(_real=real_money_exists("checkout_id"))
    marked = Q(paid_at__isnull=False)
    agg = qs.aggregate(
        orders=Count("pk"),
        order_value=Sum("total_irr"),
        paid=Count("pk", filter=marked & Q(_real=True)),
        paid_value=Sum("total_irr", filter=marked & Q(_real=True)),
        not_real=Count("pk", filter=marked & Q(_real=False)),
        not_real_value=Sum("total_irr", filter=marked & Q(_real=False)),
    )
    by_status = {r["status"]: r["n"] for r in qs.order_by().values("status").annotate(n=Count("pk"))}
    return {
        "orders": agg["orders"],
        "paid_orders": agg["paid"],
        "paid_not_counted": metric(
            dec(agg["not_real_value"]),
            PROVISIONAL,
            "Marked paid without confirmed real money (test / sandbox / mock, unverified live capture, or no payment "
            "record). Billed value only: not collected revenue.",
            count=agg["not_real"],
        ),
        "order_value": metric(
            dec(agg["order_value"]), ESTIMATED, "Includes unpaid and cancelled orders: expected value, not revenue."
        ),
        "paid_value": metric(
            dec(agg["paid_value"]),
            CONFIRMED,
            "Total of orders backed by confirmed real money (captured, verified, live).",
        ),
        "by_status": by_status,
    }


# --------------------------------------------------------------------------------------- profitability
PROFIT_ORDERING = {"revenue": "revenue", "profit": "est_profit", "units": "units"}


def profitability_queryset(rng, params):
    items = OrderItem.objects.filter(order__paid_at__gte=rng.start, order__paid_at__lt=rng.end).filter(
        real_money_exists("order__checkout_id")  # real collected money only: test / sandbox orders are not revenue
    )
    order_type = _order_type(params)
    if order_type:
        items = items.filter(order__order_type=order_type)
    if params.get("source"):
        items = items.filter(source_code=params["source"][:40])
    cost = ExpressionWrapper(F("quote_item__unit_internal_cost_irr") * F("quantity"), output_field=BIG)
    qs = (
        items.order_by()
        .values(product=F("variant__product__public_id"), slug=F("variant__product__slug"))
        .annotate(
            name=Max("product_name"),
            brand=Max("brand_name"),
            units=Sum("quantity"),
            orders=Count("order", distinct=True),
            revenue=Sum("line_price_irr"),
            cost=Sum(cost),
            lines_with_estimated_costs=Count("pk", filter=Q(has_estimated_costs=True)),
        )
        .annotate(est_profit=F("revenue") - F("cost"))
    )
    raw = params.get("ordering", "-profit")
    field = PROFIT_ORDERING.get(raw.lstrip("-"))
    if field is None:
        raise InvalidFilter("`ordering` must be one of revenue, profit, units (prefix with - for descending).")
    return qs.order_by(("-" if raw.startswith("-") else "") + field, "slug")


def profitability_rows(page, rng) -> list[dict]:
    """Rows for one page. Refunds are removed only where they are tied to items (RefundItem); see the definitions doc."""
    ids = [r["product"] for r in page]
    refunded: dict = {}
    if ids:
        ri = RefundItem.objects.filter(
            refund__status=RefundStatus.COMPLETED,
            refund__order__paid_at__gte=rng.start,
            refund__order__paid_at__lt=rng.end,
            order_item__variant__product__public_id__in=ids,
        ).filter(real_money_exists("refund__order__checkout_id"))
        for r in (
            ri.order_by()
            .values(product=F("order_item__variant__product__public_id"))
            .annotate(
                units=Sum("quantity"),
                revenue=Sum(ExpressionWrapper(F("order_item__unit_price_irr") * F("quantity"), output_field=BIG)),
                cost=Sum(
                    ExpressionWrapper(
                        F("order_item__quote_item__unit_internal_cost_irr") * F("quantity"), output_field=BIG
                    )
                ),
            )
        ):
            refunded[r["product"]] = r
    rows = []
    for r in page:
        back = refunded.get(r["product"], {})
        revenue, cost = dec(r["revenue"]) - dec(back.get("revenue")), dec(r["cost"]) - dec(back.get("cost"))
        rows.append(
            {
                "product_id": str(r["product"]),
                "slug": r["slug"],
                "name": r["name"],
                "brand": r["brand"],
                "units_sold": r["units"],
                "units_refunded": int(back.get("units") or 0),
                "orders": r["orders"],
                "revenue_irr": text(revenue),
                "estimated_cost_irr": text(cost),
                "estimated_profit_irr": text(revenue - cost),
                "estimated_margin_percent": percent(revenue - cost, revenue),
                "profit_status": PROVISIONAL if r["lines_with_estimated_costs"] else ESTIMATED,
                "realized_profit": {"status": UNAVAILABLE, "amount_irr": None},
            }
        )
    return rows


# ----------------------------------------------------------------------------------- currency exposure
def currency_exposure_report(rng, params=None) -> dict:
    """Per-currency picture. Currencies are never added together."""
    open_items = (
        OrderItem.objects.filter(
            fulfillment_type=OrderType.PROXY_PURCHASE,
            order__status__in=[OrderStatus.PAID, OrderStatus.PROCESSING, OrderStatus.PURCHASE_PENDING],
        )
        .filter(real_money_exists("order__checkout_id"))  # a test-paid order creates no real supplier obligation
        .exclude(procurement__status=ProcurementStatus.PURCHASED)
        .order_by()
        .values("original_currency")
        .annotate(
            foreign_amount=Sum(ExpressionWrapper(F("original_amount") * F("quantity"), output_field=BIG)),
            items=Count("pk"),
            orders=Count("order", distinct=True),
            collected_irr=Sum("line_price_irr"),
        )
        .order_by("original_currency")
    )
    purchased_qs = ProcurementRecord.objects.filter(
        status=ProcurementStatus.PURCHASED, purchased_at__gte=rng.start, purchased_at__lt=rng.end
    )
    purchased = (
        purchased_qs.exclude(actual_cost_amount__isnull=True)
        .order_by()
        .values("actual_cost_currency")
        .annotate(amount=Sum("actual_cost_amount"), records=Count("pk"))
        .order_by("actual_cost_currency")
    )
    captured = (
        Payment.objects.filter(captured_at__gte=rng.start, captured_at__lt=rng.end)
        .filter(real_payment_q())  # captured + verified + live; test / unverified captures are counted below
        .order_by()
        .values("charge_currency")
        .annotate(
            payments=Count("pk"),
            charged=Sum("charge_amount"),
            refunded=Sum("refunded_charge_amount"),
            irr_captured=Sum("captured_amount_irr"),
        )
        .order_by("charge_currency")
    )
    return {
        "report": "currency_exposure",
        "summary": {
            "note": "Currencies are listed separately and never added together. Customer prices are fixed in IRR when "
            "the quote is made, so a foreign amount still to be bought is exposed to exchange-rate movement.",
            "open_purchases_without_actual_cost": purchased_qs.filter(actual_cost_amount__isnull=True).count(),
            "captures_excluded_as_not_real_money": Payment.objects.filter(
                status=PaymentStatus.CAPTURED, captured_at__gte=rng.start, captured_at__lt=rng.end
            )
            .exclude(real_payment_q())
            .count(),
        },
        "open_supplier_obligations": [
            {
                "currency": r["original_currency"],
                "foreign_amount": text(dec(r["foreign_amount"])),
                "items": r["items"],
                "orders": r["orders"],
                "irr_collected_for_these_items": text(dec(r["collected_irr"])),  # real money only (see filter above)
                "status": ESTIMATED,
                "note": "Source price snapshot x quantity for proxy items paid with confirmed real money and not yet purchased (estimate until bought).",
            }
            for r in open_items
        ],
        "purchases_recorded": [
            {
                "currency": r["actual_cost_currency"],
                "actual_cost_amount": text(dec(r["amount"])),
                "records": r["records"],
                "status": CONFIRMED,
            }
            for r in purchased
        ],
        "payments_captured_by_charge_currency": [
            {
                "charge_currency": r["charge_currency"],
                "payments": r["payments"],
                "charged_amount": text(dec(r["charged"])),
                "refunded_amount": text(dec(r["refunded"])),
                "captured_irr": text(dec(r["irr_captured"])),
            }
            for r in captured
        ],
    }


# ------------------------------------------------------------------------------------------- payments
def payments_report(rng, params=None) -> dict:
    rows = (
        Payment.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
        .order_by()
        .annotate(
            _verified=Case(When(verified_at__isnull=False, then=Value(True)), default=Value(False), output_field=BooleanField())
        )
        .values("provider", "provider_mode", "status", "charge_currency", "_verified")
        .annotate(
            payments=Count("pk"),
            requested=Sum("amount_irr"),
            captured=Sum("captured_amount_irr"),
            refunded=Sum("refunded_irr"),
            charged=Sum("charge_amount"),
            needs_review=Count("pk", filter=Q(needs_review=True)),
        )
        .order_by("provider", "status", "charge_currency", "_verified")
    )
    out = [
        {
            "provider": r["provider"],
            "provider_mode": r["provider_mode"] or "unknown",
            "verified": r["_verified"],
            # captured + verified + live (the single real-money rule); anything else is test / provisional / not money
            "real_money": r["provider_mode"] == "live" and r["status"] == PaymentStatus.CAPTURED and r["_verified"],
            "status": r["status"],
            "charge_currency": r["charge_currency"],
            "payments": r["payments"],
            "requested_irr": text(dec(r["requested"])),
            "captured_irr": text(dec(r["captured"])),
            "refunded_irr": text(dec(r["refunded"])),
            "charged_amount": text(dec(r["charged"])),
            "needs_review": r["needs_review"],
        }
        for r in rows
    ]
    in_range = Payment.objects.filter(captured_at__gte=rng.start, captured_at__lt=rng.end)
    captured_live = in_range.filter(real_payment_q()).aggregate(total=Sum("captured_amount_irr"))
    live_unverified = in_range.filter(
        status=PaymentStatus.CAPTURED, provider_mode="live", verified_at__isnull=True
    ).aggregate(total=Sum("captured_amount_irr"), n=Count("pk"))
    test_captured = (
        in_range.filter(status=PaymentStatus.CAPTURED).exclude(provider_mode="live").aggregate(total=Sum("captured_amount_irr"), n=Count("pk"))
    )
    unresolved = PaymentRefund.objects.filter(
        status=PaymentRefundStatus.PENDING, created_at__gte=rng.start, created_at__lt=rng.end
    ).count()
    return {
        "report": "payments",
        "summary": {
            "captured_with_live_providers": metric(
                dec(captured_live["total"]),
                CONFIRMED,
                "Real collected money: captured, verified and made through a live provider. Sandbox, mock and "
                "unverified payments are not real money.",
            ),
            "live_captured_unverified": metric(
                dec(live_unverified["total"]),
                PROVISIONAL,
                "Captured in live mode but not verified yet. Visible as provisional; not counted as collected money.",
                count=live_unverified["n"],
            ),
            "test_captured": metric(
                dec(test_captured["total"]),
                ESTIMATED,
                "Captured in sandbox / mock / unknown mode. Not real money; reported separately.",
                count=test_captured["n"],
            ),
            "payments_needing_review": Payment.objects.filter(needs_review=True).count(),
            "provider_refunds_with_unknown_outcome": unresolved,
            "outstanding": finance.outstanding(),
        },
        "groups": out,
    }


# -------------------------------------------------------------------------------------------- refunds
def refunds_queryset(rng, params):
    qs = Refund.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end).select_related("order")
    if params.get("status"):
        if params["status"] not in RefundStatus.values:
            raise InvalidFilter("Unknown refund status.")
        qs = qs.filter(status=params["status"])
    if params.get("kind"):
        if params["kind"] not in RefundKind.values:
            raise InvalidFilter("Unknown refund kind.")
        qs = qs.filter(kind=params["kind"])
    return qs.order_by("-created_at", "-id")


def refund_row(refund) -> dict:
    return {
        "id": str(refund.public_id),
        "order": refund.order.code,
        "kind": refund.kind,
        "status": refund.status,
        "amount_irr": text(refund.amount_irr),
        "created_at": refund.created_at,
        "completed_at": refund.completed_at,
    }


def refunds_summary(rng, qs) -> dict:
    groups = (
        qs.order_by()
        .values("kind", "status")
        .annotate(refunds=Count("pk"), amount=Sum("amount_irr"))
        .order_by("kind", "status")
    )
    completed = Refund.objects.filter(
        status=RefundStatus.COMPLETED, completed_at__gte=rng.start, completed_at__lt=rng.end
    ).aggregate(total=Sum("amount_irr"), count=Count("pk"))
    unresolved = PaymentRefund.objects.filter(status__in=[PaymentRefundStatus.PENDING]).count()
    return {
        "requested_in_range": [
            {"kind": g["kind"], "status": g["status"], "refunds": g["refunds"], "amount_irr": text(dec(g["amount"]))}
            for g in groups
        ],
        "completed_in_range": metric(
            dec(completed["total"]),
            CONFIRMED,
            "Refunds completed (money returned) in the range, whenever they were requested.",
            count=completed["count"],
        ),
        "outstanding": finance.outstanding(),
        "provider_refunds_with_unknown_outcome": unresolved,
    }


# ---------------------------------------------------------------------------------------------- shipping
def shipping_report(rng, params=None) -> dict:
    """Shipping CHARGED to customers. What carriers cost us is not recorded anywhere, so that is `unavailable`."""
    paid = finance.paid_orders(rng)
    by_method = (
        paid.order_by()
        .values("shipping_method_code")
        .annotate(
            orders=Count("pk"),
            charged=Sum("shipping_irr"),
            free=Count("pk", filter=Q(shipping_irr=0)),
            with_estimated=Count("pk", filter=Q(has_estimated_costs=True)),
        )
        .order_by("shipping_method_code")
    )
    shipments = (
        Shipment.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
        .order_by()
        .values("status")
        .annotate(n=Count("pk"))
        .order_by("status")
    )
    charged_total = paid.aggregate(t=Sum("shipping_irr"))["t"]
    return {
        "report": "shipping_costs",
        "summary": {
            "shipping_charged_to_customers": metric(
                dec(charged_total),
                CONFIRMED,
                "Shipping line of orders paid in the range (customer-facing charge, not our cost).",
            ),
            "actual_shipping_cost": metric(
                None,
                UNAVAILABLE,
                "Carrier invoices / actual shipping and customs costs are not recorded in the system.",
            ),
            "shipments_created_by_status": {r["status"]: r["n"] for r in shipments},
        },
        "by_shipping_method": [
            {
                "method": r["shipping_method_code"],
                "orders": r["orders"],
                "shipping_charged_irr": text(dec(r["charged"])),
                "free_shipping_orders": r["free"],
                "orders_with_estimated_costs": r["with_estimated"],
            }
            for r in by_method
        ],
    }
