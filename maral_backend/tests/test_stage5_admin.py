"""Phase 10, Stage 5 - Django Admin enforces the same rules as the API (permissions, services, audit)."""

from decimal import Decimal as D

import pytest
from django.test import Client
from django.urls import reverse

from apps.audit.models import AuditLog
from apps.catalog.models import VariantPrice
from apps.currencies.models import Currency, ExchangeRate
from apps.orders.models import Order
from apps.payments.models import Payment
from apps.pricing.models import PriceHistory
from apps.shipping.models import Shipment
from apps.shipping.services import shipments
from tests.stage5_helpers import Shop, adhoc

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop(make_user, login):
    return Shop(make_user, login)


def admin_client(user):
    client = Client()
    client.force_login(user)
    return client


def status(client, name, *args, method="get", data=None):
    url = reverse(name, args=args)
    response = client.post(url, data or {}) if method == "post" else client.get(url)
    return response.status_code


# ------------------------------------------------------------------------------------------------ orders / payments / shipments
def test_order_pages_follow_orders_view(shop, make_staff):
    order = shop.order((shop.v1, 1))
    ok = admin_client(make_staff(role="Order Manager"))
    assert status(ok, "admin:orders_order_changelist") == 200
    assert status(ok, "admin:orders_order_change", order.pk) == 200
    nobody = admin_client(adhoc(make_staff, "pricing_manage"))
    assert status(nobody, "admin:orders_order_changelist") == 403
    assert status(nobody, "admin:orders_order_change", order.pk) == 403


def test_order_admin_search_and_filters_work(shop, make_staff):
    order = shop.order((shop.v1, 1))
    client = admin_client(make_staff(role="Order Manager"))
    url = reverse("admin:orders_order_changelist")
    assert order.code in client.get(url, {"q": order.code}).content.decode()
    assert order.code in client.get(url, {"status__exact": order.status}).content.decode()
    assert order.code not in client.get(url, {"q": "NO-SUCH-ORDER"}).content.decode()


def test_order_status_cannot_be_edited_even_by_a_superuser(shop, make_staff):
    order = shop.order((shop.v1, 1), pay_now=False)
    root = admin_client(make_staff(superuser=True))
    url = reverse("admin:orders_order_change", args=[order.pk])
    assert root.get(url).status_code == 200
    assert root.post(url, {"status": "CANCELLED"}).status_code == 403
    assert root.post(reverse("admin:orders_order_delete", args=[order.pk]), {"post": "yes"}).status_code == 403
    assert root.post(reverse("admin:orders_order_add"), {"status": "PAID"}).status_code == 403
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"


def test_admin_order_page_shows_payments_only_to_payment_viewers(shop, make_staff):
    order = shop.order((shop.v1, 1))
    url = reverse("admin:orders_order_change", args=[order.pk])
    ops = admin_client(make_staff(role="Order Manager")).get(url).content.decode()
    assert "need payment access" in ops and "provider confirmed" not in ops
    fin = admin_client(make_staff(role="Finance Manager")).get(url).content.decode()
    assert "provider confirmed: yes" in fin and "not collected revenue" in fin.lower()


def test_admin_move_order_uses_the_same_service_rules(shop, make_staff):
    order = shop.order((shop.v1, 1), pay_now=False)
    client = admin_client(make_staff(role="Order Manager"))
    url = reverse("admin:orders_order_transition", args=[order.pk])
    assert client.get(url).status_code == 200
    # no reason, no confirmation: refused and nothing changes
    client.post(url, {"to_status": "CANCELLED", "reason": "", "confirm": ""})
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"
    client.post(url, {"to_status": "CANCELLED", "reason": "asked to cancel"})
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"  # still needs confirmation
    r = client.post(url, {"to_status": "CANCELLED", "reason": "asked to cancel", "confirm": "on"})
    assert r.status_code == 302 and Order.objects.get(pk=order.pk).status == "CANCELLED"
    event = AuditLog.objects.get(action="order.status_changed", target_id=str(order.public_id))
    assert event.metadata["from_status"] == "PENDING_PAYMENT" and event.metadata["confirmed"] is True


