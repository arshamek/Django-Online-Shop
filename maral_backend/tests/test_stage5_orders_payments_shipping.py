"""Phase 10, Stage 5 - order, payment, refund and shipment administration (API). Numbers are SYNTHETIC."""

from datetime import timedelta
from decimal import Decimal as D
from unittest import mock

import pytest
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.orders.models import Order, Refund
from apps.payments.models import Payment, PaymentStatus
from apps.shipping.models import Shipment
from apps.shipping.services import shipments
from tests.stage5_helpers import API, Shop, adhoc, set_mode

pytestmark = pytest.mark.django_db
S = f"{API}/staff"


@pytest.fixture
def shop(make_user, login):
    return Shop(make_user, login)


@pytest.fixture
def order_mgr(make_staff, login):
    return login(make_staff(role="Order Manager"))


@pytest.fixture
def finance(make_staff, login):
    return login(make_staff(role="Finance Manager"))


@pytest.fixture
def support(make_staff, login):
    return login(make_staff(role="Customer Support"))


def audit_for(action, **filters):
    return AuditLog.objects.filter(action=action, **filters)


# ------------------------------------------------------------------------------------------------ order list
def test_order_list_is_paginated_and_carries_payment_state(shop, order_mgr):
    paid = shop.order((shop.v1, 1))
    unpaid = shop.order((shop.v2, 1), pay_now=False)
    body = order_mgr.get(f"{S}/orders?page_size=1").json()
    assert body["count"] == 2 and len(body["results"]) == 1 and body["next"]
    rows = {r["code"]: r for r in order_mgr.get(f"{S}/orders").json()["results"]}
    assert rows[paid.code]["payment"]["state"] == "captured" and rows[paid.code]["payment"]["provider_confirmed"] is True
    assert rows[unpaid.code]["payment"]["state"] == "pending" and rows[unpaid.code]["payment"]["provider_confirmed"] is False
    assert rows[paid.code]["total_irr"] == str(paid.total_irr) and rows[paid.code]["currency"] == "IRR"


def test_order_list_search_and_filters(shop, order_mgr):
    a = shop.order((shop.v1, 1))
    b = shop.order((shop.v2, 1), pay_now=False)
    get = lambda q: {r["code"] for r in order_mgr.get(f"{S}/orders?{q}").json()["results"]}  # noqa: E731
    assert get(f"search={a.code}") == {a.code}
    assert get(f"search={b.customer_name[:4]}") >= {b.code}
    assert get(f"search={a.customer_phone}") >= {a.code}
    assert get(f"search={shop.v2.sku}") == {b.code}  # by SKU
    ref = Payment.objects.get(checkout_id=a.checkout_id).provider_ref
    assert get(f"search={ref}") == set()  # Order Manager has no payments_view: a hit would disclose the reference
    assert get(f"status={b.status}") == {b.code}
    assert get("payment_status=captured") == {a.code}
    assert get("payment_status=pending") == {b.code}
    assert get("payment_status=none") == set()
    assert get("shipping_status=none") == {a.code, b.code}
    assert get("currency=IRR") <= {a.code, b.code} and get("currency=XXX") == set()
    assert get("customer=" + str(b.user.public_id)) == {b.code}
    day = timezone.now().date().isoformat()
    assert get(f"date_from={day}T00:00:00Z") == {a.code, b.code}
    assert get(f"date_to={(timezone.now() - timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')}") == set()
    assert get("paid_from=" + (timezone.now() - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')) == {a.code}
    assert [r["code"] for r in order_mgr.get(f"{S}/orders?ordering=total_irr").json()["results"]][0] in {a.code, b.code}


def test_order_list_rejects_invalid_filters(shop, order_mgr):
    shop.order((shop.v1, 1))
    for q in ("status=NOPE", "payment_status=maybe", "shipping_status=nope", "order_type=X", "date_from=soon", "customer=x", "ordering=nope"):
        assert order_mgr.get(f"{S}/orders?{q}").status_code == 400, q


def test_order_list_query_count_is_bounded(shop, order_mgr, django_assert_max_num_queries):
    for _ in range(4):
        shop.order((shop.v1, 1))
    with django_assert_max_num_queries(12):  # same count for 4 orders or 40: payment/shipment state is annotated
        assert order_mgr.get(f"{S}/orders?page_size=50").status_code == 200


def test_order_endpoints_need_orders_view(make_staff, login, shop):
    order = shop.order((shop.v1, 1))
    nobody = login(adhoc(make_staff, "pricing_manage"))
    assert nobody.get(f"{S}/orders").status_code == 403
    assert nobody.get(f"{S}/orders/{order.public_id}").status_code == 403


# ------------------------------------------------------------------------------------------------ order detail
def test_order_detail_classifies_money_and_keeps_snapshots(shop, order_mgr, finance):
    order = shop.order((shop.v1, 2))
    item = order.items.get()
    d = finance.get(f"{S}/orders/{order.public_id}").json()
    line = d["items"][0]
    assert line["quantity"] == 2 and line["price_snapshot"]["line_total_irr"] == str(item.line_total_irr)
    assert line["exchange_rate"]["rate"] == str(item.exchange_rate) and "never recalculated" in line["price_snapshot"]["note"]
    fin = d["financial"]
    assert fin["order_total"]["amount_irr"] == str(order.total_irr)
    assert "Not collected revenue" in fin["order_total"]["note"]
    assert fin["billed_breakdown"]["tax"]["recorded"] is False
    pay = fin["payments"]
    assert pay["scope"] == "checkout" and pay["attempts"] == 1 and pay["captured_count"] == 1
    assert pay["payments"][0]["confirmation"]["provider_confirmed"] is True
    captured = Payment.objects.get().captured_amount_irr
    assert D(pay["collected_irr"]["amount_irr"]) == 0  # the fixture provider is not live: not real money
    assert D(pay["test_collected_irr"]["amount_irr"]) == D(str(captured))
    assert pay["payments"][0]["confirmation"]["money_class"] == "test"
    set_mode(order, "live")
    live = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]
    assert D(live["payments"]["collected_irr"]["amount_irr"]) == D(str(captured)) and live["outstanding"]["amount_irr"] == "0"
    assert d["shipping"]["actual_carrier_cost"]["status"] == "unavailable"
    assert d["history"] and d["support_notes"] == {"available": False, "url": None}  # Finance has no notes access


def test_order_detail_hides_payment_and_profit_from_roles_without_those_permissions(shop, order_mgr, finance):
    order = shop.order((shop.v1, 1))
    ops = order_mgr.get(f"{S}/orders/{order.public_id}").json()["financial"]
    assert "payments" not in ops and "estimated_profit" not in ops and "realized_profit" not in ops
    assert ops["order_total"] and ops["refunds"]
    fin = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]
    assert "payments" in fin and "estimated_profit" in fin and "realized_profit" in fin


