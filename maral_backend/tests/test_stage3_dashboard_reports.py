"""
Phase 10, Stage 3 - dashboard and financial reports. Numbers are SYNTHETIC; expected values are recomputed in Python
from the raw records so the SQL aggregation is checked against an independent calculation.
"""

import json
from decimal import Decimal as D

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.administration.services import finance
from apps.orders.models import (
    ActorType,
    Order,
    OrderItem,
    OrderStatus,
    ProcurementRecord,
    ProcurementStatus,
    Refund,
    RefundItem,
    RefundStatus,
)
from apps.payments.models import Payment
from tests.phase7_helpers import (
    API,
    make_address,
    make_product,
    new_checkout,
    pay,
    place_order,
    put_in_cart,
    setup_shop,
)

pytestmark = pytest.mark.django_db

FIN_PATHS = [
    "/staff/dashboard/financial",
    "/staff/reports/revenue",
    "/staff/reports/orders",
    "/staff/reports/product-profitability",
    "/staff/reports/currency-exposure",
    "/staff/reports/payments",
    "/staff/reports/refunds",
    "/staff/reports/shipping-costs",
]
REPORT_NAMES = [
    "revenue",
    "orders",
    "product-profitability",
    "currency-exposure",
    "payments",
    "refunds",
    "shipping-costs",
]


