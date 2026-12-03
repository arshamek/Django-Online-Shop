"""
Staff price listing: one row per product variant, with the customer-facing price, the source price it came from, the
exchange rate that produced it and the last calculation result. READ ONLY: nothing here calculates a price, calls a
provider or changes data (calculation errors shown here were recorded by the engine when it ran).

Rows are enriched in a fixed number of queries (no per-row lookups): the latest history row and the latest *applied*
history row per variant are found with subqueries, then loaded and the exchange rates they point to are loaded in bulk.
"""

from decimal import Decimal

from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils.dateparse import parse_datetime

from apps.catalog.models import PriceOrigin, ProductTranslation, ProductVariant
from apps.common.exceptions import InvalidFilter
from apps.currencies.models import ExchangeRate

from ..models import PriceHistory, PriceOutcome

ORDERING = {"sku": "sku", "final_irr": "price__final_irr", "computed_at": "price__computed_at", "created": "created_at"}
IRT_FACTOR = Decimal(10)  # 1 IRT = 10 IRR (Toman is a display unit)


def _plain(value) -> str | None:
    return None if value is None else format(Decimal(value), "f")


def _date(value, field):
    parsed = parse_datetime(str(value))
    if parsed is None:
        raise InvalidFilter(f"Invalid {field} timestamp.")
    return parsed


def variant_queryset(p):
    """Variants matching the filters in `p` (query parameters). Invalid filters are explained, never ignored."""
    latest_history = PriceHistory.objects.filter(variant=OuterRef("pk")).order_by("-sequence")
    latest_applied = latest_history.filter(outcome=PriceOutcome.APPLIED)
    qs = ProductVariant.objects.select_related("product", "source", "price").annotate(
        last_history_id=Subquery(latest_history.values("pk")[:1]),
        last_applied_id=Subquery(latest_applied.values("pk")[:1]),
        name_fa=Subquery(ProductTranslation.objects.filter(product=OuterRef("product"), language="fa").values("name")[:1]),
        name_en=Subquery(ProductTranslation.objects.filter(product=OuterRef("product"), language="en").values("name")[:1]),
    )
    if p.get("search"):
        term = p["search"].strip()
        names = ProductTranslation.objects.filter(product=OuterRef("product"), name__icontains=term)
        qs = qs.filter(Q(sku__icontains=term) | Q(product__slug__icontains=term) | Exists(names))
    if p.get("sku"):
        qs = qs.filter(sku=p["sku"])
    if p.get("product"):
        ref = p["product"]
        try:
            import uuid

            qs = qs.filter(product__public_id=uuid.UUID(str(ref)))
        except ValueError:
            qs = qs.filter(product__slug=ref)
    if p.get("currency"):
        qs = qs.filter(price__original_currency=p["currency"].strip().upper())
    if p.get("source"):
        qs = qs.filter(source__code=p["source"])
    if p.get("origin"):
        if p["origin"] not in PriceOrigin.values:
            raise InvalidFilter(f"origin must be one of {', '.join(PriceOrigin.values)}.")
        qs = qs.filter(price__origin=p["origin"])
    if p.get("is_active") in ("1", "true", "0", "false"):
        qs = qs.filter(is_active=p["is_active"] in ("1", "true"))
    status = p.get("status")
    if status:
        if status == "priced":
            qs = qs.filter(price__isnull=False)
        elif status == "unpriced":
            qs = qs.filter(price__isnull=True)
        elif status == "blocked":  # the engine's latest attempt could not price it
            qs = qs.filter(Exists(latest_history.filter(outcome=PriceOutcome.BLOCKED).filter(pk=OuterRef("last_history_id"))))
        elif status == "manual":
            qs = qs.filter(price__origin=PriceOrigin.MANUAL)
        else:
            raise InvalidFilter("status must be priced, unpriced, blocked or manual.")
    if p.get("updated_from"):
        qs = qs.filter(price__computed_at__gte=_date(p["updated_from"], "updated_from"))
    if p.get("updated_to"):
        qs = qs.filter(price__computed_at__lte=_date(p["updated_to"], "updated_to"))
    ordering = p.get("ordering", "sku")
    key = ordering.lstrip("-")
    if key not in ORDERING:
        raise InvalidFilter(f"Unknown ordering {ordering!r}.")
    return qs.order_by(("-" if ordering.startswith("-") else "") + ORDERING[key], "id")


def _history_brief(h) -> dict | None:
    if h is None:
        return None
    return {
        "outcome": h.outcome,
        "cause": h.cause,
        "at": h.created_at,
        "rule_version": h.rule_version,
        "old_final_irr": _plain(h.old_final_irr),
        "new_final_irr": _plain(h.new_final_irr),
    }


def _blockers(h) -> list[dict]:
    return [{"code": b.get("code", ""), "message": b.get("message", "")} for b in (h.blockers or [])] if h else []


def rows(variants, *, detail: bool = False) -> list[dict]:
    """Serialise `variants` (a page of `variant_queryset`) with a fixed number of extra queries."""
    variants = list(variants)
    history_ids = {v.last_history_id for v in variants if v.last_history_id} | {
        v.last_applied_id for v in variants if v.last_applied_id
    }
    histories = {h.pk: h for h in PriceHistory.objects.filter(pk__in=history_ids).select_related("actor")}
    rate_ids = {h.rate_id for h in histories.values() if h.rate_id}
    rates = {r.pk: r for r in ExchangeRate.objects.filter(pk__in=rate_ids).select_related("source")}
    out = []
    for v in variants:
        price = getattr(v, "price", None)
        last, applied = histories.get(v.last_history_id), histories.get(v.last_applied_id)
        rate = rates.get(applied.rate_id) if applied and applied.rate_id else None
        is_manual = bool(price and price.origin == PriceOrigin.MANUAL)
        row = {
            "variant_id": str(v.public_id),
            "sku": v.sku,
            "is_active": v.is_active,
            "fulfillment_type": v.fulfillment_type,
            "product": {
                "id": str(v.product.public_id),
                "slug": v.product.slug,
                "name": v.name_fa or v.name_en or v.product.slug,
                "status": v.product.status,
            },
            "source": v.source.code,
            "price": None
            if price is None
            else {
                "base": {"amount": str(price.original_amount), "currency": price.original_currency},
                "list_irr": _plain(price.list_irr),
                "final_irr": _plain(price.final_irr),
                "final_irt": _plain(price.final_irr / IRT_FACTOR),
                "discount_percent": str(price.discount_percent),
                "origin": price.origin,
                "computed_at": price.computed_at,
            },
            "exchange_rate": None
            if rate is None
            else {
                "rate": str(rate.rate),
                "pair": f"{rate.base_id}/{rate.quote_id}",
                "source": rate.source.code,
                "rate_at": rate.rate_at,
                "is_manual": rate.is_manual,
            },
            "price_source": "manual" if is_manual else ("pricing_engine" if price else None),
            "rate_note": "Manual price: no exchange rate was applied." if is_manual else None,
            "last_calculation": _history_brief(last),
            "calculation_error": None
            if last is None or last.outcome != PriceOutcome.BLOCKED
            else {"blockers": _blockers(last), "at": last.created_at, "note": "The previous price (if any) is unchanged."},
        }
        if detail:
            row["breakdown"] = None if price is None else price.breakdown
        out.append(row)
    return out