def test_realized_profit_is_unavailable_without_actual_costs_never_zero(shop, finance):
    order = shop.order((shop.v1, 1))
    realized = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["realized_profit"]
    assert realized["status"] == "unavailable" and realized["amount_irr"] is None


def test_unpaid_order_has_outstanding_amount_and_no_profit(shop, finance):
    order = shop.order((shop.v1, 1), pay_now=False)
    fin = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]
    assert fin["outstanding"]["amount_irr"] == str(order.total_irr) and fin["outstanding"]["status"] != "confirmed"
    assert fin["payments"]["collected_irr"]["amount_irr"] == "0"
    assert fin["estimated_profit"]["amount_irr"] is None and fin["realized_profit"]["status"] == "unavailable"


# ------------------------------------------------------------------------------------------------ multiple attempts, confirmation
def test_failed_attempts_are_not_added_to_collected_money(shop, finance):
    order = shop.order((shop.v1, 1))
    set_mode(order, "live")
    good = Payment.objects.get(checkout_id=order.checkout_id)
    Payment.objects.filter(pk=good.pk).update(created_at=timezone.now() - timedelta(hours=1))
    failed = Payment.objects.get(pk=good.pk)
    failed.pk = None
    failed.public_id = __import__("uuid").uuid4()
    failed.provider_ref = "ref-failed-attempt"
    failed.idempotency_key = "idem-failed"
    failed.status = PaymentStatus.FAILED
    failed.failure_code, failed.failure_reason = "declined", "Card declined"
    failed.captured_at, failed.verified_at = None, None
    failed.save()
    pay = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert pay["attempts"] == 2 and pay["failed_attempts"] == 1 and pay["captured_count"] == 1
    assert pay["duplicate_capture_suspected"] is False
    assert pay["collected_irr"]["amount_irr"] == str(good.captured_amount_irr)  # the failed attempt adds nothing
    ops = finance.get(f"{S}/orders/{order.public_id}").json()["failed_operations"]
    assert any(f["kind"] == "payment" and f["code"] == "declined" for f in ops)


