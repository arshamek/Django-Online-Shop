"""
Phase 10, Stage 7 - financial corrections (regression tests, SYNTHETIC data).

THE rule: a payment is real collected money only if status == captured AND verified_at is not null AND provider_mode is
exactly "live". It must be used identically by checkout payment summaries, `collected_irr`, `real_money_collected()`,
outstanding, profit availability, order-list flags, revenue / profit / profitability / payments / currency reports and
the dashboard. Sandbox, mock, fixture, blank and unknown modes never count; unverified live captures stay visible as
provisional but are never confirmed collected money. Realized profit stays unavailable without actual cost data.
"""

from decimal import Decimal as D

import pytest
from django.utils import timezone

from apps.administration.services import finance, order_money
from apps.orders.models import Order, Refund, RefundStatus
from apps.payments.models import Payment
from tests.stage5_helpers import API, Shop, set_mode
from tests.test_stage3_dashboard_reports import refund

pytestmark = pytest.mark.django_db
S = f"{API}/staff"


@pytest.fixture
def shop(make_user, login):
    return Shop(make_user, login)


@pytest.fixture
def finance_client(make_staff, login):
    return login(make_staff(role="Finance Manager"))


def make_real(order):
    set_mode(order, "live")
    return order


def make_unverified_live(order):
    set_mode(order, "live")
    Payment.objects.filter(checkout_id=order.checkout_id).update(verified_at=None)
    return order


def fin_dashboard(client):
    return client.get(f"{S}/dashboard/financial").json()


def amount(block):
    return D(block["amount_irr"])


# ------------------------------------------------------------------ 1. one rule, every representation of it
CASES = [
    # status, verified, mode, real?
    ("captured", True, "live", True),
    ("captured", False, "live", False),  # unverified live: provisional, not real
    ("captured", True, "sandbox", False),
    ("captured", True, "mock", False),
    ("captured", True, "fixture", False),
    ("captured", True, "", False),
    ("captured", True, "unknown-provider-mode", False),
    ("captured", True, "LIVE", False),  # the mode must be exactly "live"
    ("pending", True, "live", False),
    ("failed", True, "live", False),
]


@pytest.mark.parametrize("status, verified, mode, real", CASES)
def test_one_rule_in_python_queryset_order_and_api(shop, finance_client, status, verified, mode, real):
    order = shop.order((shop.v1, 1))
    Payment.objects.filter(checkout_id=order.checkout_id).update(
        status=status, provider_mode=mode, verified_at=timezone.now() if verified else None
    )
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    assert order_money.is_real_money_payment(payment) is real  # one payment
    assert Payment.objects.filter(order_money.real_payment_q(), pk=payment.pk).exists() is real  # queryset filter
    assert order_money.real_money_collected(order) is real  # order helper
    assert Order.objects.filter(pk=order.pk).filter(order_money.real_money_exists()).exists() is real  # order filter
    row = next(r for r in finance_client.get(f"{S}/orders").json()["results"] if r["code"] == order.code)
    assert row["payment"]["real_money"] is real  # order list flag
    detail = finance_client.get(f"{S}/orders/{order.public_id}").json()["financial"]
    collected = D(detail["payments"]["collected_irr"]["amount_irr"])
    assert (collected > 0) is real  # checkout summary / collected_irr
    if not real and status == "captured":
        assert detail["outstanding"]["status"] == "provisional"  # still owed in real terms
    # profit availability follows the same rule
    assert (detail["estimated_profit"]["status"] != "unavailable") is real
    assert detail["realized_profit"]["status"] == "unavailable"  # no actual cost data: never invented


def test_unverified_live_payment_is_visible_but_not_confirmed(shop, finance_client):
    order = make_unverified_live(shop.order((shop.v1, 1)))
    pay = finance_client.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert pay["payments"][0]["confirmation"]["money_class"] == "provisional"  # visible
    assert D(pay["collected_irr"]["amount_irr"]) == 0  # not collected money
    assert D(pay["provisional_live_irr"]["amount_irr"]) == order.total_irr
    assert pay["has_unverified_live_payments"] is True and pay["captured_count"] == 1


