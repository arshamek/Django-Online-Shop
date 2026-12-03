"""
Stage 5 correction round - regression tests.

1. A captured AND verified payment made in a mock / sandbox / blank mode is a TEST transaction: it may be provider-confirmed
   as a test, but it is never real collected money. Only `live` is real.
2. Customer PII (phone, email, delivery address) needs `customers_view`.
3. Refund / payment provider references need `payments_view`.
"""

from decimal import Decimal as D

import pytest
from django.test import Client
from django.urls import reverse

from apps.orders.models import Refund
from apps.payments.models import Payment
from tests.stage5_helpers import API, Shop, adhoc, set_mode

pytestmark = pytest.mark.django_db
S = f"{API}/staff"
REF = "PROVREF-SECRET-123"


@pytest.fixture
def shop(make_user, login):
    return Shop(make_user, login)


@pytest.fixture
def finance(make_staff, login):
    return login(make_staff(role="Finance Manager"))


@pytest.fixture
def order_mgr(make_staff, login):
    return login(make_staff(role="Order Manager"))


@pytest.fixture
def support(make_staff, login):
    return login(make_staff(role="Customer Support"))


def money(client, order):
    return client.get(f"{S}/orders/{order.public_id}").json()["financial"]


# ------------------------------------------------------------------------------------------------ 1. real vs test money
@pytest.mark.parametrize("mode, real", [("live", True), ("sandbox", False), ("mock", False), ("", False), ("LIVE ", False)])
def test_verified_captured_payment_is_real_money_only_in_live_mode(shop, finance, mode, real):
    order = shop.order((shop.v1, 1))  # captured through a signed webhook, so `verified_at` is set
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    assert payment.status == "captured" and payment.verified_at is not None
    set_mode(order, mode)
    fin = money(finance, order)
    row = fin["payments"]["payments"][0]["confirmation"]
    assert row["provider_confirmed"] is True  # verification is a statement about the transaction ...
    assert row["counts_as_real_money"] is real  # ... not about real money
    assert row["money_class"] == ("real" if real else "test") and row["is_test_payment"] is (not real)
    captured = D(str(payment.captured_amount_irr))
    collected = D(fin["payments"]["collected_irr"]["amount_irr"])
    test_collected = D(fin["payments"]["test_collected_irr"]["amount_irr"])
    assert (collected, test_collected) == ((captured, 0) if real else (0, captured))
    assert fin["payments"]["has_test_payments"] is (not real)
    if real:
        assert fin["outstanding"]["amount_irr"] == "0" and fin["outstanding"]["status"] == "confirmed"
    else:  # paid only by a test payment: the billed amount is still outstanding in real terms
        assert D(fin["outstanding"]["amount_irr"]) == order.total_irr and fin["outstanding"]["status"] == "provisional"
        assert "no real money" in fin["outstanding"]["note"]


@pytest.mark.parametrize("mode, real", [("live", True), ("sandbox", False), ("mock", False)])
def test_order_list_reports_real_money_separately_from_provider_confirmation(shop, order_mgr, mode, real):
    order = shop.order((shop.v1, 1))
    set_mode(order, mode)
    row = order_mgr.get(f"{S}/orders?search={order.code}").json()["results"][0]
    assert row["payment"]["provider_confirmed"] is True and row["payment"]["real_money"] is real


@pytest.mark.parametrize("mode, available", [("live", True), ("sandbox", False), ("mock", False)])
def test_profit_exists_only_when_real_money_was_collected(shop, finance, mode, available):
    order = shop.order((shop.v1, 1))
    set_mode(order, mode)
    fin = money(finance, order)
    if available:
        assert fin["estimated_profit"]["amount_irr"] is not None
    else:
        for key in ("estimated_profit", "realized_profit"):
            assert fin[key]["amount_irr"] is None and fin[key]["status"] == "unavailable"
            assert "real" in fin[key]["note"].lower()


def test_unverified_live_capture_is_not_counted_as_confirmed_real_money(shop, finance):
    order = shop.order((shop.v1, 1))
    set_mode(order, "live")
    Payment.objects.filter(checkout_id=order.checkout_id).update(verified_at=None)
    fin = money(finance, order)
    conf = fin["payments"]["payments"][0]["confirmation"]
    # Stage 7 rule: captured + verified + live. A live capture without verification is a visible PROVISIONAL transaction.
    assert conf["provider_confirmed"] is False and conf["counts_as_real_money"] is False and conf["money_class"] == "provisional"
    assert D(fin["payments"]["collected_irr"]["amount_irr"]) == 0 and fin["payments"]["collected_irr"]["status"] == "confirmed"
    assert D(fin["payments"]["provisional_live_irr"]["amount_irr"]) > 0
    assert fin["payments"]["provisional_live_irr"]["status"] == "provisional" and fin["payments"]["has_unverified_live_payments"]