def test_two_captured_payments_for_one_checkout_are_flagged_not_hidden(shop, finance):
    order = shop.order((shop.v1, 1))
    first = Payment.objects.get(checkout_id=order.checkout_id)
    dup = Payment.objects.get(pk=first.pk)
    dup.pk, dup.public_id, dup.provider_ref, dup.idempotency_key = None, __import__("uuid").uuid4(), "ref-dup", "idem-dup"
    dup.save()
    pay = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert pay["captured_count"] == 2 and pay["duplicate_capture_suspected"] is True


def test_a_captured_record_without_verification_is_not_provider_confirmed(shop, finance):
    order = shop.order((shop.v1, 1))
    set_mode(order, "live")
    Payment.objects.filter(checkout_id=order.checkout_id).update(verified_at=None)
    rows = finance.get(f"{S}/payments").json()["results"]
    row = next(r for r in rows if r["orders"][0]["code"] == order.code)
    assert row["status"] == "captured" and row["confirmation"]["provider_confirmed"] is False
    assert row["confirmation"]["basis"] == "local_record_only"
    fin = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert D(fin["collected_irr"]["amount_irr"]) == 0  # live but unverified: provisional only, never collected money
    assert fin["provisional_live_irr"]["status"] == "provisional"
    assert finance.get(f"{S}/payments?confirmed=true").json()["results"] == []
    assert len(finance.get(f"{S}/payments?confirmed=false").json()["results"]) == 1


def test_shared_checkout_payment_is_not_split_per_order(shop, finance, make_user, login):
    mixed_buyer = make_user()
    from tests.phase7_helpers import make_address, make_product, new_checkout, place_order, put_in_cart

    _, (direct,) = make_product({"fulfillment": "DIRECT_INVENTORY", "stock": 3})
    client = login(mixed_buyer)
    put_in_cart(client, direct, 1)
    put_in_cart(client, shop.v1, 1)
    r = place_order(client, new_checkout(client, make_address(mixed_buyer)), key="mixed-1")
    assert r.status_code == 201 and len(r.json()["orders"]) == 2
    order = Order.objects.get(public_id=r.json()["orders"][0]["id"])
    pay = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["payments"]
    assert pay["shared_checkout"] is True and pay["orders_in_checkout"] == 2 and "not split" in pay["note"]
    row = finance.get(f"{S}/payments").json()["results"][0]
    assert len(row["orders"]) == 2
    assert D(row["original_order_amount"]["amount_irr"]) == sum(D(o["total_irr"]) for o in row["orders"])


# ------------------------------------------------------------------------------------------------ transitions
def test_cancel_requires_reason_and_confirmation_and_is_audited(shop, order_mgr):
    order = shop.order((shop.v1, 1), pay_now=False)
    url = f"{S}/orders/{order.public_id}/transition"
    no_reason = order_mgr.post(url, {"to_status": "CANCELLED", "confirm": True}, format="json")
    assert no_reason.status_code == 422 and no_reason.json()["error"]["code"] == "reason_required"
    no_confirm = order_mgr.post(url, {"to_status": "CANCELLED", "reason": "customer asked"}, format="json")
    assert no_confirm.status_code == 422 and no_confirm.json()["error"]["code"] == "confirmation_required"
    order.refresh_from_db()
    assert order.status == "PENDING_PAYMENT" and not audit_for("order.status_changed", target_id=str(order.public_id)).exists()
    assert not order.history.filter(to_status="CANCELLED").exists()  # the refused attempt left nothing behind
    ok = order_mgr.post(url, {"to_status": "CANCELLED", "reason": "customer asked", "confirm": True}, format="json")
    assert ok.status_code == 200 and ok.json()["status"] == "CANCELLED"
    event = audit_for("order.status_changed", target_id=str(order.public_id)).get()
    assert event.metadata["from_status"] == "PENDING_PAYMENT" and event.metadata["to_status"] == "CANCELLED"
    assert event.metadata["reason"] == "customer asked" and event.metadata["confirmed"] is True
    assert order.history.filter(to_status="CANCELLED", reason="customer asked").exists()


def test_invalid_and_forbidden_moves_are_refused_by_the_state_machine(shop, order_mgr):
    order = shop.order((shop.v1, 1), pay_now=False)
    url = f"{S}/orders/{order.public_id}/transition"
    for target, code in (("DELIVERED", None), ("NOT_A_STATUS", None), ("REFUNDED", "use_refund_workflow"), ("REFUND_PENDING", "use_refund_workflow"), ("PAID", "use_payment_flow")):
        r = order_mgr.post(url, {"to_status": target, "reason": "x", "confirm": True}, format="json")
        assert r.status_code in (400, 409, 422), target
        if code:
            assert r.json()["error"]["code"] == code
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"