# ------------------------------------------------------------------ 2. revenue and profit reports
def test_sandbox_paid_order_is_not_revenue_even_though_it_has_paid_at(shop, finance_client):
    real = make_real(shop.order((shop.v1, 1)))
    test = shop.order((shop.v2, 1))  # paid through the mock provider in sandbox mode
    test.refresh_from_db()
    assert test.paid_at is not None
    data = fin_dashboard(finance_client)
    assert data["revenue"]["orders_paid"] == 1
    assert amount(data["revenue"]["gross_revenue"]) == real.total_irr
    assert amount(data["revenue"]["net_revenue"]) == real.total_irr
    assert amount(data["revenue"]["paid_not_counted"]) == test.total_irr  # billed, visible, not revenue
    assert data["revenue"]["paid_not_counted"]["count"] == 1
    assert data["revenue"]["paid_not_counted"]["status"] == "provisional"


@pytest.mark.parametrize("prepare", ["sandbox", "mock", "blank", "unverified_live"])
def test_non_real_orders_add_nothing_to_revenue_or_profit(shop, finance_client, prepare):
    order = shop.order((shop.v1, 2))
    if prepare == "unverified_live":
        make_unverified_live(order)
    else:
        set_mode(order, {"sandbox": "sandbox", "mock": "mock", "blank": ""}[prepare])
    data = fin_dashboard(finance_client)
    assert data["revenue"]["orders_paid"] == 0 and amount(data["revenue"]["gross_revenue"]) == 0
    profit = data["profit"]
    assert amount(profit["estimated_profit"]) == 0 and profit["estimated_profit"]["orders"] == 0
    assert amount(profit["estimated_items_revenue"]) == 0
    assert profit["realized_profit"]["status"] == "unavailable"
    report = finance_client.get(f"{S}/reports/revenue").json()
    assert report["series"] == [] and amount(report["summary"]["gross_revenue"]) == 0


def test_refund_on_a_non_real_order_does_not_reduce_net_revenue(shop, finance_client):
    real = make_real(shop.order((shop.v1, 1)))
    test = shop.order((shop.v2, 1))
    refund(real, D(100_000))
    refund(test, D(300_000))  # refunds a test payment: never counted as revenue, so it must not reduce it
    rev = fin_dashboard(finance_client)["revenue"]
    assert amount(rev["refunds_completed"]) == 100_000
    assert amount(rev["net_revenue"]) == real.total_irr - 100_000
    assert amount(rev["refunds_on_paid_not_counted"]) == 300_000
    series = finance_client.get(f"{S}/reports/revenue").json()["series"]
    assert sum(D(p["refunds_completed_irr"]) for p in series) == 100_000


def test_open_refund_on_a_non_real_order_is_not_money_owed(shop, finance_client):
    real = make_real(shop.order((shop.v1, 1)))
    test = shop.order((shop.v2, 1))
    refund(real, D(50_000), status=RefundStatus.REQUESTED)
    refund(test, D(70_000), status=RefundStatus.REQUESTED)
    pending = fin_dashboard(finance_client)["outstanding"]["refunds_pending"]
    assert amount(pending) == 50_000 and pending["count"] == 1


def test_profitability_report_excludes_non_real_items(shop, finance_client):
    make_real(shop.order((shop.v1, 2)))
    shop.order((shop.v2, 5))  # sandbox
    rows = finance_client.get(f"{S}/reports/product-profitability").json()["results"]
    assert [r["slug"] for r in rows] == [shop.p1.slug]
    assert rows[0]["units_sold"] == 2 and rows[0]["realized_profit"]["status"] == "unavailable"


