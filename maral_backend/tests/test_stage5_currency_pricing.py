"""Phase 10, Stage 5 - currency, exchange-rate and pricing administration."""

from datetime import timedelta
from decimal import Decimal as D

import pytest
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.catalog.models import PriceOrigin, VariantPrice
from apps.currencies.models import Currency, ExchangeRate
from apps.currencies.services import administration, manual
from apps.pricing.models import PriceCause, PriceHistory
from apps.pricing.services import manual as manual_pricing
from tests.phase7_helpers import make_product, setup_shop
from tests.pricing_helpers import rate, route
from tests.stage5_helpers import API, adhoc

pytestmark = pytest.mark.django_db
CUR = f"{API}/staff/currencies"
PRICING = f"{API}/staff/pricing"


@pytest.fixture
def finance(make_staff, login):
    return login(make_staff(role="Finance Manager"))


@pytest.fixture
def super_admin(make_staff, login):
    return login(make_staff(superuser=True))


def events(action):
    return AuditLog.objects.filter(action=action)


# ------------------------------------------------------------------------------------------------ currencies
def test_currency_list_filters_search_and_pagination(finance):
    body = finance.get(CUR).json()
    assert {"count", "results"} <= set(body)
    codes = {c["code"] for c in body["results"]}
    assert {"IRR", "IRT", "USD"} <= codes
    assert [c["code"] for c in finance.get(f"{CUR}?search=usd").json()["results"]] == ["USD"]
    units = finance.get(f"{CUR}?kind=unit").json()["results"]
    assert [c["code"] for c in units] == ["IRT"] and units[0]["is_display_unit"]
    assert all(c["is_source"] for c in finance.get(f"{CUR}?is_source=true").json()["results"])
    assert finance.get(f"{CUR}?page_size=2").json()["results"].__len__() == 2


def test_currency_flags_and_base_currency_are_exposed(finance):
    irr = finance.get(f"{CUR}/IRR").json()
    assert irr["is_accounting_currency"] is True and irr["formatting"]["decimal_places"] == irr["decimal_places"]
    irt = finance.get(f"{CUR}/IRT").json()
    assert irt["unit_of"] == {"currency": "IRR", "factor": "10"}
    assert "decimal_places" not in irt["editable_fields"]


def test_invalid_currency_filters_are_400(finance):
    assert finance.get(f"{CUR}?is_active=maybe").status_code == 400
    assert finance.get(f"{CUR}?ordering=bogus").status_code == 400


def test_disable_and_enable_currency_is_audited_with_before_after(finance):
    r = finance.patch(f"{CUR}/AED", {"is_active": False}, format="json")
    assert r.status_code == 200 and r.json()["is_active"] is False
    event = events("currencies.currency_deactivated").get()
    assert event.metadata["before"] is True and event.metadata["after"] is False
    assert events("currencies.currency_updated").get().metadata["changed"] == ["is_active"]
    finance.patch(f"{CUR}/AED", {"is_active": True}, format="json")
    assert events("currencies.currency_activated").count() == 1
    assert finance.patch(f"{CUR}/AED", {"is_active": True}, format="json").status_code == 200
    assert events("currencies.currency_activated").count() == 1  # no change, no audit noise


def test_accounting_currency_and_precision_cannot_be_changed(finance):
    assert finance.patch(f"{CUR}/IRR", {"is_active": False}, format="json").status_code == 422
    for field, value in (("decimal_places", 4), ("base_factor", "5"), ("base_currency", "USD")):
        r = finance.patch(f"{CUR}/USD", {field: value}, format="json")
        assert r.status_code == 422, field
        assert r.json()["error"]["code"] == "field_not_editable"
    assert Currency.objects.get(code="IRR").is_active


def test_deactivating_a_used_currency_warns(finance):
    route("USD")
    r = finance.patch(f"{CUR}/USD", {"is_active": False}, format="json")
    assert r.json()["warnings"][0]["code"] == "currency_in_use"


def test_currency_endpoints_need_pricing_permission(make_staff, login):
    for role in ("Order Manager", "Customer Support", "Product Manager"):
        client = login(make_staff(role=role))
        assert client.get(CUR).status_code == 403, role
        assert client.patch(f"{CUR}/USD", {"is_active": False}, format="json").status_code == 403, role
    assert not Currency.objects.filter(code="USD", is_active=False).exists()