def test_test_and_live_captures_for_one_checkout_are_never_added_together(shop, finance):
    order = shop.order((shop.v1, 1))
    first = Payment.objects.get(checkout_id=order.checkout_id)
    Payment.objects.filter(pk=first.pk).update(provider_mode="live")
    extra = Payment.objects.get(pk=first.pk)
    extra.pk, extra.public_id, extra.provider_ref, extra.idempotency_key = None, __import__("uuid").uuid4(), "ref-sbx", "idem-sbx"
    extra.provider_mode = "sandbox"
    extra.save()
    pay = money(finance, order)["payments"]
    assert pay["duplicate_capture_suspected"] is True and pay["captured_count"] == 2
    assert D(pay["collected_irr"]["amount_irr"]) == D(str(first.captured_amount_irr))  # the live one only
    assert D(pay["test_collected_irr"]["amount_irr"]) == D(str(first.captured_amount_irr))


def test_payment_list_labels_each_payment_with_its_money_class(shop, finance):
    live, test = shop.order((shop.v1, 1)), shop.order((shop.v2, 1))
    set_mode(live, "live")
    classes = {r["orders"][0]["code"]: r["confirmation"] for r in finance.get(f"{S}/payments").json()["results"]}
    assert classes[live.code]["money_class"] == "real" and classes[test.code]["money_class"] == "test"
    assert classes[test.code]["provider_confirmed"] is True and "TEST" in classes[test.code]["note"]


def test_admin_order_page_does_not_call_a_test_payment_real_money(shop, make_staff):
    order = shop.order((shop.v1, 1))
    client = Client()
    client.force_login(make_staff(role="Finance Manager"))
    url = reverse("admin:orders_order_change", args=[order.pk])
    assert "counts as real money: no" in client.get(url).content.decode()
    set_mode(order, "live")
    assert "counts as real money: yes" in client.get(url).content.decode()


# ------------------------------------------------------------------------------------------------ 2. customer PII
def test_contact_details_need_customers_view(shop, finance, order_mgr, support):
    order = shop.order((shop.v1, 1))
    assert order.customer_phone and order.shipping_address
    hidden = finance.get(f"{S}/orders/{order.public_id}").json()
    assert hidden["customer"]["contact_visible"] is False and hidden["customer"]["name"] == order.customer_name
    assert "phone" not in hidden["customer"] and "email" not in hidden["customer"]
    assert hidden["shipping_address"] is None and hidden["shipping_address_visible"] is False
    assert order.customer_phone not in str(hidden)
    for client in (order_mgr, support):
        seen = client.get(f"{S}/orders/{order.public_id}").json()
        assert seen["customer"]["phone"] == order.customer_phone and seen["customer"]["contact_visible"] is True
        assert seen["shipping_address"] == order.shipping_address


def test_contact_details_stay_available_to_super_admin(shop, make_staff, login):
    order = shop.order((shop.v1, 1))
    root = login(make_staff(superuser=True))
    assert root.get(f"{S}/orders/{order.public_id}").json()["customer"]["phone"] == order.customer_phone


def test_the_list_never_exposes_phone_or_email(shop, finance, order_mgr):
    order = shop.order((shop.v1, 1))
    for client in (finance, order_mgr):
        assert order.customer_phone not in client.get(f"{S}/orders").content.decode()


def test_searching_by_phone_or_email_is_a_disclosure_and_is_gated(shop, finance, order_mgr):
    order = shop.order((shop.v1, 1))
    from apps.orders.models import Order

    Order.objects.filter(pk=order.pk).update(customer_email="someone.private@example.test")
    for term in (order.customer_phone, "someone.private@example.test"):
        assert finance.get(f"{S}/orders", {"search": term}).json()["results"] == []  # no hit, so no confirmation of the value
        assert [r["code"] for r in order_mgr.get(f"{S}/orders", {"search": term}).json()["results"]] == [order.code]
    assert [r["code"] for r in finance.get(f"{S}/orders", {"search": order.code}).json()["results"]] == [order.code]  # other search still works