def test_detail_lists_allowed_moves_with_their_rules(shop, order_mgr):
    order = shop.order((shop.v1, 1), pay_now=False)
    options = {o["to_status"]: o for o in order_mgr.get(f"{S}/orders/{order.public_id}").json()["transition_options"]}
    assert options["CANCELLED"]["reason_required"] and options["CANCELLED"]["confirmation_required"]
    assert set(options) == set(order_mgr.get(f"{S}/orders/{order.public_id}").json()["allowed_next"])


def test_roles_without_orders_manage_cannot_move_orders(shop, make_staff, login, finance, support):
    order = shop.order((shop.v1, 1), pay_now=False)
    body = {"to_status": "CANCELLED", "reason": "x", "confirm": True}
    for client in (finance, support):
        assert client.post(f"{S}/orders/{order.public_id}/transition", body, format="json").status_code == 403
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"
    seen = support.get(f"{S}/orders/{order.public_id}")
    assert seen.status_code == 200 and seen.json()["support_notes"]["available"] is True  # may look, may not move
    assert "payments" not in seen.json()["financial"] and "estimated_profit" not in seen.json()["financial"]


# ------------------------------------------------------------------------------------------------ payments + refunds
def test_payment_list_and_detail_separate_local_status_from_provider_confirmation(shop, finance):
    order = shop.order((shop.v1, 1))
    pending = shop.order((shop.v2, 1), pay_now=False)
    rows = {r["orders"][0]["code"]: r for r in finance.get(f"{S}/payments").json()["results"]}
    assert rows[order.code]["confirmation"]["provider_confirmed"] is True
    assert rows[pending.code]["confirmation"]["provider_confirmed"] is False and rows[pending.code]["status"] == "pending"
    assert rows[order.code]["charge"]["currency"] and rows[order.code]["original_order_amount"]["amount_irr"] == str(order.total_irr)
    assert rows[order.code]["redirect_url"] == ""  # a live payment link is never shown to staff
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    detail = finance.get(f"{S}/payments/{payment.public_id}").json()
    assert detail["attempts"][0]["is_this_payment"] and detail["reconciliation"]["last_verified_at"]
    assert "raw" not in detail and all("raw" not in t for t in detail["transactions"])
    assert not any(k in detail for k in ("idempotency_key", "credentials", "api_key", "secret"))
    get = lambda q: finance.get(f"{S}/payments?{q}").json()["results"]  # noqa: E731
    assert len(get("status=pending")) == 1 and len(get(f"order={order.code}")) == 1
    assert len(get(f"search={payment.provider_ref}")) == 1 and len(get("currency=ZZZ")) == 0
    assert finance.get(f"{S}/payments?status=weird").status_code == 400


def test_payment_views_need_payments_view(shop, order_mgr, support):
    order = shop.order((shop.v1, 1))
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    assert order_mgr.get(f"{S}/payments").status_code == 403
    assert support.get(f"{S}/payments/{payment.public_id}").status_code == 403


def test_refund_list_and_detail_show_local_workflow_status(shop, finance, order_mgr):
    order = shop.order((shop.v1, 1))
    refund = Refund.objects.create(order=order, kind="partial", status="requested", amount_irr=D("1000000"), reason="damaged")
    rows = finance.get(f"{S}/refunds").json()["results"]
    assert rows[0]["amount_irr"] == "1000000" and rows[0]["counts_as_refunded"] is False and rows[0]["currency"] == "IRR"
    detail = finance.get(f"{S}/refunds/{refund.public_id}").json()
    assert detail["locally_recorded_status"] == "requested" and "local workflow" in detail["note"]
    assert detail["provider_refunds"] == []
    assert len(finance.get(f"{S}/refunds?status=requested&order={order.code}").json()["results"]) == 1
    assert finance.get(f"{S}/refunds?status=bogus").status_code == 400
    # only completed refunds are subtracted anywhere
    fin = finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["refunds"]
    assert fin["completed_irr"] == "0" and fin["open_irr"] == "1000000"
    Refund.objects.filter(pk=refund.pk).update(status="completed")
    assert finance.get(f"{S}/orders/{order.public_id}").json()["financial"]["refunds"]["completed_irr"] == "1000000"


