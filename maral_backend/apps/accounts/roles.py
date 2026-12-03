"""
Staff roles = Django groups whose permissions are defined here (single source of truth, synced
after every migrate and by `manage.py sync_roles`). Do not edit these groups by hand: changes
are overwritten. Create a separate group for ad-hoc needs.

"Super Admin" is not a group: it is `User.is_superuser` (all permissions, bypasses checks).
"""

from contextlib import contextmanager
from contextvars import ContextVar

from django.contrib.auth.models import Group, Permission

SUPER_ADMIN = "Super Admin"

ROLE_PERMISSIONS: dict[str, list[str]] = {
    "Product Manager": ["catalog_manage", "ai_manage", "products_publish", "translations_approve", "dashboard_view"],
    "Import Manager": ["imports_manage", "imports_review_matches", "dashboard_view"],
    "Finance Manager": [
        "pricing_manage",
        "payments_view",
        "payments_manage",
        "refunds_manage",
        "orders_view",
        "auditlog_finance_view",
        "dashboard_view",
        "dashboard_finance_view",
        "reports_view",
    ],
    "Order Manager": [
        "orders_view",
        "orders_manage",
        "shipping_manage",
        "shipments_manage",
        "customers_view",
        "auditlog_orders_view",
        "dashboard_view",
    ],
    "Customer Support": [
        "customers_view",
        "customers_suspend",
        "customers_unlock",
        "orders_view",
        "support_notes_view",
        "support_notes_manage",
    ],
}
# Deliberately NOT in any role: `rates_manual_set` (manual exchange rates) and `auditlog_view` (full audit log).
# They are Super Admin only until someone is explicitly granted them (a separate, ad-hoc group).
ALL_ROLES = [SUPER_ADMIN, *ROLE_PERMISSIONS]


_syncing: ContextVar[bool] = ContextVar("roles_syncing", default=False)


def is_syncing_roles() -> bool:
    """True only inside `sync_roles()`: the one code path allowed to change the permissions of a role group."""
    return _syncing.get()


@contextmanager
def _sync_scope():
    token = _syncing.set(True)
    try:
        yield
    finally:
        _syncing.reset(token)


def sync_roles() -> None:
    with _sync_scope():
        _sync_roles()


def _sync_roles() -> None:
    for role, codenames in ROLE_PERMISSIONS.items():
        group, _ = Group.objects.get_or_create(name=role)
        permissions = Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames)
        missing = set(codenames) - set(permissions.values_list("codename", flat=True))
        if missing:
            raise RuntimeError(f"Permissions not created yet for role {role!r}: {sorted(missing)}")
        group.permissions.set(permissions)


def roles_for(user) -> list[str]:
    roles = list(user.groups.filter(name__in=ROLE_PERMISSIONS).values_list("name", flat=True))
    return ([SUPER_ADMIN] if user.is_superuser else []) + sorted(roles)