def test_orders_report_flags_real_money_and_does_not_call_billed_value_collected(shop, finance_client):
    real = make_real(shop.order((shop.v1, 1)))
    test = shop.order((shop.v2, 1))
    unpaid = shop.order((shop.v2, 1), pay_now=False)
    body = finance_client.get(f"{S}/reports/orders").json()
    rows = {r["code"]: r for r in body["results"]}
    assert rows[real.code]["real_money"] is True and rows[real.code]["collection_status"] == "real_money_collected"
    assert D(rows[real.code]["net_collected_irr"]) == real.total_irr
    assert rows[test.code]["real_money"] is False and D(rows[test.code]["net_collected_irr"]) == 0
    assert rows[test.code]["collection_status"] == "paid_not_confirmed_as_real_money"
    assert rows[unpaid.code]["collection_status"] == "not_paid"
    summary = body["summary"]
    assert summary["paid_orders"] == 1 and amount(summary["paid_value"]) == real.total_irr
    assert summary["paid_not_counted"]["count"] == 1 and amount(summary["paid_not_counted"]) == test.total_irr


def test_payments_report_separates_real_provisional_and_test(shop, finance_client):
    real = make_real(shop.order((shop.v1, 1)))
    unverified = make_unverified_live(shop.order((shop.v2, 1)))
    test = shop.order((shop.v1, 1))
    data = finance_client.get(f"{S}/reports/payments").json()
    s = data["summary"]
    cap = lambda o: D(str(Payment.objects.get(checkout_id=o.checkout_id).captured_amount_irr))  # noqa: E731
    assert amount(s["captured_with_live_providers"]) == cap(real)
    assert (
        amount(s["live_captured_unverified"]) == cap(unverified)
        and s["live_captured_unverified"]["status"] == "provisional"
    )
    assert amount(s["test_captured"]) == cap(test)
    flagged = [g for g in data["groups"] if g["real_money"]]
    assert flagged and all(
        g["provider_mode"] == "live" and g["verified"] and g["status"] == "captured" for g in flagged
    )
    assert any(g["provider_mode"] == "live" and not g["verified"] and g["real_money"] is False for g in data["groups"])


def test_currency_exposure_ignores_non_real_payments_and_obligations(shop, finance_client):
    shop.order((shop.v1, 1))  # sandbox proxy order: no real supplier obligation yet
    body = finance_client.get(f"{S}/reports/currency-exposure").json()
    assert body["open_supplier_obligations"] == [] and body["payments_captured_by_charge_currency"] == []
    assert body["summary"]["captures_excluded_as_not_real_money"] == 1


# ------------------------------------------------------------------ 3. no double counting, historical figures
def test_real_revenue_counts_each_order_once_with_several_payment_rows(shop, finance_client):
    order = make_real(shop.order((shop.v1, 1)))
    extra = Payment.objects.get(checkout_id=order.checkout_id)
    extra.pk, extra.public_id, extra.provider_ref, extra.idempotency_key = None, __import__("uuid").uuid4(), "r2", "i2"
    extra.save()  # a duplicate live capture for the same checkout: flagged, but the order is still counted once
    data = fin_dashboard(finance_client)
    assert data["revenue"]["orders_paid"] == 1 and amount(data["revenue"]["gross_revenue"]) == order.total_irr
    pay = finance_client.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert pay["duplicate_capture_suspected"] is True


def test_service_level_paid_orders_matches_the_rule(shop):
    real = make_real(shop.order((shop.v1, 1)))
    test = shop.order((shop.v2, 1))
    qs = finance.marked_paid_orders(_wide_range())
    assert {o.pk for o in qs} == {real.pk, test.pk}  # both carry paid_at
    assert {o.pk for o in finance.paid_orders(_wide_range())} == {real.pk}  # only one is revenue


def _wide_range():
    from types import SimpleNamespace

    now = timezone.now()
    return SimpleNamespace(start=now - timezone.timedelta(days=1), end=now + timezone.timedelta(days=1))


def test_refunds_are_untouched_by_the_rule_for_completed_counter(shop):
    order = make_real(shop.order((shop.v1, 1)))
    refund(order, D(10_000))
    assert Order.objects.get(pk=order.pk).refunded_irr == 10_000
    assert Refund.objects.filter(order=order, status=RefundStatus.COMPLETED).count() == 1
