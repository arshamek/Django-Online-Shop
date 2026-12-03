"""Shared helpers for the Phase 10 Stage 5 tests (synthetic data only)."""

from django.contrib.auth.models import Group, Permission

from apps.orders.models import Order
from tests.phase7_helpers import make_address, make_product, new_checkout, pay, place_order, put_in_cart, setup_shop

API = "/api/v1"


def adhoc(make_staff, *codenames):
    """A staff user holding exactly these accounts.* permissions."""
    group = Group.objects.create(name=f"adhoc5-{'-'.join(codenames)}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


class Shop:
    """Places real orders (cart -> checkout -> order -> signed payment webhook) so snapshots are genuine."""

    def __init__(self, make_user, login):
        setup_shop()
        self.make_user, self.login = make_user, login
        self.p1, (self.v1,) = make_product({"amount": "1000"})
        self.p2, (self.v2,) = make_product({"amount": "2500"})
        self.n = 0

    def order(self, *lines, pay_now=True):
        buyer = self.make_user()
        client = self.login(buyer)
        for variant, qty in lines:
            put_in_cart(client, variant, qty)
        self.n += 1
        response = place_order(client, new_checkout(client, make_address(buyer)), key=f"s5-{self.n}")
        assert response.status_code == 201, response.content
        if pay_now:
            pay(response.json())
        return Order.objects.get(public_id=response.json()["orders"][0]["id"])

    def direct_order(self, staff=None, pay_now=True):
        """A paid DIRECT_INVENTORY order (it reaches READY_TO_SHIP, so it can get a shipment)."""
        _, (variant,) = make_product({"fulfillment": "DIRECT_INVENTORY", "stock": 5})
        buyer = self.make_user()
        client = self.login(buyer)
        put_in_cart(client, variant, 1)
        self.n += 1
        response = place_order(client, new_checkout(client, make_address(buyer)), key=f"s5d-{self.n}")
        assert response.status_code == 201, response.content
        if pay_now:
            pay(response.json())
        order = Order.objects.get(public_id=response.json()["orders"][0]["id"])
        if staff is not None:  # READY_TO_SHIP, so it can receive a shipment
            from tests.phase8_helpers import to_ready_to_ship

            order = to_ready_to_ship(order, staff)
        return order


def set_mode(order, mode):
    """Put the payments of an order's checkout into a provider mode ("live", "sandbox", ...), as a live provider would."""
    from apps.payments.models import Payment

    Payment.objects.filter(checkout_id=order.checkout_id).update(provider_mode=mode)