def test_viewing_never_contacts_a_provider_or_carrier(shop, finance, order_mgr, make_staff):
    order = shop.order((shop.v1, 1))
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    refund = Refund.objects.create(order=order, kind="partial", status="approved", amount_irr=D("500000"), reason="r")
    direct = shop.direct_order(staff=make_staff(role="Order Manager"))
    shipment = shipments.create_shipment(direct, actor=None, carrier="Post", tracking_number="RR123456789IR")
    boom = AssertionError("a provider was contacted by a read-only view")
    with mock.patch("apps.payments.services.verify_payment", side_effect=boom), mock.patch(
        "apps.shipping.services.shipments.sync_from_provider", side_effect=boom
    ), mock.patch("socket.socket.connect", side_effect=boom):
        for client in (finance, order_mgr):
            for path in ("/orders?page_size=5", f"/orders/{order.public_id}", "/shipments", "/refunds", f"/refunds/{refund.public_id}"):
                assert client.get(S + path).status_code in (200, 403), path
        for path in ("/payments", f"/payments/{payment.public_id}"):
            assert finance.get(S + path).status_code == 200
        assert order_mgr.get(f"{S}/shipments/{shipment.public_id}").status_code == 200
    assert Refund.objects.get(pk=refund.pk).status == "approved"  # nothing was executed


# ------------------------------------------------------------------------------------------------ shipping
@pytest.fixture
def shipped(shop, make_staff):
    staff = make_staff(role="Order Manager")
    order = shop.direct_order(staff=staff)
    shipment = shipments.create_shipment(order, actor=staff, carrier="Post", tracking_number="RR123456789IR")
    return order, shipment


def test_shipment_list_filters_and_no_invented_costs(shipped, order_mgr):
    order, shipment = shipped
    rows = order_mgr.get(f"{S}/shipments").json()["results"]
    assert rows[0]["tracking_number"] == "RR123456789IR" and rows[0]["carrier_cost"]["status"] == "unavailable"
    assert "recorded in this system" in rows[0]["data_source"]
    get = lambda q: order_mgr.get(f"{S}/shipments?{q}").json()["results"]  # noqa: E731
    assert len(get(f"status={shipment.status}")) == 1 and get("status=delivered") == []
    assert len(get("has_tracking=true")) == 1 and get("has_tracking=false") == []
    assert len(get("search=RR123456789IR")) == 1 and len(get(f"search={order.code}")) == 1
    assert len(get(f"provider={shipment.provider_key}")) == 1 and get("provider=nope") == []
    assert len(get("carrier=post")) == 1 and get("problem=1") == []
    assert get(f"date_to={(timezone.now() - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')}") == []
    for bad in ("status=weird", "date_from=never", "ordering=weird"):
        assert order_mgr.get(f"{S}/shipments?{bad}").status_code == 400, bad


def test_shipment_detail_shows_history_and_tracking(shipped, order_mgr):
    _, shipment = shipped
    detail = order_mgr.get(f"{S}/shipments/{shipment.public_id}").json()
    assert detail["tracking_number"] == "RR123456789IR" and detail["events"] and detail["problem"] is False


def test_shipment_problems_are_filterable(shipped, order_mgr, make_staff):
    order, shipment = shipped
    Shipment.objects.filter(pk=shipment.pk).update(status="exception")
    assert len(order_mgr.get(f"{S}/shipments?problem=1").json()["results"]) == 1
    detail = order_mgr.get(f"{S}/orders/{order.public_id}").json()
    assert detail["shipping"]["shipments"][0]["status"] == "exception"


def test_shipment_views_need_order_permissions(shipped, make_staff, login):
    _, shipment = shipped
    nobody = login(adhoc(make_staff, "pricing_manage"))
    assert nobody.get(f"{S}/shipments").status_code == 403
    assert nobody.get(f"{S}/shipments/{shipment.public_id}").status_code == 403


def test_provider_sync_is_audited_and_only_runs_on_post(shipped, order_mgr):
    _, shipment = shipped
    with mock.patch("apps.shipping.services.shipments.sync_from_provider", return_value=3) as sync:
        order_mgr.get(f"{S}/shipments/{shipment.public_id}")
        assert sync.call_count == 0
        r = order_mgr.post(f"{S}/shipments/{shipment.public_id}/sync")
        assert r.status_code == 200 and sync.call_count == 1
    event = audit_for("shipment.synced").get()
    assert event.metadata["new_events"] == 3 and event.metadata["shipment"] == str(shipment.public_id)
    assert "tracking" not in str(event.metadata).lower() or "number" not in event.metadata


def test_audit_metadata_never_contains_secrets_or_payment_details(shop, order_mgr, finance):
    order = shop.order((shop.v1, 1), pay_now=False)
    order_mgr.post(f"{S}/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "ok", "confirm": True}, format="json")
    blob = " ".join(str(e.metadata).lower() for e in AuditLog.objects.filter(action__startswith="order."))
    for needle in ("password", "secret", "token", "card", "cvv", "api_key", "redirect_url"):
        assert needle not in blob