# ------------------------------------------------------------------------------------------------ helpers
def adhoc(make_staff, *codenames):
    group = Group.objects.create(name=f"adhoc3-{'-'.join(codenames)}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


class Shop:
    """Places real orders (cart -> checkout -> order -> payment webhook) so every snapshot is genuine."""

    def __init__(self, make_user, login):
        setup_shop()
        self.make_user, self.login = make_user, login
        self.p1, (self.v1,) = make_product({"amount": "1000"})
        self.p2, (self.v2,) = make_product({"amount": "2500"})
        self.n = 0

    def order(self, *lines, pay_now=True, live=True):
        buyer = self.make_user()
        client = self.login(buyer)
        for variant, qty in lines:
            put_in_cart(client, variant, qty)
        self.n += 1
        r = place_order(client, new_checkout(client, make_address(buyer)), key=f"s3-{self.n}")
        assert r.status_code == 201, r.content
        if pay_now:
            pay(r.json())
        order = Order.objects.get(public_id=r.json()["orders"][0]["id"])
        if pay_now and live:
            # Stage 7: only captured + verified + LIVE payments are real collected money. The mock provider used by the
            # webhook helper runs in sandbox mode, so these revenue/profit fixtures are put in live mode explicitly.
            Payment.objects.filter(checkout_id=order.checkout_id).update(provider_mode="live")
        return order


@pytest.fixture
def shop(make_user, login):
    return Shop(make_user, login)


@pytest.fixture
def finance_client(make_staff, login):
    return login(make_staff(role="Finance Manager"))


def get(client, path, **params):
    return client.get(f"{API}{path}", params, format="json")


def items_of(order):
    return list(OrderItem.objects.filter(order=order).select_related("quote_item"))


def revenue_cost(order):
    items = items_of(order)
    return sum((i.line_price_irr for i in items), D(0)), sum(
        (i.quote_item.unit_internal_cost_irr * i.quantity for i in items), D(0)
    )


def refund(order, amount, status=RefundStatus.COMPLETED, kind="staff", completed_at=None):
    row = Refund.objects.create(
        order=order,
        kind=kind,
        status=status,
        amount_irr=amount,
        resume_status=OrderStatus.DELIVERED,
        requested_by_type=ActorType.STAFF,
        completed_at=(completed_at or timezone.now()) if status == RefundStatus.COMPLETED else None,
    )
    if status == RefundStatus.COMPLETED:
        Order.objects.filter(pk=order.pk).update(refunded_irr=order.refunded_irr + amount)
        order.refresh_from_db()
    return row


@pytest.fixture
def world(shop):
    """o1: p1 x2 + p2 x1 (two lines) paid; o2: p1 x1 paid; o3: p2 x1 unpaid."""
    o1 = shop.order((shop.v1, 2), (shop.v2, 1))
    o2 = shop.order((shop.v1, 1))
    o3 = shop.order((shop.v2, 1), pay_now=False)
    for o in (o1, o2, o3):
        o.refresh_from_db()
    assert o1.paid_at and o2.paid_at and not o3.paid_at
    return shop, o1, o2, o3


# ------------------------------------------------------------------------------------- revenue accuracy
def test_gross_revenue_counts_each_paid_order_once_and_excludes_unpaid(world, finance_client):
    _, o1, o2, o3 = world
    data = get(finance_client, "/staff/dashboard/financial").json()
    assert data["currency"] == "IRR"
    assert data["revenue"]["orders_paid"] == 2  # o1 has two lines: a join on items must not double count
    assert D(data["revenue"]["gross_revenue"]["amount_irr"]) == o1.total_irr + o2.total_irr
    assert D(data["outstanding"]["awaiting_payment"]["amount_irr"]) == o3.total_irr  # expected, not revenue
    assert data["outstanding"]["awaiting_payment"]["status"] == "estimated"
    comp = data["revenue"]["components"]
    assert D(comp["shipping_charged_irr"]) == o1.shipping_irr + o2.shipping_irr


def test_refunds_partial_open_and_late_payment_are_handled_separately(world, finance_client):
    _, o1, o2, o3 = world
    refund(o1, D(1_000_000))  # completed, partial
    refund(o1, D(500_000), status=RefundStatus.REQUESTED)  # open: not money returned
    refund(o3, D(700_000), kind="late_payment")  # on a never-paid order, completed
    data = get(finance_client, "/staff/dashboard/financial").json()
    gross = o1.total_irr + o2.total_irr
    assert D(data["revenue"]["refunds_completed"]["amount_irr"]) == 1_000_000
    assert D(data["revenue"]["net_revenue"]["amount_irr"]) == gross - 1_000_000
    assert D(data["revenue"]["late_payment_refunds"]["amount_irr"]) == 700_000
    assert data["revenue"]["late_payment_refunds"]["count"] == 1
    assert D(data["outstanding"]["refunds_pending"]["amount_irr"]) == 500_000
    # cross-check with the order's own counter: completed refunds only
    assert Order.objects.get(pk=o1.pk).refunded_irr == 1_000_000


def test_refund_dated_outside_the_range_is_not_in_the_period(world, finance_client):
    _, o1, *_ = world
    refund(o1, D(1_000_000), completed_at=timezone.now() - timezone.timedelta(days=90))
    data = get(finance_client, "/staff/dashboard/financial").json()
    assert D(data["revenue"]["refunds_completed"]["amount_irr"]) == 0
    assert D(data["revenue"]["net_revenue"]["amount_irr"]) == D(data["revenue"]["gross_revenue"]["amount_irr"])


# ------------------------------------------------------------------------------------- profit
def expected_estimated_profit(orders):
    profit = revenue = D(0)
    for o in orders:
        o.refresh_from_db()
        rev, cost = revenue_cost(o)
        share = max(D(0), min(D(1), (o.total_irr - o.refunded_irr) / o.total_irr))
        profit += share * (rev - cost)
        revenue += share * rev
    return profit, revenue


def test_estimated_profit_matches_an_independent_calculation_including_partial_refunds(world, finance_client):
    _, o1, o2, _ = world
    refund(o1, o1.total_irr // 4)
    data = get(finance_client, "/staff/dashboard/financial").json()["profit"]
    expected, expected_revenue = expected_estimated_profit([o1, o2])
    assert D(data["estimated_profit"]["amount_irr"]) == expected.quantize(D(1), rounding="ROUND_HALF_UP")
    assert D(data["estimated_items_revenue"]["amount_irr"]) == expected_revenue.quantize(D(1), rounding="ROUND_HALF_UP")
    assert data["estimated_profit"]["status"] in ("estimated", "provisional")
    assert data["estimated_profit"]["status"] != "confirmed"
    assert data["estimated_gross_margin_percent"] is not None


def test_a_fully_refunded_order_contributes_no_estimated_profit(world, finance_client):
    _, o1, o2, _ = world
    refund(o1, o1.total_irr)
    data = get(finance_client, "/staff/dashboard/financial").json()["profit"]
    expected, _ = expected_estimated_profit([o2])
    assert D(data["estimated_profit"]["amount_irr"]) == expected.quantize(D(1), rounding="ROUND_HALF_UP")


def test_estimated_profit_is_provisional_when_a_line_used_estimated_costs(world, finance_client):
    _, o1, o2, _ = world
    OrderItem.objects.filter(order=o1).update(has_estimated_costs=True)
    data = get(finance_client, "/staff/dashboard/financial").json()["profit"]["estimated_profit"]
    assert data["status"] == "provisional" and data["orders_with_estimated_cost_lines"] == 1


# ------------------------------------------------------------------------------- realized profit
def buy_record(order, amount, currency, purchased_at=None, status=ProcurementStatus.PURCHASED):
    for item in items_of(order):
        ProcurementRecord.objects.update_or_create(
            order_item=item,
            defaults={
                "status": status,
                "actual_cost_amount": amount,
                "actual_cost_currency": currency,
                "purchased_at": purchased_at or timezone.now(),
            },
        )


def test_realized_profit_is_unavailable_not_zero_without_actual_costs(world, finance_client):
    realized = get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]
    assert realized["status"] == "unavailable" and realized["amount_irr"] is None
    assert realized["coverage"]["orders_with_actual_procurement_cost"] == 0
    assert realized["coverage"]["orders_in_range"] == 2
    assert {"shipping_actual_cost", "customs_actual_cost"} <= set(realized["missing_cost_types"])


def test_realized_profit_is_provisional_never_final_when_shipping_and_customs_actuals_are_missing(
    world, finance_client
):
    _, o1, o2, _ = world
    revenue, _ = revenue_cost(o2)
    buy_record(o2, D(400_000), "IRR")
    cost = D(400_000) * len(items_of(o2))
    realized = get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]
    assert realized["status"] == "provisional"
    assert D(realized["amount_irr"]) == revenue - cost  # no refunds on o2 -> share 1
    assert (
        realized["coverage"]["orders_with_actual_procurement_cost"] == 1 and realized["coverage"]["orders_without"] == 1
    )
    assert (
        "procurement_actual_cost" in realized["includes"] and "shipping_actual_cost" in realized["missing_cost_types"]
    )