def test_order_workflow_for_authorized_staff_is_unchanged(shop, order_mgr):
    order = shop.order((shop.v1, 1), pay_now=False)
    r = order_mgr.post(f"{S}/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "x", "confirm": True}, format="json")
    assert r.status_code == 200 and r.json()["customer"]["phone"] == order.customer_phone  # the returned detail is permission-aware too


def test_transition_response_to_a_role_without_customers_view_hides_contact(shop, make_staff, login):
    order = shop.order((shop.v1, 1), pay_now=False)
    both = login(adhoc(make_staff, "orders_view", "orders_manage"))
    r = both.post(f"{S}/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "x", "confirm": True}, format="json")
    assert r.status_code == 200 and "phone" not in r.json()["customer"] and r.json()["shipping_address"] is None


def test_admin_search_and_checkout_page_gate_contact_details(shop, make_staff):
    order = shop.order((shop.v1, 1))
    finance, ops = Client(), Client()
    finance.force_login(make_staff(role="Finance Manager"))
    ops.force_login(make_staff(role="Order Manager"))
    url = reverse("admin:orders_order_changelist")
    assert order.code not in finance.get(url, {"q": order.customer_phone}).content.decode()
    assert order.code in ops.get(url, {"q": order.customer_phone}).content.decode()
    checkout_url = reverse("admin:orders_checkout_change", args=[order.checkout_id])
    assert order.customer_phone not in finance.get(checkout_url).content.decode()
    assert order.customer_phone in ops.get(checkout_url).content.decode()


# ------------------------------------------------------------------------------------------------ 3. provider references
@pytest.fixture
def refunded(shop):
    order = shop.order((shop.v1, 1))
    refund = Refund.objects.create(order=order, kind="partial", status="completed", amount_irr=D("100000"), reason="r", provider_ref=REF)
    return order, refund


def test_refund_provider_reference_needs_payments_view(refunded, finance, order_mgr):
    _, refund = refunded
    ops = order_mgr.get(f"{S}/refunds/{refund.public_id}").json()
    assert "provider_ref" not in ops and "provider_refunds" not in ops and REF not in str(ops)
    full = finance.get(f"{S}/refunds/{refund.public_id}").json()
    assert full["provider_ref"] == REF and full["provider_refunds"] == []


def test_refund_search_cannot_be_used_to_probe_a_provider_reference(refunded, finance, order_mgr):
    order, refund = refunded
    assert order_mgr.get(f"{S}/refunds", {"search": REF}).json()["results"] == []
    assert len(finance.get(f"{S}/refunds", {"search": REF}).json()["results"]) == 1
    assert len(order_mgr.get(f"{S}/refunds", {"search": order.code}).json()["results"]) == 1  # normal search unaffected
    assert REF not in order_mgr.get(f"{S}/refunds").content.decode()


def test_order_detail_shows_refund_provider_reference_only_to_payment_viewers(refunded, finance, order_mgr):
    order, _ = refunded
    ops = order_mgr.get(f"{S}/orders/{order.public_id}").json()
    assert REF not in str(ops) and ops["financial"]["refunds"]["items"][0]["amount_irr"] == "100000"
    assert finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["refunds"]["items"][0]["provider_ref"] == REF


def test_payment_provider_reference_in_order_search_needs_payments_view(shop, finance, order_mgr):
    order = shop.order((shop.v1, 1))
    ref = Payment.objects.get(checkout_id=order.checkout_id).provider_ref
    assert order_mgr.get(f"{S}/orders", {"search": ref}).json()["results"] == []
    assert [r["code"] for r in finance.get(f"{S}/orders", {"search": ref}).json()["results"]] == [order.code]
    assert ref not in order_mgr.get(f"{S}/orders/{order.public_id}").content.decode()


def test_admin_refund_page_gates_the_provider_reference(refunded, make_staff):
    _, refund = refunded
    ops, fin = Client(), Client()
    ops.force_login(make_staff(role="Order Manager"))
    fin.force_login(make_staff(role="Finance Manager"))
    page = reverse("admin:orders_refund_change", args=[refund.pk])
    assert REF not in ops.get(page).content.decode() and REF in fin.get(page).content.decode()
    listing = reverse("admin:orders_refund_changelist")
    assert ops.get(listing, {"q": REF}).content.decode().count(str(refund.public_id)) == 0
    assert fin.get(listing, {"q": REF}).content.decode().count(str(refund.public_id)) >= 1


def test_audit_entries_do_not_carry_provider_references(shop, order_mgr):
    from apps.audit.models import AuditLog

    order = shop.order((shop.v1, 1), pay_now=False)
    order_mgr.post(f"{S}/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "x", "confirm": True}, format="json")
    assert REF not in " ".join(str(e.metadata) for e in AuditLog.objects.all())
