"""
Integration tests that only mean something on a REAL SQL Server (SQLite cannot reproduce row locking, collation or
filtered-index behaviour). Run: `pytest -m sqlserver tests/integration` with the DB_* variables pointing at a server
where the login may CREATE DATABASE. Without SQL Server these tests are SKIPPED - never reported as passed.
Status: written in Phase 12, NOT executed in the authoring environment (no SQL Server available).
"""

import threading
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.inventory.models import InventoryItem
from apps.inventory.services import stock
from apps.orders.models import Order
from tests import catalog_factories as f
from tests.phase7_helpers import make_address, make_product, new_checkout, place_order, put_in_cart, setup_shop

pytestmark = pytest.mark.sqlserver


@pytest.fixture(autouse=True)
def _require_sqlserver():
    if connection.vendor != "microsoft":
        pytest.skip(f"needs SQL Server, running on {connection.vendor!r}")


def _run_threads(target, count):
    barrier, results = threading.Barrier(count), []

    def worker(index):
        try:
            barrier.wait(timeout=10)
            results.append(target(index))
        except Exception as exc:  # noqa: BLE001 - the outcome type is the data
            results.append(exc)
        finally:
            connection.close()  # each thread owns its connection

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    return results


@pytest.mark.django_db(transaction=True)
def test_database_is_configured_for_concurrent_reads_and_writes():
    with connection.cursor() as cursor:
        cursor.execute("SELECT is_read_committed_snapshot_on FROM sys.databases WHERE name = DB_NAME()")
        assert cursor.fetchone()[0] == 1, "READ_COMMITTED_SNAPSHOT must be ON (docs/setup/DATABASE.md)"


@pytest.mark.django_db(transaction=True)
def test_persian_text_zwnj_and_case_insensitive_collation_round_trip():
    brand = f.brand("Acme", slug="acme")
    product = f.product("fa-roundtrip", names={"fa": "پالتو‌ی پشمی ۱۲۳ ي ك"}, brand_obj=brand)
    product.refresh_from_db()
    assert product.translations.get(language="fa").name == "پالتو‌ی پشمی ۱۲۳ ي ك"  # incl. ZWNJ and Arabic yeh/kaf
    assert type(product).objects.filter(slug="FA-ROUNDTRIP").exists()  # CI collation, as the code assumes


@pytest.mark.django_db(transaction=True)
def test_email_is_unique_only_when_present(make_user):
    make_user(email=None, phone="+989121110001")
    make_user(email=None, phone="+989121110002")  # several accounts without e-mail are allowed (filtered index)
    make_user(email="dup@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_user(email="dup@example.com")


@pytest.mark.django_db(transaction=True)
def test_concurrent_buyers_cannot_oversell_the_last_units():
    _, (variant,) = make_product({"fulfillment": "DIRECT_INVENTORY", "stock": 3})

    def buy(index):
        with transaction.atomic():
            stock.reserve(
                [(variant, 1)], holder_type="order", holder_id=f"race-{index}", expires_at=timezone.now() + timedelta(minutes=5)
            )
        return "reserved"

    results = _run_threads(buy, 10)
    reserved = results.count("reserved")
    item = InventoryItem.objects.get(variant=variant)
    assert reserved <= 3, f"OVERSOLD: {reserved} reservations for 3 units"
    assert item.reserved == reserved and item.sellable == 3 - reserved
    assert reserved >= 1, results  # a total failure would mean deadlocks everywhere, which is a finding too


@pytest.mark.django_db(transaction=True)
def test_a_webhook_delivered_twice_at_once_captures_exactly_once(make_user, login):
    from rest_framework.test import APIClient

    from apps.payments.models import Payment
    from tests.phase7_helpers import webhook

    setup_shop()
    user = make_user()
    client = login(user)
    _, (variant,) = make_product({})
    put_in_cart(client, variant)
    placed = place_order(client, new_checkout(client, make_address(user)), key="race-hook").json()
    payment = Payment.objects.get(public_id=placed["payment"]["id"])

    def deliver(_):
        return webhook(APIClient(), payment, event_id="evt-race").status_code  # same event id: a provider retry

    statuses = _run_threads(deliver, 2)
    assert 200 in statuses, statuses  # a deadlock victim may 5xx (the provider retries); at least one must succeed
    order = Order.objects.get(public_id=placed["orders"][0]["id"])
    assert order.status == "PAID"
    assert order.history.filter(to_status="PAID").count() == 1  # never paid twice
    assert Payment.objects.get(pk=payment.pk).status == "captured"


@pytest.mark.django_db(transaction=True)
def test_all_migrated_filtered_unique_indexes_have_supported_predicates():
    """Ensure the filtered indexes use SQL Server-compatible positive filters."""
    expected = {
        "cart_guest_token_uniq",
        "variant_product_signature_uniq",
        "importjob_idem_uniq",
        "invmove_idempotent_ref",
        "payment_provider_ref_uniq",
        "paytx_event_uniq",
        "shipevent_external_uniq",
    }
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT name, filter_definition
            FROM sys.indexes
            WHERE is_unique = 1 AND has_filter = 1
            """
        )
        indexes = {name: definition for name, definition in cursor.fetchall()}

    missing = expected - indexes.keys()
    assert not missing, f"Missing filtered unique indexes: {sorted(missing)}"
    for name in expected:
        definition = (indexes[name] or "").upper()
        # IS NOT NULL is supported by SQL Server; negative predicates and OR are not.
        predicate = definition.replace("IS NOT NULL", "")
        assert " NOT " not in predicate and " OR " not in predicate, (name, definition)