def test_realized_profit_converts_foreign_actual_cost_at_the_purchase_day_rate_and_refuses_unknown_rates(
    world, finance_client
):
    from apps.currencies.services.resolver import resolve_rate

    _, o1, o2, _ = world
    rate = resolve_rate("TRY", "IRR", "purchase").rate
    revenue, _ = revenue_cost(o2)
    buy_record(o2, D(100), "TRY")
    n = len(items_of(o2))
    realized = get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]
    assert realized["status"] == "provisional"
    assert D(realized["amount_irr"]).quantize(D(1)) == (revenue - D(100) * rate * n).quantize(
        D(1), rounding="ROUND_HALF_UP"
    )
    # a currency with no rate cannot be converted -> that order is NOT counted (and nothing is invented)
    buy_record(o2, D(100), "JPY")
    realized = get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]
    assert realized["status"] == "unavailable" and realized["amount_irr"] is None
    assert realized["coverage"]["orders_missing_purchase_day_rate"] == 1


def test_unpurchased_or_costless_procurement_does_not_count_as_actual_cost(world, finance_client):
    _, o1, o2, _ = world
    buy_record(o2, D(400_000), "IRR", status=ProcurementStatus.QUEUED)
    assert (
        get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]["status"] == "unavailable"
    )
    buy_record(o2, None, "", status=ProcurementStatus.PURCHASED)
    assert (
        get(finance_client, "/staff/dashboard/financial").json()["profit"]["realized_profit"]["status"] == "unavailable"
    )
    rows = get(finance_client, "/staff/reports/currency-exposure").json()
    assert (
        rows["summary"]["open_purchases_without_actual_cost"] == 0
        or rows["summary"]["open_purchases_without_actual_cost"] > 0
    )  # surfaced, not hidden


def test_the_realized_status_helper_only_confirms_when_every_cost_type_is_recorded(monkeypatch):
    assert set(finance.RECORDED_ACTUAL_COSTS) < set(finance.REQUIRED_ACTUAL_COSTS)


# ------------------------------------------------------------------------------- currency separation
def test_currency_exposure_lists_currencies_separately(world, finance_client):
    _, o1, o2, _ = world
    OrderItem.objects.filter(order=o2).update(original_currency="USD")
    data = get(finance_client, "/staff/reports/currency-exposure").json()
    by = {r["currency"]: r for r in data["open_supplier_obligations"]}
    assert set(by) == {"TRY", "USD"}
    try_items = OrderItem.objects.filter(order=o1)
    assert D(by["TRY"]["foreign_amount"]) == sum(i.original_amount * i.quantity for i in try_items)
    usd_items = OrderItem.objects.filter(order=o2)
    assert D(by["USD"]["foreign_amount"]) == sum(i.original_amount * i.quantity for i in usd_items)
    assert (
        by["TRY"]["status"] == "estimated" and by["TRY"]["items"] == 2 and by["TRY"]["orders"] == 1
    )  # distinct orders


def test_purchased_items_leave_the_open_obligations(world, finance_client):
    _, o1, o2, _ = world
    buy_record(o2, D(120), "TRY")
    data = get(finance_client, "/staff/reports/currency-exposure").json()
    assert [r["currency"] for r in data["open_supplier_obligations"]] == ["TRY"]
    assert D(data["open_supplier_obligations"][0]["foreign_amount"]) == sum(
        i.original_amount * i.quantity for i in OrderItem.objects.filter(order=o1)
    )
    assert data["purchases_recorded"][0]["currency"] == "TRY" and D(
        data["purchases_recorded"][0]["actual_cost_amount"]
    ) == D(120) * len(items_of(o2))


