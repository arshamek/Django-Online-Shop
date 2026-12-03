"""
Staff account management (Phase 10, Stage 6). Everything here is Super Admin only and audited.

Rules enforced in the service (the views and Django Admin are not trusted to have checked them):

* the actor must be an active Super Admin; nobody can delegate this through a role or ad-hoc group,
* the target must be a staff account (`is_staff` or `is_superuser`); customers are managed through the customer API,
* nobody acts on themselves (no self-promotion, no self-lockout),
* only the six defined roles can be assigned here (never an arbitrary group, never "Super Admin"),
* the last active Super Admin can never be deactivated,
* every change and its audit row are written in one database transaction.

No external call happens in this module, so the transactions are not misleading.
"""

from collections.abc import Iterable

from django.contrib.auth.models import Group, Permission
from django.db.models import Count, Prefetch, Q
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.audit.actor import acting_as
from apps.common.exceptions import BusinessRuleViolation

from ..models import AccountStatus, SessionEnd, User
from ..roles import ROLE_PERMISSIONS, SUPER_ADMIN
from . import sessions

STAFF_FILTER = Q(is_staff=True) | Q(is_superuser=True)
ASSIGNABLE_ROLES = tuple(ROLE_PERMISSIONS)  # "Super Admin" is deliberately absent
STAFF_STATUSES_FOR_DEACTIVATION = (AccountStatus.DEACTIVATED, AccountStatus.SUSPENDED)


def account_type(user: User) -> str:
    """`super_admin`, `staff` or `customer`: the one place that decides what kind of account this is."""
    if user.is_superuser:
        return "super_admin"
    return "staff" if user.is_staff else "customer"


# ------------------------------------------------------------------------------------------------------ queries
def staff_queryset():
    """Staff accounts with roles and the open-session count loaded (no per-row queries in list views)."""
    return (
        User.objects.filter(STAFF_FILTER)
        .prefetch_related(Prefetch("groups", queryset=Group.objects.only("id", "name").order_by("name")))
        .annotate(open_session_count=Count("auth_sessions", filter=Q(auth_sessions__revoked_at__isnull=True)))
        .order_by("-created_at", "-id")
    )


def filter_staff(queryset, params):
    """Filters: `status`, `role` (a role name or `Super Admin`), `account_type`, `locked`, `q`."""
    if params.get("status"):
        queryset = queryset.filter(status=params["status"])
    role = params.get("role")
    if role == SUPER_ADMIN:
        queryset = queryset.filter(is_superuser=True)
    elif role:
        queryset = queryset.filter(groups__name=role)
    kind = params.get("account_type")
    if kind == "super_admin":
        queryset = queryset.filter(is_superuser=True)
    elif kind == "staff":
        queryset = queryset.filter(is_superuser=False)
    if str(params.get("locked", "")).lower() in {"1", "true", "yes"}:
        from django.utils import timezone

        queryset = queryset.filter(locked_until__gt=timezone.now())
    q = (params.get("q") or "").strip()
    if q:
        queryset = queryset.filter(
            Q(email__icontains=q.lower())
            | Q(phone__contains=q.replace(" ", ""))
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
        )
    return queryset


def role_names(user: User) -> list[str]:
    """Defined roles of `user` from the prefetched groups when available (no extra query then)."""
    names = sorted(g.name for g in user.groups.all() if g.name in ROLE_PERMISSIONS)
    return ([SUPER_ADMIN] if user.is_superuser else []) + names


def other_group_names(user: User) -> list[str]:
    """Groups that are not one of the defined roles (ad-hoc groups). Listed read-only; this module never edits them."""
    return sorted(g.name for g in user.groups.all() if g.name not in ROLE_PERMISSIONS)


def role_matrix() -> dict:
    """
    The role / permission matrix. `permissions` per role comes from `roles.ROLE_PERMISSIONS` (the single source of
    truth); `in_sync` compares it with what the database group actually holds, so drift is visible.
    """
    groups = {
        g.name: g
        for g in Group.objects.filter(name__in=ROLE_PERMISSIONS)
        .annotate(member_count=Count("user", filter=Q(user__status=AccountStatus.ACTIVE)))
        .prefetch_related("permissions")
    }
    roles = [
        {
            "role": SUPER_ADMIN,
            "kind": "superuser_flag",
            "permissions": "all",
            "active_members": User.objects.filter(is_superuser=True, status=AccountStatus.ACTIVE).count(),
            "in_sync": True,
        }
    ]
    for name, codenames in ROLE_PERMISSIONS.items():
        group = groups.get(name)
        actual = sorted(p.codename for p in group.permissions.all()) if group else []
        roles.append(
            {
                "role": name,
                "kind": "group",
                "permissions": sorted(codenames),
                "active_members": getattr(group, "member_count", 0),
                "in_sync": group is not None and actual == sorted(codenames),
            }
        )
    held = {code for codenames in ROLE_PERMISSIONS.values() for code in codenames}
    catalogue = [
        {
            "codename": p.codename,
            "description": p.name,
            "held_by_roles": sorted(r for r, codes in ROLE_PERMISSIONS.items() if p.codename in codes),
            "super_admin_only_by_default": p.codename not in held,
        }
        for p in Permission.objects.filter(content_type__app_label="accounts", content_type__model="staffpermissions")
        .exclude(codename__startswith=("add_", "change_", "delete_", "view_"))
        .order_by("codename")
    ]
    return {
        "roles": roles,
        "permissions": catalogue,
        "note": (
            "Role groups are defined in code (accounts/roles.py) and re-synchronised after every migrate; editing one by "
            "hand is refused. Super Admin is the `is_superuser` flag and holds every permission."
        ),
    }


