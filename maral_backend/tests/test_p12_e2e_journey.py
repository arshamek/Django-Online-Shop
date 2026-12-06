"""
Phase 12 - end-to-end customer journey, driven ONLY through the public HTTP API (no service calls in between), once
for direct-inventory purchasing and once for proxy purchasing.

    1 homepage  2 search  3 product detail  4 pick size + colour  5 add to cart (as a guest)
    6 register / sign in (+ guest cart merge)  7 delivery address  8 price quote  9 place order
    10 simulated payment (signed provider webhook)  11 order status  12 delivery tracking

Staff steps after payment (processing, purchasing, shipping) also go through the staff API, because the customer cannot
see "delivered" until staff really moved the order there.

Status: written in Phase 12 against the Phase 7/8 helpers. NOT executed in the authoring environment (no Django /
SQL Server available there) - see docs/testing/TEST_REPORT.md.
"""

import pytest
from rest_framework.test import APIClient

from apps.inventory.models import InventoryItem
from apps.orders.models import Order
from tests.phase7_helpers import API, make_product, pay, setup_shop

pytestmark = pytest.mark.django_db

ADDRESS = {
    "recipient_name": "سارا محمدی", "phone": "+989121234567", "country": "IR", "province": "تهران", "city": "تهران",
    "address_line1": "ولیعصر، پلاک ۱۲", "postal_code": "1234567890",
}  # fmt: skip
PASSWORD = "Correct-Horse-9x"


@pytest.fixture
def shop():
    setup_shop()


@pytest.fixture
def order_manager(make_staff, login):
    return login(make_staff(role="Order Manager"))


def _catalogue(fulfillment):
    """One product, two sizes x one colour, in the requested fulfilment model."""
    spec = {"fulfillment": fulfillment, "color": "black"}
    if fulfillment == "DIRECT_INVENTORY":
        spec["stock"] = 5
    product, variants = make_product(
        {**spec, "size": "m"}, {**spec, "size": "l"}, slug=f"e2e-{fulfillment.lower()}-coat", names={"fa": "کاپشن پشمی مارال"}
    )
    return product, {v.sku: v for v in variants}