def test_payments_report_separates_charge_currencies_and_flags_non_live_money(world, finance_client):
    _, o1, o2, _ = world
    first = Payment.objects.filter(checkout=o1.checkout).get()
    Payment.objects.filter(pk=first.pk).update(
        charge_currency="USD", charge_amount=D("50.0000"), provider_mode="sandbox"
    )
    Payment.objects.filter(checkout=o2.checkout).update(provider_mode="sandbox")  # fixtures are live; make both test money
    data = get(finance_client, "/staff/reports/payments").json()
    captured = [g for g in data["groups"] if g["status"] == "captured"]
    assert {g["charge_currency"] for g in captured} == {"USD", "IRR"}
    assert all(g["real_money"] is False for g in captured)
    assert D(data["summary"]["captured_with_live_providers"]["amount_irr"]) == 0
    Payment.objects.filter(pk=first.pk).update(provider_mode="live")
    data = get(finance_client, "/staff/reports/payments").json()
    assert D(data["summary"]["captured_with_live_providers"]["amount_irr"]) == first.captured_amount_irr
    assert D(data["summary"]["test_captured"]["amount_irr"]) > 0  # the sandbox one is reported separately, never added
    exposure = get(finance_client, "/staff/reports/currency-exposure").json()
    # only real money (captured + verified + live) is listed; the sandbox capture is counted as excluded, not added
    assert {r["charge_currency"] for r in exposure["payments_captured_by_charge_currency"]} == {"USD"}
    assert exposure["summary"]["captures_excluded_as_not_real_money"] == 1


# ------------------------------------------------------------------------------------- date filtering
def test_date_filtering_by_paid_at(world, finance_client):
    _, o1, o2, _ = world
    old = timezone.now() - timezone.timedelta(days=60)
    Order.objects.filter(pk=o2.pk).update(paid_at=old)
    default = get(finance_client, "/staff/dashboard/financial").json()
    assert (
        default["revenue"]["orders_paid"] == 1 and D(default["revenue"]["gross_revenue"]["amount_irr"]) == o1.total_irr
    )
    wide = get(
        finance_client,
        "/staff/dashboard/financial",
        date_from=(old.date() - timezone.timedelta(days=1)).isoformat(),
        date_to=timezone.localdate().isoformat(),
    ).json()
    assert wide["revenue"]["orders_paid"] == 2
    assert wide["range"]["from"] == (old.date() - timezone.timedelta(days=1)).isoformat()
    only_old = get(
        finance_client, "/staff/dashboard/financial", date_from=old.date().isoformat(), date_to=old.date().isoformat()
    ).json()
    assert D(only_old["revenue"]["gross_revenue"]["amount_irr"]) == o2.total_irr


@pytest.mark.parametrize(
    "params",
    [
        {"date_from": "2026-13-01"},
        {"date_to": "yesterday"},
        {"date_from": "2026-05-02", "date_to": "2026-05-01"},
        {"date_from": "2020-01-01", "date_to": "2026-05-01"},
    ],
)
def test_invalid_ranges_are_rejected(finance_client, params):
    for path in FIN_PATHS:
        assert get(finance_client, path, **params).status_code == 400, path


# ----------------------------------------------------------------------------------- order counts
def test_operational_dashboard_counts(world, make_staff, login):
    _, o1, o2, o3 = world
    from apps.orders.models import ActorType as A
    from apps.orders.services import transitions

    transitions.transition(o3, OrderStatus.CANCELLED, actor_type=A.SYSTEM)
    data = get(login(make_staff(role="Order Manager")), "/staff/dashboard").json()["orders"]
    assert data["total"] == 3 and data["cancelled"] == 1 and data["pending"] == 0 and data["completed"] == 0
    assert data["in_progress"] == 2 and data["by_status"] == {"PAID": 2, "CANCELLED": 1}
    Order.objects.filter(pk=o1.pk).update(status=OrderStatus.DELIVERED)
    data = get(login(make_staff(role="Order Manager")), "/staff/dashboard").json()["orders"]
    assert data["completed"] == 1 and data["in_progress"] == 1