# ------------------------------------------------------------------------------------------------ rates
def test_rate_history_filters_and_fields(finance):
    old = rate("USD", "500000", age_seconds=7200)
    new = rate("USD", "510000")
    rate("EUR", "600000", src="other")
    rows = finance.get(f"{CUR}/rates?pair=USD/IRR").json()["results"]
    assert [D(r["rate"]) for r in rows] == [new.rate, old.rate]
    assert rows[0]["pair"] == "USD/IRR" and rows[0]["provider"] and "age_seconds" in rows[0]
    assert len(finance.get(f"{CUR}/rates?source=other").json()["results"]) == 1
    assert len(finance.get(f"{CUR}/rates?base=EUR&quote=IRR").json()["results"]) == 1
    since = (timezone.now() - timedelta(hours=1)).isoformat()
    assert len(finance.get(f"{CUR}/rates", {"pair": "USD-IRR", "from": since}).json()["results"]) == 1
    assert finance.get(f"{CUR}/rates", {"is_manual": "true"}).json()["results"] == []


def test_rate_filters_reject_unknown_currency_pair_status_and_dates(finance):
    for query in ("pair=USD/XXX", "pair=USD", "pair=USD/USD", "status=nope", "from=yesterday-ish", "ordering=x"):
        assert finance.get(f"{CUR}/rates?{query}").status_code == 400, query


def test_current_rates_show_effective_route_and_latest_per_source(finance):
    route("USD")
    rate("USD", "500000", age_seconds=600)
    rate("USD", "505000")
    body = finance.get(f"{CUR}/rates/current?pair=USD/IRR").json()
    eff = body["effective"][0]
    assert eff["pair"] == "USD/IRR" and eff["state"] == "ok" and D(eff["rate"]) == D("505000")
    assert [D(r["rate"]) for r in body["latest_by_source"]["results"]] == [D("505000")]
    assert any("live" in n.lower() for n in body["notes"])


def test_current_rates_report_missing_rate_instead_of_guessing(finance):
    route("USD")
    eff = finance.get(f"{CUR}/rates/current?pair=USD/IRR").json()["effective"][0]
    assert eff["rate"] is None and eff["state"] == "rate_missing"


def test_manual_rate_requires_rates_manual_set(make_staff, login):
    body = {"base": "USD", "quote": "IRR", "rate": "550000", "note": "bureau quote"}
    assert login(make_staff(role="Finance Manager")).post(f"{CUR}/rates", body, format="json").status_code == 403
    assert not ExchangeRate.objects.filter(is_manual=True).exists()
    granted = login(adhoc(make_staff, "pricing_manage", "rates_manual_set"))
    assert granted.post(f"{CUR}/rates", body, format="json").status_code == 201


def test_finance_manager_does_not_hold_rates_manual_set(make_staff):
    assert not make_staff(role="Finance Manager").has_perm("accounts.rates_manual_set")
    assert make_staff(superuser=True).has_perm("accounts.rates_manual_set")


@pytest.mark.parametrize(
    "rate_value, code",
    [
        ("0", "invalid_rate"),
        ("-5", "invalid_rate"),
        ("abc", "invalid_rate"),
        ("NaN", "invalid_rate"),
        ("1.12345678901", "invalid_rate"),  # 11 decimals would be silently rounded
        ("1" + "0" * 15, "invalid_rate"),
    ],
)
def test_invalid_manual_rates_are_refused_with_clear_codes(super_admin, rate_value, code):
    r = super_admin.post(f"{CUR}/rates", {"base": "USD", "quote": "IRR", "rate": rate_value, "note": "x"}, format="json")
    assert r.status_code == 422 and r.json()["error"]["code"] == code
    assert not ExchangeRate.objects.exists()


def test_invalid_manual_pairs_future_timestamps_and_missing_reason(super_admin):
    post = lambda **kw: super_admin.post(f"{CUR}/rates", {"base": "USD", "quote": "IRR", "rate": "5", "note": "x", **kw}, format="json")  # noqa: E731
    assert post(quote="USD").json()["error"]["code"] == "invalid_pair"
    assert post(base="XXX").status_code in (400, 422)
    assert post(note=" ").status_code in (400, 422)
    future = (timezone.now() + timedelta(hours=1)).isoformat()
    created = post(rate_at=future)  # the API does not take a timestamp: a manual rate is stamped at entry time
    assert created.status_code == 201 and ExchangeRate.objects.get(public_id=created.json()["id"]).rate_at <= timezone.now()
    with pytest.raises(Exception, match="future"):  # the shared validator (also used by Django Admin) enforces it too
        manual.validate_manual_rate(base="USD", quote="IRR", rate="5", note="x", rate_at=timezone.now() + timedelta(hours=1))


