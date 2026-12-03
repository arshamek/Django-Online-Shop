"""
Staff-side currency administration. ONE implementation, called by the staff API and by Django Admin.

What may change
---------------
Only presentation / availability flags: `name`, `symbol`, `is_source`, `is_display`, `is_active`, `sort_order`.
`decimal_places`, `base_currency` and `base_factor` (precision, IRT -> IRR relation) are configuration that historical
prices and rate maths depend on; the project's base (accounting) currency is IRR. They are NOT editable here, and the
accounting currency can never be disabled. Changing them needs an explicit business decision and a migration, not a form.

Every change writes ONE audit row (in the caller's transaction) holding the previous and the new value of each changed
field. Nothing here touches exchange rates or prices.
"""

from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.common.exceptions import BusinessRuleViolation

from ..models import ACCOUNTING_CURRENCY, Currency, RateRoute

PERMISSION = "accounts.pricing_manage"
EDITABLE_FIELDS = ("name", "symbol", "is_source", "is_display", "is_active", "sort_order")
CONFIGURATION_FIELDS = ("decimal_places", "base_currency", "base_factor")


def snapshot(currency: Currency, fields=EDITABLE_FIELDS) -> dict:
    return {name: getattr(currency, name) for name in fields}


def usage(currency: Currency) -> dict:
    """What depends on a currency (shown to staff before they disable it)."""
    routes = RateRoute.objects.filter(is_enabled=True).filter(base_id=currency.code) | RateRoute.objects.filter(
        is_enabled=True, quote_id=currency.code
    )
    return {"enabled_routes": routes.distinct().count()}


def update_currency(currency: Currency, changes: dict, *, actor, request=None) -> tuple[Currency, list[dict]]:
    """
    Apply `changes` (only EDITABLE_FIELDS) to `currency`. Returns (currency, warnings).

    Must run inside a transaction together with the caller's response (the API wraps it with `atomic_action`; the admin
    save runs inside Django's own atomic change view).
    """
    if actor is None or not actor.has_perm(PERMISSION):
        raise PermissionDenied("You do not have permission to change currencies.", "permission_denied")
    forbidden = sorted(set(changes) - set(EDITABLE_FIELDS))
    if forbidden:
        raise BusinessRuleViolation(
            f"These currency fields cannot be changed from the administration: {', '.join(forbidden)}. "
            "Precision and the base currency are configuration, not data entry.",
            code="field_not_editable",
        )
    if changes.get("is_active") is False and currency.code == ACCOUNTING_CURRENCY:
        raise BusinessRuleViolation("IRR is the accounting currency and cannot be disabled.", code="accounting_currency")

    before = snapshot(currency)
    after = {**before, **changes}
    changed = sorted(name for name in changes if before[name] != after[name])
    warnings: list[dict] = []
    if not changed:
        return currency, warnings

    for name in changed:
        setattr(currency, name, after[name])
    currency.full_clean(exclude=["base_currency", "base_factor"])
    currency.save(update_fields=changed)

    if "is_active" in changed and after["is_active"] is False:
        depends = usage(currency)
        if depends["enabled_routes"]:
            warnings.append(
                {
                    "code": "currency_in_use",
                    "message": f"{depends['enabled_routes']} enabled exchange-rate route(s) still use {currency.code}. "
                    "Rates keep resolving; review the routes if this currency should stop being used.",
                }
            )

    audit.record(
        "currencies.currency_updated",
        request=request,
        actor=actor,
        target=("currency", currency.code),
        changed=changed,
        before={name: before[name] for name in changed},
        after={name: after[name] for name in changed},
    )
    if "is_active" in changed:
        audit.record(
            "currencies.currency_activated" if after["is_active"] else "currencies.currency_deactivated",
            request=request,
            actor=actor,
            target=("currency", currency.code),
            before=before["is_active"],
            after=after["is_active"],
        )
    return currency, warnings