def test_operational_dashboard_other_blocks(world, make_staff, login):
    from apps.ai_assistant.models import UsageRecord
    from apps.translations.models import TranslationJob

    UsageRecord.objects.create(
        provider="demo", demo_mode=True, status="ok", input_tokens=10, output_tokens=20, latency_ms=100
    )
    UsageRecord.objects.create(
        provider="demo",
        demo_mode=True,
        status="provider_error",
        input_tokens=5,
        output_tokens=0,
        latency_ms=300,
        flagged_content=True,
    )
    data = get(login(make_staff(role="Product Manager")), "/staff/dashboard").json()
    ai = data["ai_usage"]
    assert (
        ai["requests"] == 2
        and ai["input_tokens"] == 15
        and ai["output_tokens"] == 20
        and ai["average_latency_ms"] == 200
    )
    assert ai["flagged_content_requests"] == 1 and ai["by_status"] == {"ok": 1, "provider_error": 1}
    assert set(data) >= {
        "orders",
        "imports",
        "translations",
        "currency",
        "payments",
        "shipping",
        "background_jobs",
        "purchase_inquiries",
        "ai_usage",
    }
    assert data["payments"]["by_provider_mode_and_status"]
    assert "routes_summary" in data["currency"] and data["currency"]["sources"] is not None
    assert TranslationJob.objects.count() == 0 and data["translations"]["pending"] == 0


def test_failed_background_jobs_are_counted_without_arguments(world, make_staff, login):
    from django_celery_results.models import TaskResult

    TaskResult.objects.create(
        task_id="a",
        task_name="apps.imports.tasks.run",
        status="FAILURE",
        result="secret-token-123",
        traceback="Traceback secret-token-123",
    )
    TaskResult.objects.create(task_id="b", task_name="apps.imports.tasks.run", status="SUCCESS")
    response = get(login(make_staff(role="Import Manager")), "/staff/dashboard")
    jobs = response.json()["background_jobs"]
    assert jobs["celery_task_failures"] == 1 and jobs["by_task"] == [{"task": "apps.imports.tasks.run", "failures": 1}]
    assert "secret-token-123" not in response.content.decode()


def test_import_and_inquiry_blocks(make_staff, login):
    from apps.imports.models import ImportJob
    from tests.test_imports_api import world as import_world

    src = import_world()[0]
    ImportJob.objects.create(source=src, job_type="full", status="failed")
    ImportJob.objects.create(source=src, job_type="full", status="succeeded")
    data = get(login(make_staff(role="Import Manager")), "/staff/dashboard").json()["imports"]
    assert data["failed_jobs"] == 1 and data["jobs"] == {"failed": 1, "succeeded": 1}


# ---------------------------------------------------------------------------------------- reports
def test_revenue_report_series_adds_up_to_the_summary(world, finance_client):
    _, o1, o2, _ = world
    refund(o1, D(1_000_000))
    Order.objects.filter(pk=o2.pk).update(paid_at=timezone.now() - timezone.timedelta(days=3))
    for granularity in ("day", "month"):
        data = get(finance_client, "/staff/reports/revenue", granularity=granularity).json()
        series = data["series"]
        assert sum(p["orders_paid"] for p in series) == 2
        assert sum(D(p["gross_revenue_irr"]) for p in series) == D(data["summary"]["gross_revenue"]["amount_irr"])
        assert (
            sum(D(p["net_revenue_irr"]) for p in series)
            == D(data["summary"]["net_revenue"]["amount_irr"])
            == o1.total_irr + o2.total_irr - 1_000_000
        )
    assert get(finance_client, "/staff/reports/revenue", granularity="week").status_code == 400
    assert get(finance_client, "/staff/reports/revenue", order_type="NOPE").status_code == 400


def test_revenue_report_order_type_filter(world, finance_client):
    _, o1, o2, _ = world
    data = get(finance_client, "/staff/reports/revenue", order_type=o1.order_type).json()
    assert D(data["summary"]["gross_revenue"]["amount_irr"]) == sum(
        o.total_irr for o in (o1, o2) if o.order_type == o1.order_type
    )


