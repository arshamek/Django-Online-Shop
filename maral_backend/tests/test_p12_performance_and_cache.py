"""
Phase 12 performance guards and cache-isolation checks.

Query budgets are expressed as GROWTH ("N items cost the same queries as 1 item"), not as absolute numbers, so they
catch N+1 regressions without being tuned to one database. They do NOT measure latency: see scripts/perf/ and
docs/testing/TEST_REPORT.md for what was (not) measured.
Status: written in Phase 12, NOT executed in the authoring environment.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.catalog import cache
from tests import catalog_factories as f
from tests.phase7_helpers import API, make_address, make_product, new_checkout, pay, place_order, put_in_cart, setup_shop

pytestmark = pytest.mark.django_db
SLACK = 1  # tolerate one incidental query (e.g. a savepoint), never one per row


@pytest.fixture
def shop():
    setup_shop()


def count_queries(client, path):
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(f"{API}{path}")
    assert response.status_code == 200, response.content
    return len(ctx)


# ======================================================================================== query budgets (N+1)
def test_cart_read_does_not_query_per_line(shop, make_user, login):
    client = login(make_user())
    _, variants = make_product(*[{"size": s, "color": "red"} for s in ("xs", "s", "m", "l", "xl")])
    put_in_cart(client, variants[0])
    few = count_queries(client, "/cart")
    for variant in variants[1:]:
        put_in_cart(client, variant)
    many = count_queries(client, "/cart")
    assert many <= few + SLACK, f"N+1 in cart: {few} queries for 1 line, {many} for 5"


def _place(client, user, address, key):
    _, (variant,) = make_product({})
    put_in_cart(client, variant)
    response = place_order(client, new_checkout(client, address), key=key)
    assert response.status_code == 201, response.content
    pay(response.json())
    return response.json()["orders"][0]["id"]


def test_order_list_does_not_query_per_order(shop, make_user, login):
    user = make_user()
    client, address = login(user), make_address(user)
    _place(client, user, address, "perf-1")
    few = count_queries(client, "/orders")
    for n in range(2, 5):
        _place(client, user, address, f"perf-{n}")
    many = count_queries(client, "/orders")
    assert many <= few + SLACK, f"N+1 in order list: {few} queries for 1 order, {many} for 4"


def test_order_detail_does_not_query_per_item(shop, make_user, login):
    user = make_user()
    client, address = login(user), make_address(user)
    _, small = make_product({})
    _, big = make_product(*[{"size": s, "color": "red"} for s in ("xs", "s", "m", "l", "xl")])
    put_in_cart(client, small[0])
    one = place_order(client, new_checkout(client, address), key="d-1").json()["orders"][0]["id"]
    for variant in big:
        put_in_cart(client, variant)
    five = place_order(client, new_checkout(client, address), key="d-2").json()["orders"][0]["id"]
    few, many = count_queries(client, f"/orders/{one}"), count_queries(client, f"/orders/{five}")
    assert many <= few + SLACK, f"N+1 in order detail: {few} queries for 1 item, {many} for 5"


def test_staff_order_list_does_not_query_per_order(shop, make_user, make_staff, login):
    user = make_user()
    customer, address = login(user), make_address(user)
    staff = login(make_staff(role="Order Manager"))
    _place(customer, user, address, "s-1")
    few = count_queries(staff, "/staff/orders")
    for n in range(2, 5):
        _place(customer, user, address, f"s-{n}")
    many = count_queries(staff, "/staff/orders")
    assert many <= few + SLACK, f"N+1 in staff order list: {few} vs {many}"


# ======================================================================================== cache isolation
def test_public_catalogue_is_identical_for_anonymous_and_every_signed_in_user(demo_catalog, make_user, login):
    """The shared catalogue cache must never contain who is asking: wishlist state, names, anything personal."""
    user_a, user_b = make_user(), make_user()
    a, b, anon = login(user_a), login(user_b), APIClient()
    first = anon.get(f"{API}/products").json()["results"][0]
    a.put(f"{API}/wishlist/items/{first['id']}")  # A has a personal state about this very product

    cache.bump_version()
    payloads = [client.get(f"{API}/products").json() for client in (a, anon, b)]
    assert payloads[0] == payloads[1] == payloads[2]
    assert '"in_wishlist": true' not in json_text(payloads[0]).lower()  # A's personal state never reaches the shared entry
    detail = [client.get(f"{API}/products/{first['slug']}").json() for client in (a, anon, b)]
    assert detail[0] == detail[1] == detail[2]


def json_text(value):
    import json

    return json.dumps(value, ensure_ascii=False)


def test_currency_and_language_never_bleed_between_cache_entries(db):
    product = f.product(
        "cache-iso", names={"fa": "پالتو", "en": "Coat"}, variants=[{"size": "m", "color": "red", "final": 1_000_000}]
    )
    anon = APIClient()
    toman = anon.get(f"{API}/products/{product.slug}", {"currency": "IRT"}).json()
    rial = anon.get(f"{API}/products/{product.slug}", {"currency": "IRR"}).json()
    again = anon.get(f"{API}/products/{product.slug}", {"currency": "IRT"}).json()
    assert toman["price"]["final"]["amount"] == "1000000" and rial["price"]["final"]["amount"] == "10000000"
    assert again == toman  # a cache hit for IRT after an IRR request still answers IRT
    fa = anon.get(f"{API}/products/{product.slug}", HTTP_ACCEPT_LANGUAGE="fa").json()["name"]
    en = anon.get(f"{API}/products/{product.slug}", HTTP_ACCEPT_LANGUAGE="en").json()["name"]
    assert (fa, en) == ("پالتو", "Coat")


def test_shared_caches_are_told_what_the_response_varies_on(demo_catalog):
    response = APIClient().get(f"{API}/products")
    assert "Accept-Language" in response["Vary"] and "Accept-Currency" in response["Vary"]
    assert response["Cache-Control"].startswith("public") and response["ETag"]
    revalidated = APIClient().get(f"{API}/products", HTTP_IF_NONE_MATCH=response["ETag"])
    assert revalidated.status_code == 304 and revalidated.content == b""


def test_account_data_is_never_stored_by_shared_caches(shop, make_user, login):
    client = login(make_user())
    assert client.get(f"{API}/me").status_code == 200  # guard: the sweep below is not vacuous
    for path in ("/cart", "/orders", "/wishlist", "/me", "/me/addresses"):
        response = client.get(f"{API}{path}")  # whatever the status, an account response must not be storable
        assert "no-store" in response["Cache-Control"] and "Cookie" in response["Vary"], (path, response.status_code)


def test_a_catalogue_write_invalidates_the_shared_cache_immediately(demo_catalog):
    anon = APIClient()
    before = anon.get(f"{API}/products").json()["count"]
    f.product("brand-new-cache-probe", names={"fa": "محصول تازه"}, variants=[{"size": "m", "color": "red"}])
    after = anon.get(f"{API}/products").json()["count"]  # signals bump the cache version on commit
    assert after == before + 1
