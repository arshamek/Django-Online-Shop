"""
Financial calculations. ONE implementation, used by the API and by the Django Admin pages.

Sources: `orders.Order`, `OrderItem`, `Refund`, `ProcurementRecord`, `payments.Payment` and the immutable pricing
snapshot (`PriceQuoteItem`, reached through `OrderItem.quote_item`). Nothing here writes data, calls a provider or queues a
job. See docs/administration/FINANCIAL_DEFINITIONS.md for the written definitions these functions implement.

Basis
-----
* REVENUE is REAL COLLECTED MONEY only: an order counts when its checkout holds a payment that is captured, verified
  (`verified_at` not null) and made in `live` provider mode (`order_money.real_payment_q`, the one definition). Having a
  `paid_at` is NOT enough: sandbox / mock / unknown-mode payments and unverified live captures never count. Orders that
  carry `paid_at` without such a payment are reported apart as `paid_not_counted` (billed, not collected revenue).
* Cash facts (revenue, refunds) are dated by the moment they happened: `Order.paid_at`, `Refund.completed_at`.
* Every amount is IRR. Order totals are IRR snapshots; display currencies are never summed.
* Joins that fan out are avoided: per-order figures are scalar subqueries, grouped figures only join one-to-one links.
"""

from decimal import Decimal

