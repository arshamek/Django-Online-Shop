"""
Who may read which audit events. Enforced on the server for the API and Django Admin alike.

* `accounts.auditlog_view`          every event (Super Admin by default)
* `accounts.auditlog_finance_view`  finance, payments, refunds, pricing, currencies
* `accounts.auditlog_orders_view`   orders and shipments

Scopes are matched on the `action` prefix, so a new event is invisible to scoped roles until its prefix is listed here.
A user holding several scoped permissions sees the union. Customer Support holds none of them.
"""

from django.db.models import Q

FULL_PERMISSION = "accounts.auditlog_view"

SCOPED_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "accounts.auditlog_finance_view": ("payment.", "payment_provider.", "refund.", "pricing.", "currencies."),
    "accounts.auditlog_orders_view": ("order.", "shipment."),
}


def _active(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def has_full_access(user) -> bool:
    return _active(user) and user.has_perm(FULL_PERMISSION)


def allowed_prefixes(user) -> tuple[str, ...]:
    if not _active(user):
        return ()
    return tuple(p for perm, prefixes in SCOPED_PERMISSIONS.items() if user.has_perm(perm) for p in prefixes)


def can_view(user) -> bool:
    return has_full_access(user) or bool(allowed_prefixes(user))


def scope_queryset(user, queryset):
    """Rows `user` may read. Anyone without access gets an empty queryset."""
    if has_full_access(user):
        return queryset
    prefixes = allowed_prefixes(user)
    if not prefixes:
        return queryset.none()
    condition = Q()
    for prefix in prefixes:
        condition |= Q(action__startswith=prefix)
    return queryset.filter(condition)