def test_admin_move_order_is_refused_without_orders_manage(shop, make_staff):
    order = shop.order((shop.v1, 1), pay_now=False)
    url = reverse("admin:orders_order_transition", args=[order.pk])
    assert admin_client(make_staff(role="Finance Manager")).get(url).status_code == 404
    assert admin_client(make_staff(role="Customer Support")).post(url, {"to_status": "CANCELLED", "reason": "x", "confirm": "on"}).status_code == 404
    assert Order.objects.get(pk=order.pk).status == "PENDING_PAYMENT"


def test_payment_admin_needs_payments_view_and_hides_secrets(shop, make_staff):
    order = shop.order((shop.v1, 1))
    payment = Payment.objects.get(checkout_id=order.checkout_id)
    assert status(admin_client(make_staff(role="Order Manager")), "admin:payments_payment_changelist") == 403
    finance = admin_client(make_staff(role="Finance Manager"))
    assert status(finance, "admin:payments_payment_changelist") == 200
    page = finance.get(reverse("admin:payments_payment_change", args=[payment.pk])).content.decode()
    assert payment.idempotency_key not in page
    assert finance.post(reverse("admin:payments_payment_change", args=[payment.pk]), {"status": "failed"}).status_code == 403
    assert finance.post(reverse("admin:payments_payment_delete", args=[payment.pk]), {"post": "yes"}).status_code == 403
    assert Payment.objects.get(pk=payment.pk).status == "captured"


def test_shipment_admin_is_gated_and_cannot_edit_or_delete(shop, make_staff):
    staff = make_staff(role="Order Manager")
    order = shop.direct_order(staff=staff)
    shipment = shipments.create_shipment(order, actor=staff, carrier="Post", tracking_number="RR123456789IR")
    client = admin_client(staff)
    assert status(client, "admin:shipping_shipment_changelist") == 200
    assert client.get(reverse("admin:shipping_shipment_change", args=[shipment.pk])).status_code == 200
    assert client.post(reverse("admin:shipping_shipment_change", args=[shipment.pk]), {"status": "delivered"}).status_code == 403
    root = admin_client(make_staff(superuser=True))
    assert root.post(reverse("admin:shipping_shipment_delete", args=[shipment.pk]), {"post": "yes"}).status_code == 403
    assert Shipment.objects.filter(pk=shipment.pk).exists()
    assert status(admin_client(adhoc(make_staff, "pricing_manage")), "admin:shipping_shipment_changelist") == 403


# ------------------------------------------------------------------------------------------------ currencies and rates
def test_currency_admin_cannot_add_delete_or_change_precision(make_staff):
    client = admin_client(make_staff(role="Finance Manager"))
    assert status(client, "admin:currencies_currency_add") == 403
    assert client.post(reverse("admin:currencies_currency_delete", args=["USD"]), {"post": "yes"}).status_code == 403
    usd = Currency.objects.get(code="USD")
    url = reverse("admin:currencies_currency_change", args=[usd.pk])
    page = client.get(url).content.decode()
    assert 'name="decimal_places"' not in page and 'name="base_factor"' not in page
    r = client.post(url, {"name": "US Dollar", "symbol": "$", "is_source": "on", "is_display": "on", "is_active": "on", "sort_order": usd.sort_order, "decimal_places": 9})
    assert r.status_code == 302
    usd.refresh_from_db()
    assert usd.decimal_places != 9 and usd.name == "US Dollar"


def test_currency_admin_changes_are_audited_through_the_service(make_staff):
    client = admin_client(make_staff(role="Finance Manager"))
    aed = Currency.objects.get(code="AED")
    url = reverse("admin:currencies_currency_change", args=[aed.pk])
    data = {"name": aed.name, "symbol": aed.symbol, "is_source": "on", "is_display": "on", "sort_order": aed.sort_order}  # is_active unticked
    assert client.post(url, data).status_code == 302
    assert not Currency.objects.get(code="AED").is_active
    event = AuditLog.objects.get(action="currencies.currency_deactivated")
    assert event.metadata["before"] is True and event.metadata["after"] is False