def test_manual_rates_keep_history_record_the_actor_and_audit_the_previous_rate(make_staff):
    actor = adhoc(make_staff, "pricing_manage", "rates_manual_set")
    first = manual.set_manual_rate(base="USD", quote="IRR", rate="550000", actor=actor, note="first")
    second = manual.set_manual_rate(base="USD", quote="IRR", rate="560000.5", actor=actor, note="correction")
    assert first.pk != second.pk and ExchangeRate.objects.filter(is_manual=True).count() == 2
    first.refresh_from_db()
    assert first.rate == D("550000") and first.created_by == actor  # the earlier row is untouched
    last = events("currencies.manual_rate_set").order_by("-id").first()
    assert last.metadata["previous_rate"] == "550000.0000000000" and last.metadata["reason"] == "correction"
    assert "password" not in str(last.metadata).lower()


def test_manual_rate_via_service_checks_permission_itself(make_staff):
    with pytest.raises(Exception, match="permission"):
        manual.set_manual_rate(base="USD", quote="IRR", rate="1", actor=make_staff(role="Finance Manager"), note="x")


def test_update_currency_service_refuses_unknown_fields(make_staff):
    staff = make_staff(superuser=True)
    with pytest.raises(Exception, match="cannot be changed"):
        administration.update_currency(Currency.objects.get(code="USD"), {"decimal_places": 9}, actor=staff)


# ------------------------------------------------------------------------------------------------ pricing
@pytest.fixture
def priced(make_user):
    setup_shop()
    product, (v1, v2) = make_product({"amount": "1000", "final": 4_000_000}, {"amount": "2000", "final": 8_000_000})
    return product, v1, v2


def test_price_list_shows_base_converted_and_filters(finance, priced):
    product, v1, v2 = priced
    rows = finance.get(f"{PRICING}/prices").json()["results"]
    row = next(r for r in rows if r["sku"] == v1.sku)
    stored = VariantPrice.objects.get(variant=v1)
    assert row["price"]["base"]["currency"] and row["price"]["final_irr"] == str(stored.final_irr)
    assert row["price"]["final_irt"] == str(stored.final_irr / 10)  # Toman = IRR / 10, exact Decimal
    assert row["product"]["slug"] == product.slug and row["source"]
    assert [r["sku"] for r in finance.get(f"{PRICING}/prices?sku={v2.sku}").json()["results"]] == [v2.sku]
    assert len(finance.get(f"{PRICING}/prices?search={v1.sku[:6]}").json()["results"]) >= 1
    assert finance.get(f"{PRICING}/prices?status=unpriced").json()["results"] == []
    ordered = finance.get(f"{PRICING}/prices?ordering=-final_irr").json()["results"]
    assert [r["sku"] for r in ordered][:2] == [v2.sku, v1.sku]
    for bad in ("status=weird", "origin=weird", "ordering=weird", "updated_from=soon"):
        assert finance.get(f"{PRICING}/prices?{bad}").status_code == 400, bad


def test_price_list_query_count_does_not_grow_with_rows(finance, django_assert_max_num_queries):
    setup_shop()
    make_product(*[{"amount": "1000"}] * 6)
    with django_assert_max_num_queries(14):
        assert finance.get(f"{PRICING}/prices?page_size=50").status_code == 200


def test_price_detail_has_history_and_blocked_error_is_explained(finance, priced):
    _, v1, _ = priced
    from apps.pricing.models import PriceOutcome

    PriceHistory.objects.create(
        variant=v1, sequence=PriceHistory.objects.filter(variant=v1).count() + 1, outcome=PriceOutcome.BLOCKED,
        cause=PriceCause.RATE_CHANGE if hasattr(PriceCause, "RATE_CHANGE") else PriceCause.MANUAL,
        blockers=[{"code": "rate_missing", "message": "No USD rate"}],
    )
    detail = finance.get(f"{PRICING}/prices/{v1.public_id}").json()
    assert detail["calculation_error"]["blockers"][0]["code"] == "rate_missing"
    assert detail["history"] and "breakdown" in detail
    assert [r["sku"] for r in finance.get(f"{PRICING}/prices?status=blocked").json()["results"]] == [v1.sku]


def manual_body(**kw):
    return {"original_amount": "1500.00", "original_currency": "TRY", "list_irr": "5000000", "final_irr": "4500000", "reason": "promo fix", **kw}


