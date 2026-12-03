"""
Manual prices. A manual price is a staff decision that replaces the engine's price for one variant until someone
reprices it with `force`. It must never be a silent overwrite, so every change:

* is validated (positive whole-rial IRR amounts, final <= list, known active source currency, a written reason),
* is serialised on the variant row, like the engine does,
* appends a `PriceHistory` row (cause `manual`, previous and new price, who, why) and
* writes ONE audit row with the previous and the new value (done by the caller's transaction, see `set_manual_price`).

Money is `Decimal` end to end; nothing here converts currencies or reads today's exchange rate. Orders keep their own
immutable price snapshots, so changing a variant's price never rewrites an order.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.catalog.models import PriceOrigin, ProductVariant, VariantPrice
from apps.common.exceptions import BusinessRuleViolation, Conflict
from apps.currencies.models import Currency

from ..models import PriceCause, PriceOutcome
from .repricing import _history

PERMISSION = "accounts.pricing_manage"
MAX_IRR = Decimal(10) ** 15


def snapshot(price: VariantPrice | None) -> dict | None:
    if price is None:
        return None
    return {
        "original_amount": str(price.original_amount),
        "original_currency": price.original_currency,
        "list_irr": str(price.list_irr),
        "final_irr": str(price.final_irr),
        "discount_percent": str(price.discount_percent),
        "origin": price.origin,
    }


def _whole_irr(value, field: str) -> Decimal:
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise BusinessRuleViolation(f"{field} is not a number.", code="invalid_price") from None
    if not number.is_finite() or number < 1:
        raise BusinessRuleViolation(f"{field} must be at least 1 rial.", code="invalid_price")
    if number != number.to_integral_value():
        raise BusinessRuleViolation(f"{field} must be a whole number of rials (no fraction).", code="invalid_price")
    if number >= MAX_IRR:
        raise BusinessRuleViolation(f"{field} is implausibly large.", code="invalid_price")
    return number.to_integral_value()


def validate_manual_price(*, original_amount, original_currency, list_irr, final_irr, reason) -> dict:
    """All rules for a manual price, without side effects. Returns the cleaned values (Decimal)."""
    if not reason or not str(reason).strip():
        raise BusinessRuleViolation("A reason is required for a manual price.", code="reason_required")
    try:
        amount = Decimal(str(original_amount).strip())
    except InvalidOperation:
        raise BusinessRuleViolation("original_amount is not a number.", code="invalid_price") from None
    if not amount.is_finite() or amount < 0:
        raise BusinessRuleViolation("original_amount cannot be negative.", code="invalid_price")
    if amount != amount.quantize(Decimal("0.01")):
        raise BusinessRuleViolation("original_amount allows at most 2 decimal places.", code="invalid_price")
    if amount >= Decimal(10) ** 12:
        raise BusinessRuleViolation("original_amount is implausibly large.", code="invalid_price")
    code = str(original_currency or "").strip().upper()
    if not Currency.objects.filter(code=code, is_active=True).exists():
        raise BusinessRuleViolation(f"{code or 'The currency'} is not an active currency.", code="invalid_currency")
    list_value, final_value = _whole_irr(list_irr, "list_irr"), _whole_irr(final_irr, "final_irr")
    if final_value > list_value:
        raise BusinessRuleViolation("The final price cannot be higher than the list price.", code="invalid_price")
    discount = ((list_value - final_value) / list_value * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "original_amount": amount.quantize(Decimal("0.01")),
        "original_currency": code,
        "list_irr": list_value,
        "final_irr": final_value,
        "discount_percent": discount,
        "reason": str(reason).strip()[:300],
    }


def record_manual_change(variant, before: dict | None, price: VariantPrice, *, actor, reason: str, via: str):
    """Append the PriceHistory row for a manual change (also used by the catalogue editor, which writes the price)."""
    # Serialise on the variant row, as the engine does, so two writers cannot take the same history sequence.
    ProductVariant.objects.select_for_update().filter(pk=variant.pk).values("pk").first()
    return _history(
        variant,
        PriceOutcome.APPLIED,
        PriceCause.MANUAL,
        actor,
        timezone.now(),
        None,
        None,
        [],
        {
            "manual": True,
            "via": via,
            "reason": reason,
            "original_amount": str(price.original_amount),
            "original_currency": price.original_currency,
        },
        None if before is None else Decimal(before["final_irr"]),
        price.final_irr,
        None if before is None else Decimal(before["list_irr"]),
        price.list_irr,
    )


def set_manual_price(
    variant: ProductVariant,
    *,
    original_amount,
    original_currency,
    list_irr,
    final_irr,
    reason,
    actor,
    request=None,
    via: str = "api",
) -> dict:
    """Set a manual price. Returns {before, after, history_id, unchanged}. See module docstring."""
    if actor is None or not actor.has_perm(PERMISSION):
        raise PermissionDenied("You do not have permission to change prices.", "permission_denied")
    clean = validate_manual_price(
        original_amount=original_amount,
        original_currency=original_currency,
        list_irr=list_irr,
        final_irr=final_irr,
        reason=reason,
    )
    for attempt in range(3):
        try:
            with transaction.atomic():
                locked = ProductVariant.objects.select_for_update().get(pk=variant.pk)
                existing = VariantPrice.objects.select_for_update().filter(variant=locked).first()
                before = snapshot(existing)
                wanted = (
                    clean["original_amount"],
                    clean["original_currency"],
                    clean["list_irr"],
                    clean["final_irr"],
                    PriceOrigin.MANUAL,
                )
                if existing is not None and (
                    existing.original_amount,
                    existing.original_currency,
                    existing.list_irr,
                    existing.final_irr,
                    existing.origin,
                ) == wanted:
                    return {"before": before, "after": before, "history_id": None, "unchanged": True}
                price, _ = VariantPrice.objects.update_or_create(
                    variant=locked,
                    defaults={
                        "original_amount": clean["original_amount"],
                        "original_currency": clean["original_currency"],
                        "list_irr": clean["list_irr"],
                        "final_irr": clean["final_irr"],
                        "discount_percent": clean["discount_percent"],
                        "origin": PriceOrigin.MANUAL,
                        "breakdown": None,
                        "computed_at": timezone.now(),
                    },
                )
                history = record_manual_change(locked, before, price, actor=actor, reason=clean["reason"], via=via)
                after = snapshot(price)
                audit.record(
                    "pricing.manual_price_set",
                    request=request,
                    actor=actor,
                    target=locked,
                    sku=locked.sku,
                    reason=clean["reason"],
                    via=via,
                    before=before,
                    after=after,
                    history_id=history.pk,
                )
                return {"before": before, "after": after, "history_id": history.pk, "unchanged": False}
        except IntegrityError:  # another writer took the same history sequence: re-read and try again
            if attempt == 2:
                raise Conflict("The price was changed by another process; try again.", code="price_update_conflict") from None
    raise AssertionError("unreachable")