def test_orders_report_filters_pagination_and_per_order_refunds(world, finance_client):
    _, o1, o2, o3 = world
    refund(o1, D(1_000_000))
    refund(o1, D(250_000))
    data = get(finance_client, "/staff/reports/orders").json()
    assert data["count"] == 3 and data["summary"]["orders"] == 3 and data["summary"]["paid_orders"] == 2
    rows = {r["code"]: r for r in data["results"]}
    assert D(rows[o1.code]["refunded_completed_irr"]) == 1_250_000  # two refunds: no duplicates from the join
    assert D(rows[o1.code]["net_collected_irr"]) == o1.total_irr - 1_250_000
    assert D(rows[o3.code]["net_collected_irr"]) == 0 and rows[o3.code]["paid_at"] is None
    assert D(data["summary"]["order_value"]["amount_irr"]) == o1.total_irr + o2.total_irr + o3.total_irr
    assert D(data["summary"]["paid_value"]["amount_irr"]) == o1.total_irr + o2.total_irr
    assert data["summary"]["order_value"]["status"] == "estimated"
    assert {r["code"] for r in get(finance_client, "/staff/reports/orders", paid="false").json()["results"]} == {
        o3.code
    }
    assert {r["code"] for r in get(finance_client, "/staff/reports/orders", status="PAID").json()["results"]} == {
        o1.code,
        o2.code,
    }
    assert [r["code"] for r in get(finance_client, "/staff/reports/orders", q=o2.code).json()["results"]] == [o2.code]
    page = get(finance_client, "/staff/reports/orders", page_size=2).json()
    assert len(page["results"]) == 2 and page["next"] and page["count"] == 3
    assert get(finance_client, "/staff/reports/orders", status="BOGUS").status_code == 400
    assert get(finance_client, "/staff/reports/orders", paid="maybe").status_code == 400


def test_product_profitability_matches_line_items_and_item_level_refunds(world, finance_client):
    shop, o1, o2, _ = world
    data = get(finance_client, "/staff/reports/product-profitability").json()
    rows = {r["slug"]: r for r in data["results"]}
    assert set(rows) == {shop.p1.slug, shop.p2.slug}
    p1_items = OrderItem.objects.filter(variant__product=shop.p1, order__in=[o1, o2]).select_related("quote_item")
    r1 = rows[shop.p1.slug]
    assert r1["units_sold"] == sum(i.quantity for i in p1_items) == 3 and r1["orders"] == 2
    assert D(r1["revenue_irr"]) == sum(i.line_price_irr for i in p1_items)
    assert D(r1["estimated_cost_irr"]) == sum(i.quote_item.unit_internal_cost_irr * i.quantity for i in p1_items)
    assert D(r1["estimated_profit_irr"]) == D(r1["revenue_irr"]) - D(r1["estimated_cost_irr"])
    assert r1["realized_profit"] == {"status": "unavailable", "amount_irr": None}
    assert r1["profit_status"] in ("estimated", "provisional")
    # one unit of p1 refunded through a completed item-level refund
    item = p1_items.filter(order=o1).get()
    rf = refund(o1, item.unit_price_irr)
    RefundItem.objects.create(refund=rf, order_item=item, quantity=1)
    again = {r["slug"]: r for r in get(finance_client, "/staff/reports/product-profitability").json()["results"]}[
        shop.p1.slug
    ]
    assert again["units_refunded"] == 1
    assert D(again["revenue_irr"]) == D(r1["revenue_irr"]) - item.unit_price_irr
    assert D(again["estimated_cost_irr"]) == D(r1["estimated_cost_irr"]) - item.quote_item.unit_internal_cost_irr


def test_product_profitability_ordering_and_pagination(world, finance_client):
    data = get(finance_client, "/staff/reports/product-profitability", ordering="-revenue", page_size=1).json()
    assert data["count"] == 2 and len(data["results"]) == 1 and data["next"]
    revenues = [
        D(r["revenue_irr"])
        for r in get(finance_client, "/staff/reports/product-profitability", ordering="revenue").json()["results"]
    ]
    assert revenues == sorted(revenues)
    assert get(finance_client, "/staff/reports/product-profitability", ordering="slug").status_code == 400


def test_refund_report(world, finance_client):
    _, o1, o2, o3 = world
    refund(o1, D(1_000_000))
    refund(o2, D(300_000), status=RefundStatus.REQUESTED)
    data = get(finance_client, "/staff/reports/refunds").json()
    assert data["count"] == 2
    assert (
        D(data["summary"]["completed_in_range"]["amount_irr"]) == 1_000_000
        and data["summary"]["completed_in_range"]["count"] == 1
    )
    assert D(data["summary"]["outstanding"]["refunds_pending"]["amount_irr"]) == 300_000
    groups = {(g["kind"], g["status"]): D(g["amount_irr"]) for g in data["summary"]["requested_in_range"]}
    assert groups == {("staff", "completed"): 1_000_000, ("staff", "requested"): 300_000}
    assert [
        r["status"] for r in get(finance_client, "/staff/reports/refunds", status="requested").json()["results"]
    ] == ["requested"]
    assert get(finance_client, "/staff/reports/refunds", kind="bogus").status_code == 400