from django.db.models import (
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.currencies.services.resolver import RateError, resolve_rate
from apps.orders.models import (
    Order,
    OrderItem,
    OrderStatus,
    OrderType,
    ProcurementStatus,
    Refund,
    RefundStatus,
)

from ..money import CONFIRMED, ESTIMATED, PROVISIONAL, UNAVAILABLE, ZERO, dec, metric, percent, text, whole
from .order_money import real_money_collected, real_money_exists, real_money_orders

IRR_FIELD = DecimalField(max_digits=18, decimal_places=0)
BIG_FIELD = DecimalField(max_digits=30, decimal_places=0)

# Which kinds of ACTUAL cost the database records today. Realized profit needs all three; only the first exists
# (`ProcurementRecord.actual_cost_*`). Add a kind here only when a model really stores it.
REQUIRED_ACTUAL_COSTS = ("procurement_actual_cost", "shipping_actual_cost", "customs_actual_cost")
RECORDED_ACTUAL_COSTS = frozenset({"procurement_actual_cost"})

OPEN_REFUND_STATUSES = (RefundStatus.REQUESTED, RefundStatus.APPROVED)


# ------------------------------------------------------------------------------------------------ querysets
def marked_paid_orders(rng, order_type: str | None = None):
    """Orders carrying `paid_at` inside the range, whatever kind of payment stands behind it. NOT a revenue set."""
    qs = Order.objects.filter(paid_at__gte=rng.start, paid_at__lt=rng.end)
    return qs.filter(order_type=order_type) if order_type else qs


def paid_orders(rng, order_type: str | None = None):
    """
    Orders that count as REVENUE: paid (`paid_at`) inside the range AND backed by real collected money
    (captured + verified + live). Test / sandbox / unverified-only orders are excluded; see `marked_paid_orders`.
    """
    return real_money_orders(marked_paid_orders(rng, order_type))


def _scalar_sq(queryset, group_field: str, expression, output_field):
    """`SELECT SUM(expression) FROM queryset GROUP BY group_field` as a scalar subquery (0 when no rows)."""
    inner = queryset.order_by().values(group_field).annotate(_t=Sum(expression)).values("_t")
    return Coalesce(Subquery(inner, output_field=output_field), Value(0), output_field=output_field)


def _count_sq(queryset, group_field: str, condition=None):
    inner = queryset.order_by().values(group_field).annotate(_c=Count("pk", filter=condition)).values("_c")
    return Coalesce(Subquery(inner, output_field=IntegerField()), Value(0), output_field=IntegerField())


def refunded_completed_sq():
    """Completed refunds of the outer order. Open (requested / approved) refunds are NOT money returned yet."""
    return _scalar_sq(
        Refund.objects.filter(order=OuterRef("pk"), status=RefundStatus.COMPLETED), "order", F("amount_irr"), IRR_FIELD
    )


# --------------------------------------------------------------------------------------------- revenue
def revenue_summary(rng, order_type: str | None = None) -> dict:
    """
    gross revenue  = sum(Order.total_irr) of orders paid in the range
    refunds        = sum(Refund.amount_irr) of COMPLETED refunds in the range, on orders that count as revenue
    net revenue    = gross - refunds
    Late-payment refunds (money that arrived after an order was cancelled) are reported apart: that payment was never
    counted as revenue, so refunding it does not reduce net revenue.
    """
    paid = paid_orders(rng, order_type).aggregate(
        orders=Count("pk"),
        total=Sum("total_irr"),
        items=Sum("items_subtotal_irr"),
        separate=Sum("separate_charges_irr"),
        shipping=Sum("shipping_irr"),
        discount=Sum("discount_irr"),
        with_estimated_costs=Count("pk", filter=Q(has_estimated_costs=True)),
    )
    refunds = Refund.objects.filter(
        status=RefundStatus.COMPLETED, completed_at__gte=rng.start, completed_at__lt=rng.end
    )
    if order_type:
        refunds = refunds.filter(order__order_type=order_type)
    refunds = refunds.annotate(_real=real_money_exists("order__checkout_id"))
    revenue_refund = Q(_real=True)  # the order counts as revenue
    not_real_refund = Q(_real=False, order__paid_at__isnull=False)  # marked paid, but no confirmed real money behind it
    refunded = refunds.aggregate(
        on_revenue=Sum("amount_irr", filter=revenue_refund),
        on_revenue_count=Count("pk", filter=revenue_refund),
        late=Sum("amount_irr", filter=Q(order__paid_at__isnull=True)),
        late_count=Count("pk", filter=Q(order__paid_at__isnull=True)),
        not_real=Sum("amount_irr", filter=not_real_refund),
        not_real_count=Count("pk", filter=not_real_refund),
    )
    excluded = marked_paid_orders(rng, order_type).exclude(real_money_exists("checkout_id")).aggregate(
        orders=Count("pk"), total=Sum("total_irr")
    )
    gross, refunded_total = dec(paid["total"]), dec(refunded["on_revenue"])
    return {
        "orders_paid": paid["orders"],
        "gross_revenue": metric(
            gross,
            CONFIRMED,
            "Sum of order totals for orders paid in the range with confirmed real money "
            "(captured, verified, live). Billed value is not collected revenue.",
        ),
        "components": {
            "items_subtotal_irr": text(dec(paid["items"])),
            "separate_charges_irr": text(dec(paid["separate"])),
            "shipping_charged_irr": text(dec(paid["shipping"])),
            "discount_informational_irr": text(dec(paid["discount"])),
        },
        "refunds_completed": metric(
            refunded_total,
            CONFIRMED,
            "Completed refunds in the range on orders that count as revenue (real money).",
            count=refunded["on_revenue_count"],
        ),
        "net_revenue": metric(gross - refunded_total, CONFIRMED, "Gross revenue minus completed refunds."),
        "late_payment_refunds": metric(
            dec(refunded["late"]),
            CONFIRMED,
            "Refunds of payments that arrived after cancellation; never counted as revenue, so they do not reduce it.",
            count=refunded["late_count"],
        ),
        "orders_paid_with_estimated_costs": paid["with_estimated_costs"],
        # Billed and marked paid, but NOT real collected money: sandbox / mock / unknown payments, unverified live
        # captures, or no payment record. Excluded from every revenue and profit figure.
        "paid_not_counted": metric(
            dec(excluded["total"]),
            PROVISIONAL,
            "Orders marked paid in the range without confirmed real money (test / sandbox / mock, unverified live "
            "capture, or no payment record). Billed value only: excluded from revenue and profit.",
            count=excluded["orders"],
        ),
        "refunds_on_paid_not_counted": metric(
            dec(refunded["not_real"]),
            PROVISIONAL,
            "Completed refunds of orders that were never backed by confirmed real money. Excluded: they do not "
            "reduce net revenue because those orders were never counted as revenue.",
            count=refunded["not_real_count"],
        ),
    }


def outstanding(now=None, order_type: str | None = None) -> dict:
    """Money expected but NOT collected, and money promised back. Never part of revenue."""
    now = now or timezone.now()
    qs = Order.objects.filter(status=OrderStatus.PENDING_PAYMENT)
    if order_type:
        qs = qs.filter(order_type=order_type)
    due = qs.aggregate(
        payable=Sum("total_irr", filter=Q(payment_due_at__gte=now)),
        payable_count=Count("pk", filter=Q(payment_due_at__gte=now)),
        overdue=Sum("total_irr", filter=Q(payment_due_at__lt=now)),
        overdue_count=Count("pk", filter=Q(payment_due_at__lt=now)),
    )
    open_refunds = Refund.objects.filter(status__in=OPEN_REFUND_STATUSES, order__paid_at__isnull=False).filter(
        real_money_exists("order__checkout_id")  # only money that was really collected can be owed back
    )
    if order_type:
        open_refunds = open_refunds.filter(order__order_type=order_type)
    pending_refunds = open_refunds.aggregate(total=Sum("amount_irr"), count=Count("pk"))
    return {
        "awaiting_payment": metric(
            dec(due["payable"]),
            ESTIMATED,
            "Orders still payable (due date not passed). Expected, not collected.",
            count=due["payable_count"],
        ),
        "awaiting_payment_overdue": metric(
            dec(due["overdue"]),
            ESTIMATED,
            "Past the due date and not yet expired by the system.",
            count=due["overdue_count"],
        ),
        "refunds_pending": metric(
            dec(pending_refunds["total"]),
            CONFIRMED,
            "Requested or approved refunds of really collected money, not yet returned to customers.",
            count=pending_refunds["count"],
        ),
    }


# --------------------------------------------------------------------------- profit (estimated / realized)
def _order_rows(orders):
    """One row per order with scalar-subquery figures (no join fan-out). Streams: never loads all orders at once."""
    items = OrderItem.objects.filter(order=OuterRef("pk"))
    cost_expr = ExpressionWrapper(F("quote_item__unit_internal_cost_irr") * F("quantity"), output_field=BIG_FIELD)
    covered = Q(
        fulfillment_type=OrderType.PROXY_PURCHASE,
        procurement__status=ProcurementStatus.PURCHASED,
        procurement__actual_cost_amount__isnull=False,
    )
    return (
        orders.order_by()
        .annotate(
            _refunded=refunded_completed_sq(),
            _items_revenue=_scalar_sq(items, "order", F("line_price_irr"), BIG_FIELD),
            _est_cost=_scalar_sq(items, "order", cost_expr, BIG_FIELD),
            _lines=_count_sq(items, "order"),
            _estimated_lines=_count_sq(items, "order", Q(has_estimated_costs=True)),
            _covered_lines=_count_sq(items, "order", covered),
        )
        .values_list(
            "pk",
            "total_irr",
            "_refunded",
            "_items_revenue",
            "_est_cost",
            "_lines",
            "_estimated_lines",
            "_covered_lines",
        )
    )


def _kept_share(total: Decimal, refunded: Decimal) -> Decimal:
    """Share of an order that was not refunded (pro-rata). Refunds are order-level, so profit is scaled the same way."""
    if total <= 0:
        return ZERO
    return max(ZERO, min(Decimal(1), (total - refunded) / total))


def _rate_irr(currency: str, at, cache: dict):
    """IRR per 1 unit of `currency` at the purchase time, through the Phase 6 resolver. Stale rates are refused."""
    if at is None:
        return None
    key = (currency, at.date())
    if key not in cache:
        try:
            resolved = resolve_rate(currency, "IRR", "purchase", at)
            cache[key] = None if resolved.is_stale else resolved.rate
        except RateError:
            cache[key] = None
    return cache[key]


def profit_summary(rng, order_type: str | None = None) -> dict:
    """
    ESTIMATED profit, per order:  items revenue - quoted internal cost   (cost snapshot taken when the quote was made)
      scaled by the share of the order that was not refunded (completed refunds / order total, pro-rata).
    It is an estimate, never a realized figure: costs are the pricing engine's, not what was actually paid.
    Status is `provisional` when any contributing line itself used estimated costs (e.g. estimated customs).

    REALIZED profit needs actual procurement, shipping and customs costs. Only procurement actuals are recorded, so the
    result is `unavailable` (no order fully covered) or `provisional` (item margin from actual procurement cost,
    converted at the purchase-day rate; shipping and customs actuals are missing). It is never reported as final.
    """
    est_profit = est_revenue = ZERO
    orders = orders_with_estimated_lines = 0
    covered: list[tuple[int, Decimal, Decimal]] = []
    for pk, total, refunded, revenue, cost, lines, estimated_lines, covered_lines in _order_rows(
        paid_orders(rng, order_type)
    ).iterator(chunk_size=2000):
        share = _kept_share(dec(total), dec(refunded))
        est_revenue += share * dec(revenue)
        est_profit += share * (dec(revenue) - dec(cost))
        orders += 1
        orders_with_estimated_lines += 1 if estimated_lines else 0
        if lines and covered_lines == lines:
            covered.append((pk, share, dec(revenue)))

    realized_amount, fully_costed, missing_rate = _provisional_realized(covered)
    missing_types = [t for t in REQUIRED_ACTUAL_COSTS if t not in RECORDED_ACTUAL_COSTS]
    if fully_costed == 0:
        realized_status, realized_value = UNAVAILABLE, None
    elif missing_types:
        realized_status, realized_value = PROVISIONAL, realized_amount
    else:
        realized_status, realized_value = CONFIRMED, realized_amount
    return {
        "estimated_profit": metric(
            whole(est_profit),
            PROVISIONAL if orders_with_estimated_lines else ESTIMATED,
            "Quote-time estimate (items revenue minus quoted internal cost), net of refunds pro-rata. Not realized profit.",
            orders=orders,
            orders_with_estimated_cost_lines=orders_with_estimated_lines,
        ),
        "estimated_items_revenue": metric(whole(est_revenue), ESTIMATED, "Items revenue net of refunds pro-rata."),
        "estimated_gross_margin_percent": percent(est_profit, est_revenue),
        "realized_profit": metric(
            None if realized_value is None else whole(realized_value),
            realized_status,
            "Item margin using ACTUAL procurement cost at the purchase-day rate."
            if realized_status != UNAVAILABLE
            else "No order in the range has complete actual cost records.",
            includes=[t for t in REQUIRED_ACTUAL_COSTS if t in RECORDED_ACTUAL_COSTS],
            missing_cost_types=missing_types,
            coverage={
                "orders_in_range": orders,
                "orders_with_actual_procurement_cost": fully_costed,
                "orders_without": orders - fully_costed,
                "orders_missing_purchase_day_rate": missing_rate,
            },
        ),
    }


def _provisional_realized(covered):
    """Sum of share * (items revenue - actual procurement cost in IRR) over orders where every line is costed."""
    total, fully, missing_rate = ZERO, 0, 0
    cache: dict = {}
    for start in range(0, len(covered), 500):
        batch = {pk: (share, revenue) for pk, share, revenue in covered[start : start + 500]}
        costs: dict[int, Decimal | None] = {pk: ZERO for pk in batch}
        rows = OrderItem.objects.filter(order_id__in=list(batch)).values_list(
            "order_id",
            "procurement__actual_cost_amount",
            "procurement__actual_cost_currency",
            "procurement__purchased_at",
        )
        for order_id, amount, currency, purchased_at in rows:
            if costs[order_id] is None:
                continue
            rate = Decimal(1) if currency == "IRR" else _rate_irr(currency, purchased_at, cache)
            costs[order_id] = None if rate is None or not currency else costs[order_id] + dec(amount) * rate
        for pk, (share, revenue) in batch.items():
            if costs[pk] is None:
                missing_rate += 1
                continue
            fully += 1
            total += share * (revenue - costs[pk])
    return total, fully, missing_rate


def order_profit(order) -> dict:
    """
    Estimated and realized profit for ONE order, with exactly the rules of `profit_summary` (same helpers).
    Only an order backed by confirmed real money can have profit; an unpaid or never-paid order returns `unavailable`, never 0.
    """
    unavailable = metric(None, UNAVAILABLE, "The order has not been paid, so there is no revenue to measure profit against.")
    if order.paid_at is None:
        return {"estimated_profit": unavailable, "realized_profit": unavailable}
    if not real_money_collected(order):  # same rule as `paid_orders`: no confirmed real money, no revenue, no profit
        no_money = metric(
            None,
            UNAVAILABLE,
            "No confirmed real money (captured, verified, live) was collected for this order, so profit is not available.",
        )
        return {"estimated_profit": no_money, "realized_profit": no_money}
    row = next(iter(_order_rows(Order.objects.filter(pk=order.pk))), None)
    if row is None:  # defensive: the order disappeared
        return {"estimated_profit": unavailable, "realized_profit": unavailable}
    pk, total, refunded, revenue, cost, lines, estimated_lines, covered_lines = row
    share = _kept_share(dec(total), dec(refunded))
    estimated = metric(
        whole(share * (dec(revenue) - dec(cost))),
        PROVISIONAL if estimated_lines else ESTIMATED,
        "Quote-time estimate (items revenue minus quoted internal cost), net of refunds pro-rata. Not realized profit.",
    )
    missing_types = [t for t in REQUIRED_ACTUAL_COSTS if t not in RECORDED_ACTUAL_COSTS]
    realized = metric(None, UNAVAILABLE, "Actual procurement cost is not fully recorded for this order.", missing_cost_types=missing_types)
    if lines and covered_lines == lines:
        amount, fully, missing_rate = _provisional_realized([(pk, share, dec(revenue))])
        if fully:
            realized = metric(
                whole(amount),
                PROVISIONAL if missing_types else CONFIRMED,
                "Item margin using ACTUAL procurement cost at the purchase-day rate.",
                includes=[t for t in REQUIRED_ACTUAL_COSTS if t in RECORDED_ACTUAL_COSTS],
                missing_cost_types=missing_types,
            )
        elif missing_rate:
            realized = metric(None, UNAVAILABLE, "No purchase-day exchange rate is available to value the actual cost.")
    return {"estimated_profit": estimated, "realized_profit": realized}
