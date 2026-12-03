from django.contrib.auth.models import Group, Permission
from django.contrib.auth.signals import user_logged_in
from django.core.exceptions import PermissionDenied
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.dispatch import receiver

from apps.audit import services as audit
from apps.audit.actor import current_actor
from apps.common.net import get_client_ip

from .models import User, UserSession
from .roles import ROLE_PERMISSIONS, is_syncing_roles

SESSION_SID_KEY = "sid"


@receiver(user_logged_in)
def create_user_session(sender, request, user, **kwargs):
    """Every login (API, admin, tests) gets a server-side UserSession that can be revoked."""
    if request is None or not hasattr(request, "session"):
        return
    session = UserSession.objects.create(
        user=user,
        ip_address=get_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
    )
    request.session[SESSION_SID_KEY] = str(session.public_id)


def _guard_access_change(action: str, instance, *, reverse: bool) -> None:
    """Defence in depth: whoever is `acting_as` must be a Super Admin to change groups or user permissions."""
    if not action.startswith("pre_"):
        return
    actor = current_actor()
    if actor is not None and not getattr(actor, "is_superuser", False):
        raise PermissionDenied("Only a Super Admin can change groups or permissions.")


@receiver(m2m_changed, sender=User.groups.through)
@receiver(m2m_changed, sender=User.user_permissions.through)
def audit_role_changes(sender, instance, action, pk_set, reverse, **kwargs):
    """Every change to a user's groups / permissions is audited (actor-attributed when the caller used `acting_as`)."""
    _guard_access_change(action, instance, reverse=reverse)
    kind = "groups" if sender is User.groups.through else "permissions"
    model = Group if kind == "groups" else Permission
    if action == "pre_clear":
        instance._access_before_clear = (
            sorted(model.objects.filter(pk__in=_current_pks(instance, kind, reverse)).values_list("name", flat=True))
            if not reverse
            else []
        )
        return
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    if reverse:
        # instance is a Group / Permission and pk_set holds user pks.
        users = list(User.objects.filter(pk__in=pk_set or []).values_list("public_id", flat=True)[:50])
        audit.record(
            f"staff.{kind}.{action.removeprefix('post_')}",
            actor=current_actor(),
            target=instance,
            users=[str(u) for u in users],
            reverse=True,
        )
        return
    names = (
        getattr(instance, "_access_before_clear", [])
        if action == "post_clear"
        else sorted(model.objects.filter(pk__in=pk_set or []).values_list("name", flat=True))
    )
    audit.record(
        f"staff.{kind}.{action.removeprefix('post_')}", actor=current_actor(), target=instance, **{kind: names}
    )


def _current_pks(instance, kind: str, reverse: bool):
    manager = instance.groups if kind == "groups" else instance.user_permissions
    return list(manager.values_list("pk", flat=True))


@receiver(m2m_changed, sender=Group.permissions.through)
def guard_and_audit_role_permissions(sender, instance, action, pk_set, reverse, **kwargs):
    """
    Role groups (see roles.py) are defined in code. Their permissions may only change through `sync_roles()`;
    every change to any group's permissions is audited.
    """
    groups = [instance] if not reverse else list(Group.objects.filter(pk__in=pk_set or []))
    if action in {"pre_add", "pre_remove", "pre_clear"}:
        _guard_access_change(action, instance, reverse=reverse)
        if reverse and action == "pre_clear":
            groups = list(instance.group_set.all())
        if not is_syncing_roles() and any(g.name in ROLE_PERMISSIONS for g in groups):
            raise PermissionDenied("Role groups are defined in code; change roles.py and run sync_roles.")
        if action == "pre_clear" and not reverse:
            instance._perms_before_clear = sorted(instance.permissions.values_list("codename", flat=True))
        return
    if action not in {"post_add", "post_remove", "post_clear"} or reverse:
        return
    codenames = (
        getattr(instance, "_perms_before_clear", [])
        if action == "post_clear"
        else sorted(Permission.objects.filter(pk__in=pk_set or []).values_list("codename", flat=True))
    )
    audit.record(
        f"staff.role.permissions_{action.removeprefix('post_')}",
        actor=current_actor(),
        target=("group", instance.pk),
        group=instance.name,
        permissions=codenames,
        via_sync=is_syncing_roles(),
    )


# ----------------------------------------------------------------------------- direct changes to privilege flags
_WATCHED = ("is_staff", "is_superuser", "status")


@receiver(pre_save, sender=User)
def _snapshot_access_state(sender, instance, raw=False, update_fields=None, **kwargs):
    """Remember the stored `is_staff` / `is_superuser` / `status` so `post_save` can tell what changed."""
    instance.__dict__.pop("_access_snapshot", None)
    if raw or instance.pk is None:
        return
    if update_fields is not None and not (set(update_fields) & set(_WATCHED)):
        return  # e.g. last_login updates: no extra query on the hot path
    instance._access_snapshot = User.objects.filter(pk=instance.pk).values(*_WATCHED).first()


@receiver(post_save, sender=User)
def audit_access_flag_changes(sender, instance, created, raw=False, **kwargs):
    """
    Safety net for writes that bypass the services and Django Admin (shell, scripts, `createsuperuser`): a privileged
    account being created, or `is_staff` / `is_superuser` / the status of a staff account changing, is audited.

    Code paths that write their own audit row set `instance._access_audit_handled = True` first and are skipped here.
    `QuerySet.update()` and raw SQL do not send signals and are NOT covered (see docs/administration).
    """
    if raw:
        return
    handled = instance.__dict__.pop("_access_audit_handled", False)
    snapshot = instance.__dict__.pop("_access_snapshot", None)
    if handled:
        return
    if created:
        if instance.is_staff or instance.is_superuser:
            audit.record(
                "staff.user.privileged_account_created",
                actor=current_actor(),
                target=instance,
                is_staff=instance.is_staff,
                is_superuser=instance.is_superuser,
                source="model_save",
            )
        return
    if not snapshot:
        return
    changes = {f: (snapshot[f], getattr(instance, f)) for f in _WATCHED if snapshot[f] != getattr(instance, f)}
    was_privileged = snapshot["is_staff"] or snapshot["is_superuser"]
    if not changes or not (was_privileged or instance.is_staff or instance.is_superuser):
        return
    audit.record(
        "staff.user.access_changed",
        actor=current_actor(),
        target=instance,
        fields=sorted(changes),
        before={f: str(old) for f, (old, _new) in changes.items()},
        after={f: str(new) for f, (_old, new) in changes.items()},
        source="model_save",
    )