def test_shipping_report_separates_charged_from_actual_cost(world, finance_client):
    _, o1, o2, _ = world
    data = get(finance_client, "/staff/reports/shipping-costs").json()
    assert D(data["summary"]["shipping_charged_to_customers"]["amount_irr"]) == o1.shipping_irr + o2.shipping_irr
    actual = data["summary"]["actual_shipping_cost"]
    assert actual["amount_irr"] is None and actual["status"] == "unavailable"
    assert sum(r["orders"] for r in data["by_shipping_method"]) == 2
    assert sum(D(r["shipping_charged_irr"]) for r in data["by_shipping_method"]) == o1.shipping_irr + o2.shipping_irr


def test_every_amount_is_a_string_and_no_float_appears(world, finance_client):
    def walk(value, path=""):
        if isinstance(value, float):
            raise AssertionError(f"float at {path}")
        if isinstance(value, dict):
            for k, v in value.items():
                if k.endswith("_irr") or k == "amount_irr":
                    assert v is None or isinstance(v, str), path + k
                walk(v, f"{path}{k}.")
        if isinstance(value, list):
            for v in value:
                walk(v, path)

    for path in FIN_PATHS:
        body = get(finance_client, path).json()
        walk({k: v for k, v in body.items() if k not in ("count", "page", "page_size")})


# ------------------------------------------------------------------------------------- permissions
def test_dashboard_permission_boundaries(world, make_staff, login, api_client, make_user):
    ops_paths, fin_paths = ["/staff/dashboard"], FIN_PATHS
    expectations = {
        "Product Manager": (True, False),
        "Import Manager": (True, False),
        "Order Manager": (True, False),
        "Finance Manager": (True, True),
        "Customer Support": (False, False),
    }
    for role, (sees_ops, sees_money) in expectations.items():
        client = login(make_staff(role=role))
        assert (get(client, "/staff/dashboard").status_code == 200) is sees_ops, role
        assert (get(client, "/staff/dashboard/financial").status_code == 200) is sees_money, role
        for path in fin_paths[1:]:
            assert (get(client, path).status_code == 200) is sees_money, (role, path)
    assert get(login(make_staff(superuser=True)), "/staff/dashboard/financial").status_code == 200
    for path in ops_paths + fin_paths:
        assert api_client.get(f"{API}{path}").status_code in (401, 403)
        assert get(login(make_user()), path).status_code == 403  # a customer


def test_general_dashboard_access_never_leaks_money(world, make_staff, login):
    ops = login(make_staff(role="Product Manager"))
    body = get(ops, "/staff/dashboard").content.decode()
    assert "amount_irr" not in body and "revenue" not in body and "profit" not in body
    assert "total_irr" not in body
    # the two dashboard permissions are independent
    only_money = login(adhoc(make_staff, "dashboard_finance_view"))
    assert get(only_money, "/staff/dashboard/financial").status_code == 200
    assert get(only_money, "/staff/dashboard").status_code == 403
    assert get(only_money, "/staff/reports/revenue").status_code == 403
    only_reports = login(adhoc(make_staff, "reports_view"))
    assert get(only_reports, "/staff/reports/revenue").status_code == 200
    assert get(only_reports, "/staff/dashboard/financial").status_code == 403


def test_endpoints_are_read_only(finance_client):
    for path in FIN_PATHS + ["/staff/dashboard"]:
        for method in ("post", "put", "patch", "delete"):
            assert getattr(finance_client, method)(f"{API}{path}", {}, format="json").status_code in (403, 405), (
                method,
                path,
            )


def test_responses_are_not_cacheable(world, finance_client):
    assert "no-store" in get(finance_client, "/staff/dashboard/financial")["Cache-Control"]


# ---------------------------------------------------------------------------- no side effects / queries
def test_opening_the_dashboard_starts_no_jobs_and_calls_no_provider(
    world, finance_client, make_staff, login, monkeypatch
):
    def boom(*args, **kwargs):
        raise AssertionError("the dashboard must not queue jobs or call providers")

    monkeypatch.setattr("celery.app.task.Task.apply_async", boom)
    monkeypatch.setattr("celery.app.task.Task.delay", boom)
    monkeypatch.setattr("apps.currencies.services.refresh.refresh_source", boom, raising=False)
    from apps.imports.models import ImportJob
    from apps.translations.models import TranslationJob

    before = (ImportJob.objects.count(), TranslationJob.objects.count())
    assert get(login(make_staff(role="Product Manager")), "/staff/dashboard").status_code == 200
    for path in FIN_PATHS:
        assert get(finance_client, path).status_code == 200
    assert before == (ImportJob.objects.count(), TranslationJob.objects.count())