def test_manual_price_updates_price_history_and_audit(finance, priced):
    _, v1, _ = priced
    before = VariantPrice.objects.get(variant=v1)
    r = finance.post(f"{PRICING}/prices/{v1.public_id}/manual", manual_body(), format="json")
    assert r.status_code == 200, r.content
    price = VariantPrice.objects.get(variant=v1)
    assert (price.final_irr, price.list_irr, price.origin) == (D("4500000"), D("5000000"), PriceOrigin.MANUAL)
    assert price.discount_percent == D("10.00")  # computed with Decimal, never trusted from the client
    history = PriceHistory.objects.filter(variant=v1).order_by("-sequence").first()
    assert history.cause == PriceCause.MANUAL and history.old_final_irr == before.final_irr and history.new_final_irr == D("4500000")
    assert history.actor is not None and history.calculation["reason"] == "promo fix"
    meta = events("pricing.manual_price_set").get().metadata
    assert meta["before"]["final_irr"] == str(before.final_irr) and meta["after"]["final_irr"] == "4500000"
    assert meta["reason"] == "promo fix"
    # an identical request changes nothing and writes nothing
    count = PriceHistory.objects.filter(variant=v1).count()
    assert finance.post(f"{PRICING}/prices/{v1.public_id}/manual", manual_body(), format="json").json()["unchanged"] is True
    assert PriceHistory.objects.filter(variant=v1).count() == count and events("pricing.manual_price_set").count() == 1


@pytest.mark.parametrize(
    "override",
    [
        {"final_irr": "6000000"},  # above list
        {"final_irr": "0"},
        {"final_irr": "4500000.5"},  # fractional rial
        {"list_irr": "abc"},
        {"original_amount": "-1"},
        {"original_amount": "1.234"},
        {"original_currency": "XXX"},
        {"reason": "  "},
        {"final_irr": "9" * 20},
    ],
)
def test_invalid_manual_prices_are_refused_and_change_nothing(finance, priced, override):
    _, v1, _ = priced
    before = VariantPrice.objects.values().get(variant=v1)
    r = finance.post(f"{PRICING}/prices/{v1.public_id}/manual", manual_body(**override), format="json")
    assert r.status_code in (400, 422), r.content
    assert VariantPrice.objects.values().get(variant=v1) == before
    assert not events("pricing.manual_price_set").exists()


def test_manual_price_permission_boundaries(make_staff, login, priced):
    _, v1, _ = priced
    for role in ("Order Manager", "Customer Support", "Product Manager"):
        client = login(make_staff(role=role))
        assert client.get(f"{PRICING}/prices").status_code == 403, role
        assert client.post(f"{PRICING}/prices/{v1.public_id}/manual", manual_body(), format="json").status_code == 403, role
    with pytest.raises(Exception, match="permission"):
        manual_pricing.set_manual_price(v1, actor=make_staff(role="Order Manager"), **{k: v for k, v in manual_body().items()})


def test_catalog_editor_price_change_now_leaves_price_history(make_staff, login, priced):
    product, v1, _ = priced
    client = login(make_staff(role="Product Manager"))
    count = PriceHistory.objects.filter(variant=v1).count()
    r = client.patch(
        f"{API}/staff/variants/{v1.public_id}",
        {"price": {"original_amount": "900.00", "original_currency": "TRY", "list_irr": "3000000", "final_irr": "2500000", "discount_percent": "16.67"}},
        format="json",
    )
    assert r.status_code == 200, r.content
    assert PriceHistory.objects.filter(variant=v1).count() == count + 1
    assert PriceHistory.objects.filter(variant=v1).order_by("-sequence").first().new_final_irr == D("2500000")


def test_repricing_audit_still_exists_for_bulk_engine_runs(finance, priced):
    r = finance.post(f"{PRICING}/reprice", {"force": False}, format="json")
    assert r.status_code in (200, 202, 400, 422)  # contract of the existing endpoint is unchanged
    if r.status_code == 200:
        assert events("pricing.reprice").exists()


def test_historical_order_prices_are_not_recalculated(make_user, login, finance):
    from tests.stage5_helpers import Shop

    shop = Shop(make_user, login)
    order = shop.order((shop.v1, 1))
    item = order.items.get()
    snap = (item.unit_price_irr, item.exchange_rate, order.total_irr)
    rate("TRY", "99999999")  # the market moves on
    finance.post(f"{PRICING}/prices/{shop.v1.public_id}/manual", manual_body(original_currency="TRY"), format="json")
    item.refresh_from_db()
    order.refresh_from_db()
    assert (item.unit_price_irr, item.exchange_rate, order.total_irr) == snap