def _walk_customer_journey(fulfillment):
    product, _ = _catalogue(fulfillment)
    browser = APIClient()

    # 1. homepage
    assert browser.get(f"{API}/storefront/homepage").status_code == 200

    # 2. search (Persian query)
    found = browser.get(f"{API}/products/search", {"q": "کاپشن"})
    assert found.status_code == 200
    assert product.slug in [r["slug"] for r in found.json()["results"]]

    # 3. product details
    detail = browser.get(f"{API}/products/{product.slug}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["fulfillment_type"] == fulfillment and body["available"] is True

    # 4. choose size L + colour black from what the page offered
    chosen = next(v for v in body["variants"] if v["size"]["code"] == "l" and v["color"]["code"] == "black")
    assert chosen["available"] is True and chosen["fulfillment_type"] == fulfillment

    # 5. add to cart as a guest
    guest_token = browser.post(f"{API}/cart").json()["guest_token"]
    browser.defaults["HTTP_X_GUEST_TOKEN"] = guest_token
    added = browser.post(f"{API}/cart/items", {"variant_id": chosen["id"], "quantity": 2}, format="json")
    assert added.status_code == 201, added.content
    assert [i["quantity"] for i in added.json()["items"]] == [2]

    # 6. register (signs in) and merge the guest cart into the customer cart
    registered = browser.post(
        f"{API}/auth/register",
        {"email": f"{fulfillment.lower()}@example.com", "password": PASSWORD, "first_name": "سارا", "last_name": "محمدی"},
        format="json",
    )
    assert registered.status_code == 201, registered.content
    assert browser.get(f"{API}/me").status_code == 200
    merged = browser.post(f"{API}/cart/merge", HTTP_X_GUEST_TOKEN=guest_token)
    assert merged.status_code == 200, merged.content
    assert [(i["size"]["code"], i["quantity"]) for i in merged.json()["items"]] == [("l", 2)]

    # 7. delivery information
    address = browser.post(f"{API}/me/addresses", ADDRESS, format="json")
    assert address.status_code == 201, address.content
    request_body = {"address_id": address.json()["id"], "shipping_method": "standard", "currency": "IRT"}

    # 8. price quote: the preview saves nothing and equals what the real checkout then fixes
    preview = browser.post(f"{API}/checkout/preview", request_body, format="json")
    assert preview.status_code == 200 and preview.json()["preview"] is True
    checkout = browser.post(f"{API}/checkout", request_body, format="json")
    assert checkout.status_code == 201, checkout.content
    assert checkout.json()["totals"] == preview.json()["totals"]

    # 9. place the order (idempotent: a retried request must not create a second order)
    placed = browser.post(
        f"{API}/orders", {"checkout_id": checkout.json()["id"]}, format="json", HTTP_IDEMPOTENCY_KEY="e2e-key-1"
    )
    assert placed.status_code == 201, placed.content
    retried = browser.post(
        f"{API}/orders", {"checkout_id": checkout.json()["id"]}, format="json", HTTP_IDEMPOTENCY_KEY="e2e-key-1"
    )
    assert retried.status_code in (200, 201)
    assert Order.objects.count() == 1
    order_id = placed.json()["orders"][0]["id"]
    order = Order.objects.get(public_id=order_id)
    assert order.order_type == fulfillment and order.status == "PENDING_PAYMENT"

    # 10. simulated payment: the provider (not the browser) confirms through a signed webhook
    pay(placed.json())  # asserts HTTP 200 from the webhook itself
    order.refresh_from_db()
    assert order.status == "PAID"

    # 11. order status as the customer sees it
    status = browser.get(f"{API}/orders/{order_id}")
    assert status.status_code == 200 and status.json()["status"] == "PAID"
    assert [o["id"] for o in browser.get(f"{API}/orders").json()["results"]] == [order_id]

    return browser, order, chosen


def _staff_moves(order_manager, order, *steps):
    url = f"{API}/staff/orders/{order.public_id}/transition"
    for target, extra in steps:
        response = order_manager.post(url, {"to_status": target, "confirm": True, **extra}, format="json")
        assert response.status_code == 200, (target, response.content)


def test_direct_inventory_journey(shop, order_manager):
    browser, order, chosen = _walk_customer_journey("DIRECT_INVENTORY")

    # stock was taken for the 2 units bought (5 received)
    assert InventoryItem.objects.get(variant__public_id=chosen["id"]).sellable == 3

    _staff_moves(
        order_manager,
        order,
        ("PROCESSING", {}),
        ("READY_TO_SHIP", {}),
        ("SHIPPED", {"tracking_carrier": "Post", "tracking_number": "RX-E2E-1"}),
    )
    # 12. delivery tracking - shipped, with the carrier's number visible to the owner
    tracking = browser.get(f"{API}/orders/{order.public_id}/tracking").json()
    assert tracking["status"] == "SHIPPED"
    assert [s["status"] for s in tracking["steps"]][-2:] == ["SHIPPED", "DELIVERED"]
    _staff_moves(order_manager, order, ("DELIVERED", {}))
    final = browser.get(f"{API}/orders/{order.public_id}/tracking").json()
    assert final["status"] == "DELIVERED" and final["steps"][-1]["current"] is True


def test_proxy_purchase_journey(shop, order_manager):
    browser, order, _ = _walk_customer_journey("PROXY_PURCHASE")

    # the customer sees the longer proxy path (buying + international transit), the direct path does not have it
    path = [s["status"] for s in browser.get(f"{API}/orders/{order.public_id}/tracking").json()["steps"]]
    assert {"PURCHASE_PENDING", "PURCHASED", "IN_TRANSIT"} <= set(path)

    _staff_moves(order_manager, order, ("PROCESSING", {}), ("PURCHASE_PENDING", {}))
    # buying is not complete without the source store's order number (business rule from Phase 7)
    refused = order_manager.post(
        f"{API}/staff/orders/{order.public_id}/transition", {"to_status": "PURCHASED", "confirm": True}, format="json"
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "source_order_ref_required"
    _staff_moves(
        order_manager,
        order,
        ("PURCHASED", {"source_order_ref": "TY-E2E-1"}),
        ("IN_TRANSIT", {}),
        ("READY_TO_SHIP", {}),
        ("SHIPPED", {"tracking_carrier": "Post", "tracking_number": "RX-E2E-2"}),
    )
    # 12. delivery tracking
    tracking = browser.get(f"{API}/orders/{order.public_id}/tracking").json()
    assert tracking["status"] == "SHIPPED"
    _staff_moves(order_manager, order, ("DELIVERED", {}))
    assert browser.get(f"{API}/orders/{order.public_id}/tracking").json()["steps"][-1]["current"] is True
    order.refresh_from_db()
    assert order.status == "DELIVERED"