# ---------------------------------------------------------------------------------------------------- guards
def _require_super_admin(actor: User) -> None:
    if not (actor and actor.is_active and actor.is_staff and actor.is_superuser):
        raise PermissionDenied("Only a Super Admin can manage staff accounts.", "permission_denied")


def _guard(actor: User, target: User) -> None:
    _require_super_admin(actor)
    if target.pk == actor.pk:
        raise BusinessRuleViolation("You cannot change your own account.", code="self_action_forbidden")
    if not (target.is_staff or target.is_superuser):
        raise BusinessRuleViolation(
            "This is a customer account; use the customer endpoints.", code="not_a_staff_account"
        )


def _lock_active_super_admins() -> list[User]:
    """Lock the active Super Admin rows so two concurrent deactivations cannot remove the last one."""
    return list(User.objects.select_for_update().filter(is_superuser=True, status=AccountStatus.ACTIVE))


# ---------------------------------------------------------------------------------------------------- actions
@audit.atomic_action
def deactivate(request, actor: User, target: User, reason: str, *, status: str = AccountStatus.DEACTIVATED) -> User:
    """Disable a staff account (`deactivated` or `suspended`) and end all of its sessions."""
    _guard(actor, target)
    if status not in STAFF_STATUSES_FOR_DEACTIVATION:
        raise BusinessRuleViolation("Status must be 'deactivated' or 'suspended'.", code="invalid_status")
    admins = _lock_active_super_admins()
    if target.is_superuser and target.is_active and not [a for a in admins if a.pk != target.pk]:
        raise BusinessRuleViolation("The last active Super Admin cannot be deactivated.", code="last_super_admin")
    if target.status == status:
        return target
    before = target.status
    target.status = status
    target._access_audit_handled = True  # this service writes the audit row itself
    target.save(update_fields=["status"])
    revoked = sessions.revoke_user_sessions(target, SessionEnd.STAFF)
    audit.record(
        f"staff.user.{'suspended' if status == AccountStatus.SUSPENDED else 'deactivated'}",
        request=request,
        actor=actor,
        target=target,
        reason=reason,
        before=before,
        after=status,
        revoked_sessions=revoked,
    )
    return target


@audit.atomic_action
def reactivate(request, actor: User, target: User) -> User:
    _guard(actor, target)
    if target.status == AccountStatus.ACTIVE:
        return target
    before = target.status
    target.status = AccountStatus.ACTIVE
    target._access_audit_handled = True
    target.save(update_fields=["status"])
    audit.record("staff.user.reactivated", request=request, actor=actor, target=target, before=before, after="active")
    return target


@audit.atomic_action
def unlock(request, actor: User, target: User) -> User:
    _guard(actor, target)
    target.failed_login_count = 0
    target.locked_until = None
    target.save(update_fields=["failed_login_count", "locked_until"])
    audit.record("staff.user.unlocked", request=request, actor=actor, target=target)
    return target


@audit.atomic_action
def revoke_sessions(request, actor: User, target: User) -> int:
    _guard(actor, target)
    revoked = sessions.revoke_user_sessions(target, SessionEnd.STAFF)
    audit.record("staff.user.sessions_revoked", request=request, actor=actor, target=target, revoked_sessions=revoked)
    return revoked


def validate_roles(roles: Iterable[str]) -> list[str]:
    """Only the defined roles are assignable. Unknown names, ad-hoc groups and `Super Admin` are refused."""
    requested = sorted(set(roles))
    refused = [r for r in requested if r not in ASSIGNABLE_ROLES]
    if refused:
        raise BusinessRuleViolation(
            f"Role(s) not assignable here: {', '.join(refused)}. Only the defined roles can be assigned "
            "('Super Admin' is granted in Django Admin by a Super Admin).",
            code="role_not_assignable",
        )
    return requested


@audit.atomic_action
def set_roles(request, actor: User, target: User, roles: Iterable[str]) -> User:
    """
    Make the target's *defined roles* exactly `roles`. Ad-hoc groups the target already belongs to are left alone.
    Super Admin accounts are not editable here (they bypass every permission check anyway).
    """
    _guard(actor, target)
    if target.is_superuser:
        raise BusinessRuleViolation(
            "A Super Admin holds every permission; roles are not edited on this account.",
            code="super_admin_roles_not_editable",
        )
    wanted = validate_roles(roles)
    current = sorted(target.groups.filter(name__in=ASSIGNABLE_ROLES).values_list("name", flat=True))
    to_add, to_remove = sorted(set(wanted) - set(current)), sorted(set(current) - set(wanted))
    if not to_add and not to_remove:
        return target
    groups = {g.name: g for g in Group.objects.filter(name__in=[*to_add, *to_remove])}
    missing = sorted((set(to_add) | set(to_remove)) - set(groups))
    if missing:
        raise BusinessRuleViolation(
            f"Role group(s) not created yet: {', '.join(missing)}. Run `manage.py sync_roles`.", code="role_not_synced"
        )
    with acting_as(actor):  # attributes the m2m audit rows and engages the signal guard
        if to_add:
            target.groups.add(*[groups[n] for n in to_add])
        if to_remove:
            target.groups.remove(*[groups[n] for n in to_remove])
    audit.record(
        "staff.user.roles_changed",
        request=request,
        actor=actor,
        target=target,
        before=current,
        after=wanted,
        added=to_add,
        removed=to_remove,
    )
    return target