def test_accounting_currency_cannot_be_disabled_in_admin(make_staff):
    client = admin_client(make_staff(role="Finance Manager"))
    irr = Currency.objects.get(code="IRR")
    data = {"name": irr.name, "symbol": irr.symbol, "sort_order": irr.sort_order}
    r = client.post(reverse("admin:currencies_currency_change", args=[irr.pk]), data)
    assert r.status_code == 200 and "cannot be disabled" in r.content.decode()
    assert Currency.objects.get(code="IRR").is_active


def test_manual_rate_admin_requires_permission_and_validates(make_staff):
    add = reverse("admin:currencies_exchangerate_add")
    assert admin_client(make_staff(role="Finance Manager")).get(add).status_code == 403
    client = admin_client(adhoc(make_staff, "pricing_manage", "rates_manual_set"))
    assert client.get(add).status_code == 200
    bad = client.post(add, {"base": "USD", "quote": "IRR", "rate": "-4", "note": "x"})
    assert bad.status_code == 200 and not ExchangeRate.objects.exists()  # form error, not a crash
    same = client.post(add, {"base": "USD", "quote": "USD", "rate": "4", "note": "x"})
    assert same.status_code == 200 and not ExchangeRate.objects.exists()
    ok = client.post(add, {"base": "USD", "quote": "IRR", "rate": "550000", "note": "bureau quote"})
    assert ok.status_code == 302
    row = ExchangeRate.objects.get()
    assert row.is_manual and row.created_by is not None and row.rate == D("550000")
    assert AuditLog.objects.filter(action="currencies.manual_rate_set").exists()
    # history is append-only in the admin too
    assert client.post(reverse("admin:currencies_exchangerate_delete", args=[row.pk]), {"post": "yes"}).status_code == 403


# ------------------------------------------------------------------------------------------------ prices
@pytest.fixture
def priced(shop):
    return shop.v1


def test_variant_price_admin_lists_but_does_not_edit(priced, make_staff):
    finance = admin_client(make_staff(role="Finance Manager"))
    assert status(finance, "admin:catalog_variantprice_changelist") == 200
    price = VariantPrice.objects.get(variant=priced)
    assert finance.post(reverse("admin:catalog_variantprice_change", args=[price.pk]), {"final_irr": "1"}).status_code == 403
    assert admin_client(make_staff(role="Order Manager")).get(reverse("admin:catalog_variantprice_changelist")).status_code == 403


def test_set_manual_price_page_uses_the_service(priced, make_staff):
    price = VariantPrice.objects.get(variant=priced)
    url = reverse("admin:pricing_variantprice_set_manual", args=[priced.pk])
    finance = admin_client(make_staff(role="Finance Manager"))
    bad = finance.post(url, {"original_amount": "10", "original_currency": "TRY", "list_irr": "1000", "final_irr": "2000", "reason": "oops"})
    assert bad.status_code == 200 and VariantPrice.objects.get(pk=price.pk).final_irr == price.final_irr
    ok = finance.post(url, {"original_amount": "10", "original_currency": "TRY", "list_irr": "2000000", "final_irr": "1500000", "reason": "price match"})
    assert ok.status_code == 302
    assert VariantPrice.objects.get(pk=price.pk).final_irr == D("1500000")
    history = PriceHistory.objects.filter(variant=priced).order_by("-sequence").first()
    assert history.cause == "manual" and history.old_final_irr == price.final_irr
    meta = AuditLog.objects.get(action="pricing.manual_price_set").metadata
    assert meta["via"] == "django_admin" and meta["before"]["final_irr"] == str(price.final_irr)
    assert admin_client(make_staff(role="Order Manager")).get(url).status_code == 404


def test_catalog_price_inline_is_read_only(priced, make_staff):
    import re

    staff = admin_client(make_staff(role="Product Manager"))
    page = staff.get(reverse("admin:catalog_productvariant_change", args=[priced.pk])).content.decode()
    assert not re.search(r'name="[^"]*final_irr"', page)  # no editable price input
    assert str(VariantPrice.objects.get(variant=priced).final_irr) in page.replace(",", "")  # but the price is shown