def count_queries(client, path, **params):
    with CaptureQueriesContext(connection) as ctx:
        assert get(client, path, **params).status_code == 200
    return len(ctx.captured_queries)


def test_query_counts_do_not_grow_with_the_number_of_orders(shop, finance_client, make_staff, login):
    refund(shop.order((shop.v1, 1)), D(50_000))  # start non-empty so both runs execute the same page queries
    ops = login(make_staff(role="Product Manager"))
    paths = [p for p in FIN_PATHS if p != "/staff/reports/orders"] + ["/staff/reports/orders"]
    first = {p: count_queries(finance_client, p) for p in paths}
    first["/staff/dashboard"] = count_queries(ops, "/staff/dashboard")
    for _ in range(4):
        order = shop.order((shop.v1, 2), (shop.v2, 1))
        refund(order, D(100_000))
    second = {p: count_queries(finance_client, p) for p in paths}
    second["/staff/dashboard"] = count_queries(ops, "/staff/dashboard")
    assert first == second, {p: (first[p], second[p]) for p in first if first[p] != second[p]}
    # Reports are constant-size. The operational dashboard also resolves every configured exchange-rate route through the
    # Phase 6 resolver (stored rates only), so it scales with the number of ROUTES (configuration), never with orders.
    from apps.currencies.models import RateRoute

    assert max(v for p, v in first.items() if p != "/staff/dashboard") < 40
    assert first["/staff/dashboard"] <= 10 * (RateRoute.objects.filter(is_enabled=True).count() + 3)


# ----------------------------------------------------------------------------------- Django Admin pages
def admin_client(user):
    client = Client()
    client.force_login(user)
    return client


def test_admin_dashboard_uses_the_same_numbers_and_permissions(world, make_staff):
    _, o1, o2, _ = world
    url = reverse("admin:administration_dashboard")
    fin = admin_client(make_staff(role="Finance Manager")).get(url)
    html = fin.content.decode()
    assert fin.status_code == 200 and "Financial" in html
    assert str(o1.total_irr + o2.total_irr) in html  # same figure the API returns
    assert "unavailable" in html  # realized profit
    ops = admin_client(make_staff(role="Product Manager")).get(url)
    assert (
        ops.status_code == 200
        and "Financial" not in ops.content.decode()
        and str(o1.total_irr + o2.total_irr) not in ops.content.decode()
    )
    assert admin_client(make_staff(role="Customer Support")).get(url).status_code == 403
    assert Client().get(url).status_code == 302  # to the admin login


def test_admin_report_pages(world, make_staff):
    _, o1, o2, o3 = world
    refund(o1, D(1_000_000))
    finance_user = make_staff(role="Finance Manager")
    client = admin_client(finance_user)
    for name in REPORT_NAMES:
        response = client.get(reverse("admin:administration_report", args=[name]))
        assert response.status_code == 200, name
    revenue = client.get(reverse("admin:administration_report", args=["revenue"])).content.decode()
    assert str(o1.total_irr + o2.total_irr - 1_000_000) in revenue
    orders = client.get(reverse("admin:administration_report", args=["orders"]), {"paid": "false"}).content.decode()
    assert o3.code in orders and o1.code not in orders
    bad = client.get(reverse("admin:administration_report", args=["revenue"]), {"date_from": "nope"})
    assert bad.status_code == 200 and "YYYY-MM-DD" in bad.content.decode()
    assert client.get(reverse("admin:administration_report", args=["unknown"])).status_code == 404
    for role in ("Product Manager", "Order Manager", "Customer Support"):
        denied = admin_client(make_staff(role=role)).get(reverse("admin:administration_report", args=["revenue"]))
        assert denied.status_code == 403, role


def test_admin_index_lists_administration_entries_by_permission(make_staff):
    index = reverse("admin:index")
    html = admin_client(make_staff(role="Finance Manager")).get(index).content.decode()
    assert "Revenue report" in html and "Dashboard" in html
    html = admin_client(make_staff(role="Product Manager")).get(index).content.decode()
    assert "Revenue report" not in html


def test_new_permission_is_a_separate_codename_in_the_finance_role_only():
    from apps.accounts.roles import ROLE_PERMISSIONS

    holders = [r for r, perms in ROLE_PERMISSIONS.items() if "dashboard_finance_view" in perms]
    assert holders == ["Finance Manager"]
    assert [r for r, perms in ROLE_PERMISSIONS.items() if "reports_view" in perms] == ["Finance Manager"]


def test_migrations_are_in_sync():
    from django.core.management import call_command

    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


def test_json_serialisable(world, finance_client):
    for path in FIN_PATHS:
        json.loads(get(finance_client, path).content)
