"""
Phase 10, Stage 6 - staff account management, role assignment, privilege-escalation attempts, Django Admin parity.
All data is synthetic.
"""

import json

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.db import transaction
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.admin import UserAdmin
from apps.accounts.models import AccountStatus, User, UserSession
from apps.accounts.roles import ROLE_PERMISSIONS, SUPER_ADMIN
from apps.audit.actor import acting_as
from apps.audit.models import AuditLog
from tests.stage6_helpers import API, STAFF_ROLES, adhoc

pytestmark = pytest.mark.django_db
BASE = f"{API}/staff/users"


def actions(prefix=""):
    return list(AuditLog.objects.filter(action__startswith=prefix).values_list("action", flat=True))


@pytest.fixture
def root(make_staff):
    return make_staff(superuser=True)


@pytest.fixture
def root_client(root, login):
    return login(root)


# ================================================================================== permission matrix
def test_role_permission_matrix_keeps_the_decisions_from_earlier_stages():
    holders = {code: {r for r, codes in ROLE_PERMISSIONS.items() if code in codes} for code in (
        "products_publish", "rates_manual_set", "translations_approve", "auditlog_view", "auditlog_finance_view",
        "auditlog_orders_view", "monitoring_view", "staff_users_view", "imports_manage",
    )}  # fmt: skip
    assert holders["products_publish"] == {"Product Manager"}  # never an import permission
    assert "Import Manager" not in holders["products_publish"]
    assert holders["rates_manual_set"] == set()  # Super Admin only by default
    assert holders["translations_approve"] == {"Product Manager"}
    assert holders["auditlog_view"] == set()
    assert holders["auditlog_finance_view"] == {"Finance Manager"}
    assert holders["auditlog_orders_view"] == {"Order Manager"}
    assert holders["monitoring_view"] == set() and holders["staff_users_view"] == set()  # Stage 6: Super Admin only
    assert holders["imports_manage"] == {"Import Manager"}
    assert not {c for c in ROLE_PERMISSIONS["Customer Support"] if c.startswith(("auditlog", "monitoring", "staff_"))}


def test_new_permission_exists_and_is_in_no_role(root_client):
    assert Permission.objects.filter(content_type__app_label="accounts", codename="staff_users_view").exists()
    matrix = root_client.get(f"{API}/staff/roles").json()
    entry = {p["codename"]: p for p in matrix["permissions"]}
    assert entry["staff_users_view"]["super_admin_only_by_default"] is True
    assert entry["monitoring_view"]["super_admin_only_by_default"] is True
    assert entry["rates_manual_set"]["super_admin_only_by_default"] is True
    assert entry["products_publish"]["held_by_roles"] == ["Product Manager"]
    roles = {r["role"]: r for r in matrix["roles"]}
    assert set(roles) == {SUPER_ADMIN, *STAFF_ROLES}
    assert all(r["in_sync"] for r in roles.values())


def test_matrix_reports_database_drift(root_client):
    group = Group.objects.get(name="Order Manager")
    from apps.accounts.roles import _sync_scope

    with _sync_scope():  # simulate drift the only way it can happen (not through the guarded paths)
        group.permissions.remove(Permission.objects.get(content_type__app_label="accounts", codename="orders_view"))
    roles = {r["role"]: r for r in root_client.get(f"{API}/staff/roles").json()["roles"]}
    assert roles["Order Manager"]["in_sync"] is False


# ================================================================================ who may call what
ENDPOINTS = {
    "staff_users": f"{API}/staff/users",
    "role_matrix": f"{API}/staff/roles",
    "monitoring": f"{API}/staff/monitoring",
    "audit_logs": f"{API}/staff/audit-logs",
    "customers": f"{API}/staff/customers",
}
# role -> endpoints that answer 200 (everything else must be 403)
EXPECTED = {
    SUPER_ADMIN: {"staff_users", "role_matrix", "monitoring", "audit_logs", "customers"},
    "Product Manager": set(),
    "Import Manager": set(),
    "Finance Manager": {"audit_logs"},
    "Order Manager": {"audit_logs", "customers"},
    "Customer Support": {"customers"},
}


@pytest.mark.parametrize("role", list(EXPECTED))
def test_every_role_sees_exactly_its_endpoints(role, make_staff, login, monkeypatch):
    from apps.common import health

    monkeypatch.setattr(health, "ping_redis", lambda url: None)
    user = make_staff(superuser=True) if role == SUPER_ADMIN else make_staff(role=role)
    client = login(user)
    for name, url in ENDPOINTS.items():
        expected = 200 if name in EXPECTED[role] else 403
        assert client.get(url).status_code == expected, (role, name)


def test_staff_without_any_role_customers_and_anonymous_are_refused(make_staff, make_user, login):
    nobody = make_staff()
    customer = make_user()
    for client in (login(nobody), login(customer), APIClient()):
        for url in ENDPOINTS.values():
            assert client.get(url).status_code in (401, 403), url


# ===================================================================================== listing + detail
def test_list_shows_only_staff_and_marks_account_type(root, make_staff, make_user, root_client):
    customer = make_user(email="shopper@example.com")
    pm = make_staff(role="Product Manager", email="pm@example.com")
    rows = root_client.get(BASE).json()["results"]
    emails = {r["email"]: r for r in rows}
    assert customer.email not in emails
    assert emails["pm@example.com"]["account_type"] == "staff" and emails["pm@example.com"]["roles"] == [
        "Product Manager"
    ]
    assert emails[root.email]["account_type"] == "super_admin" and emails[root.email]["roles"] == [SUPER_ADMIN]
    assert pm.public_id.hex  # sanity


def test_superuser_without_is_staff_is_a_staff_account_not_a_customer(make_user, root_client, make_staff, login):
    odd = make_user(is_superuser=True, is_staff=False, email="odd@example.com")
    assert odd.public_id and odd.email in {r["email"] for r in root_client.get(BASE).json()["results"]}
    support = login(make_staff(role="Customer Support"))
    assert odd.email not in {r["email"] for r in support.get(f"{API}/staff/customers").json()["results"]}
    assert support.get(f"{API}/staff/customers/{odd.public_id}").status_code == 404
    assert (
        support.post(f"{API}/staff/customers/{odd.public_id}/suspend", {"reason": "x"}, format="json").status_code
        == 404
    )


def test_customer_endpoints_label_customers(make_user, make_staff, login):
    customer = make_user()
    client = login(make_staff(role="Customer Support"))
    row = client.get(f"{API}/staff/customers/{customer.public_id}").json()
    assert row["account_type"] == "customer"


def test_filters_and_search(root, make_staff, root_client):
    a = make_staff(role="Finance Manager", email="alice.fin@example.com", first_name="Alice")
    b = make_staff(role="Order Manager", email="bob.ord@example.com", last_name="Builder")
    b.status = AccountStatus.SUSPENDED
    b.save(update_fields=["status"])
    a.locked_until = timezone.now() + timezone.timedelta(minutes=30)
    a.save(update_fields=["locked_until"])

    def emails(**params):
        return {r["email"] for r in root_client.get(BASE, params).json()["results"]}

    assert emails(role="Finance Manager") == {a.email}
    assert emails(role=SUPER_ADMIN) == {root.email}
    assert emails(status="suspended") == {b.email}
    assert emails(account_type="super_admin") == {root.email}
    assert emails(account_type="staff") == {a.email, b.email}
    assert emails(locked="true") == {a.email}
    assert emails(q="alice") == {a.email} and emails(q="builder") == {b.email} and emails(q="nobody") == set()


def test_list_query_count_does_not_grow_with_rows(make_staff, root_client, django_assert_max_num_queries):
    for i in range(3):
        make_staff(role=STAFF_ROLES[i % 5], email=f"s{i}@example.com")
    with django_assert_max_num_queries(12):
        assert root_client.get(BASE).status_code == 200
    for i in range(3, 15):
        make_staff(role=STAFF_ROLES[i % 5], email=f"s{i}@example.com")
    with django_assert_max_num_queries(12):  # same budget with 5x the rows: no N+1
        body = root_client.get(BASE).json()
    assert body["count"] == 16 and {"page", "page_size", "next", "previous"} <= set(body)


def test_output_never_contains_credentials(root_client, make_staff):
    user = make_staff(role="Order Manager")
    UserSession.objects.create(user=user)
    text = root_client.get(BASE).content.decode() + root_client.get(f"{BASE}/{user.public_id}").content.decode()
    assert user.password not in text and "argon2" not in text and "pbkdf2" not in text
    body = json.loads(root_client.get(f"{BASE}/{user.public_id}").content)
    assert not {"password", "last_login_ip", "session_key", "token"} & set(body)
    assert body["open_session_count"] >= 0 and body["direct_permissions"] == []


def test_detail_is_audited_and_customers_are_404(root_client, make_staff, make_user):
    user = make_staff(role="Order Manager")
    assert root_client.get(f"{BASE}/{user.public_id}").status_code == 200
    assert "staff.user.viewed" in actions()
    assert root_client.get(f"{BASE}/{make_user().public_id}").status_code == 404


def test_read_only_permission_can_list_but_never_change(make_staff, login):
    reader = adhoc(make_staff, "staff_users_view")
    target = make_staff(role="Order Manager")
    client = login(reader)
    assert client.get(BASE).status_code == 200 and client.get(f"{API}/staff/roles").status_code == 200
    for suffix, body in (("deactivate", {"reason": "x"}), ("reactivate", {}), ("unlock", {}), ("revoke-sessions", {})):
        assert client.post(f"{BASE}/{target.public_id}/{suffix}", body, format="json").status_code == 403, suffix
    assert (
        client.put(f"{BASE}/{target.public_id}/roles", {"roles": ["Product Manager"]}, format="json").status_code == 403
    )
    assert not target.groups.filter(name="Product Manager").exists()


# ===================================================================================== activation
def test_deactivate_ends_sessions_blocks_login_and_is_audited(root_client, make_staff, login):
    from tests.conftest import PASSWORD

    target = make_staff(role="Order Manager")
    victim_client = login(target)
    assert victim_client.get(f"{API}/staff/customers").status_code == 200
    r = root_client.post(f"{BASE}/{target.public_id}/deactivate", {"reason": "left the company"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "deactivated"
    target.refresh_from_db()
    assert target.status == AccountStatus.DEACTIVATED
    assert not UserSession.objects.filter(user=target, revoked_at__isnull=True).exists()
    assert victim_client.get(f"{API}/staff/customers").status_code in (401, 403)  # existing session is dead
    again = APIClient().post(f"{API}/auth/login", {"identifier": target.email, "password": PASSWORD}, format="json")
    assert again.status_code != 200
    row = AuditLog.objects.get(action="staff.user.deactivated")
    assert (
        row.target_id == str(target.public_id)
        and row.metadata["before"] == "active"
        and row.metadata["after"] == "deactivated"
    )
    assert row.metadata["reason"] == "left the company"


def test_suspend_and_reactivate(root_client, make_staff):
    target = make_staff(role="Customer Support")
    r = root_client.post(
        f"{BASE}/{target.public_id}/deactivate", {"reason": "investigation", "status": "suspended"}, format="json"
    )
    assert r.json()["status"] == "suspended" and "staff.user.suspended" in actions()
    r = root_client.post(f"{BASE}/{target.public_id}/reactivate", {}, format="json")
    assert r.json()["status"] == "active" and "staff.user.reactivated" in actions()
    assert actions("staff.user.access_changed") == []  # the service audits itself: no duplicate safety-net row


def test_deactivate_validates_input(root_client, make_staff):
    target = make_staff(role="Customer Support")
    url = f"{BASE}/{target.public_id}/deactivate"
    assert root_client.post(url, {}, format="json").status_code == 400  # a reason is required
    assert root_client.post(url, {"reason": "x", "status": "active"}, format="json").status_code == 400


def test_nobody_acts_on_themselves(root, root_client):
    r = root_client.post(f"{BASE}/{root.public_id}/deactivate", {"reason": "oops"}, format="json")
    assert r.status_code == 422 and r.json()["error"]["code"] == "self_action_forbidden"
    r = root_client.put(f"{BASE}/{root.public_id}/roles", {"roles": []}, format="json")
    assert r.status_code == 422
    root.refresh_from_db()
    assert root.status == AccountStatus.ACTIVE


def test_customers_cannot_be_managed_through_the_staff_api(root_client, make_user):
    customer = make_user()
    for suffix in ("deactivate", "reactivate", "unlock", "revoke-sessions"):
        assert (
            root_client.post(f"{BASE}/{customer.public_id}/{suffix}", {"reason": "x"}, format="json").status_code == 404
        )
    assert (
        root_client.put(f"{BASE}/{customer.public_id}/roles", {"roles": ["Product Manager"]}, format="json").status_code
        == 404
    )
    assert not customer.groups.exists()


def test_last_active_super_admin_cannot_be_removed(root, make_staff):
    """
    Through the API this needs two active Super Admins by construction (the actor is one, the target another). The
    rule still matters for a race (two admins deactivating each other at once), so it is exercised on the service:
    the actor's row has just been deactivated by a concurrent request while the actor object in hand is stale.
    """
    from apps.accounts.services import staff_accounts as service
    from apps.common.exceptions import BusinessRuleViolation

    actor = make_staff(superuser=True)
    User.objects.filter(pk=actor.pk).update(status=AccountStatus.DEACTIVATED)
    with pytest.raises(BusinessRuleViolation) as caught:
        service.deactivate(None, actor, root, "x")
    assert caught.value.detail.code == "last_super_admin"
    root.refresh_from_db()
    assert root.status == AccountStatus.ACTIVE and actions("staff.user.deactivated") == []


def test_an_inactive_actor_is_refused_by_the_service(root, make_staff):
    from rest_framework.exceptions import PermissionDenied

    from apps.accounts.services import staff_accounts as service

    actor = make_staff(superuser=True)
    actor.status = AccountStatus.SUSPENDED
    with pytest.raises(PermissionDenied):
        service.deactivate(None, actor, root, "x")


def test_unlock_and_revoke_sessions(root_client, make_staff):
    target = make_staff(role="Order Manager")
    target.failed_login_count, target.locked_until = 6, timezone.now() + timezone.timedelta(hours=1)
    target.save(update_fields=["failed_login_count", "locked_until"])
    UserSession.objects.create(user=target)
    assert root_client.post(f"{BASE}/{target.public_id}/unlock", {}, format="json").status_code == 200
    target.refresh_from_db()
    assert target.failed_login_count == 0 and target.locked_until is None
    assert root_client.post(f"{BASE}/{target.public_id}/revoke-sessions", {}, format="json").status_code == 204
    assert not UserSession.objects.filter(user=target, revoked_at__isnull=True).exists()
    assert {"staff.user.unlocked", "staff.user.sessions_revoked"} <= set(actions())


# ================================================================================== role assignment
def test_roles_are_replaced_audited_and_adhoc_groups_are_kept(root, root_client, make_staff):
    target = make_staff(role="Order Manager")
    custom = Group.objects.create(name="Weekend on-call")
    target.groups.add(custom)
    r = root_client.put(
        f"{BASE}/{target.public_id}/roles", {"roles": ["Finance Manager", "Customer Support"]}, format="json"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["roles"] == ["Customer Support", "Finance Manager"] and body["other_groups"] == ["Weekend on-call"]
    row = AuditLog.objects.get(action="staff.user.roles_changed")
    assert row.metadata["before"] == ["Order Manager"] and row.metadata["after"] == [
        "Customer Support",
        "Finance Manager",
    ]
    assert row.metadata["added"] == ["Customer Support", "Finance Manager"] and row.metadata["removed"] == [
        "Order Manager"
    ]
    assert {"staff.groups.add", "staff.groups.remove"} <= set(actions())  # the m2m trail exists as well
    assert AuditLog.objects.filter(action="staff.groups.add").first().actor_id == root.pk


def test_same_roles_are_a_no_op_without_an_audit_row(root_client, make_staff):
    target = make_staff(role="Order Manager")
    r = root_client.put(f"{BASE}/{target.public_id}/roles", {"roles": ["Order Manager"]}, format="json")
    assert r.status_code == 200 and "staff.user.roles_changed" not in actions()


@pytest.mark.parametrize(
    "bad", [["Super Admin"], ["Nonexistent"], ["Weekend on-call"], ["Order Manager", "Super Admin"]]
)
def test_only_defined_roles_can_be_assigned(bad, root_client, make_staff):
    Group.objects.create(name="Weekend on-call")
    target = make_staff(role="Order Manager")
    r = root_client.put(f"{BASE}/{target.public_id}/roles", {"roles": bad}, format="json")
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_not_assignable"
    assert list(target.groups.values_list("name", flat=True)) == ["Order Manager"]  # nothing partially applied


def test_super_admin_accounts_are_not_edited_through_roles(root_client, make_staff):
    other = make_staff(superuser=True)
    r = root_client.put(f"{BASE}/{other.public_id}/roles", {"roles": ["Order Manager"]}, format="json")
    assert r.status_code == 422 and r.json()["error"]["code"] == "super_admin_roles_not_editable"


def test_clearing_all_roles_is_allowed(root_client, make_staff):
    target = make_staff(role="Order Manager")
    r = root_client.put(f"{BASE}/{target.public_id}/roles", {"roles": []}, format="json")
    assert r.status_code == 200 and r.json()["roles"] == []


# ============================================================================ privilege escalation
@pytest.mark.parametrize("role", STAFF_ROLES)
def test_no_role_can_assign_roles_or_change_staff(role, make_staff, login):
    actor, victim = make_staff(role=role), make_staff(role="Customer Support")
    client = login(actor)
    own = f"{BASE}/{actor.public_id}/roles"
    assert client.put(own, {"roles": ["Finance Manager", "Product Manager"]}, format="json").status_code == 403
    assert (
        client.put(f"{BASE}/{victim.public_id}/roles", {"roles": ["Product Manager"]}, format="json").status_code == 403
    )
    assert client.post(f"{BASE}/{victim.public_id}/deactivate", {"reason": "x"}, format="json").status_code == 403
    assert not actor.groups.exclude(name=role).exists()


def test_a_permission_holder_cannot_delegate_by_group_editing(make_staff):
    """The m2m guard: whoever is acting must be a Super Admin to change groups / permissions."""
    manager = make_staff(role="Order Manager")
    target = make_staff()
    with (
        transaction.atomic(),
        acting_as(manager),
        pytest.raises(DjangoPermissionDenied),
    ):  # savepoint: m2m add is atomic
        target.groups.add(Group.objects.get(name="Finance Manager"))
    with transaction.atomic(), acting_as(manager), pytest.raises(DjangoPermissionDenied):
        target.user_permissions.add(Permission.objects.get(codename="rates_manual_set"))
    assert not target.groups.exists() and not target.user_permissions.exists()


def test_role_groups_cannot_be_edited_by_hand_even_by_a_super_admin(root):
    group = Group.objects.get(name="Import Manager")
    with transaction.atomic(), acting_as(root), pytest.raises(DjangoPermissionDenied):
        group.permissions.add(Permission.objects.get(codename="products_publish"))
    assert not group.permissions.filter(codename="products_publish").exists()


def test_customer_support_cannot_reach_staff_through_customer_endpoints(make_staff, login):
    support = login(make_staff(role="Customer Support"))
    staff = make_staff(role="Finance Manager")
    for suffix in ("", "/suspend", "/reactivate", "/unlock", "/revoke-sessions"):
        url = f"{API}/staff/customers/{staff.public_id}{suffix}"
        r = support.get(url) if not suffix else support.post(url, {"reason": "x"}, format="json")
        assert r.status_code == 404, suffix
    staff.refresh_from_db()
    assert staff.status == AccountStatus.ACTIVE


# ==================================================================== direct model changes + audit net
def test_direct_privilege_changes_are_audited(make_user):
    user = make_user()
    user.is_staff = True
    user.save()
    user.is_superuser = True
    user.save()
    rows = list(AuditLog.objects.filter(action="staff.user.access_changed").order_by("id"))
    assert [r.metadata["fields"] for r in rows] == [["is_staff"], ["is_superuser"]]
    assert rows[1].metadata["before"] == {"is_superuser": "False"} and rows[1].metadata["after"] == {
        "is_superuser": "True"
    }
    assert rows[0].metadata["source"] == "model_save"


def test_creating_a_privileged_account_directly_is_audited(make_user):
    plain = make_user()
    assert not AuditLog.objects.filter(
        action="staff.user.privileged_account_created", target_id=str(plain.public_id)
    ).exists()
    staff = make_user(is_staff=True)
    assert AuditLog.objects.filter(
        action="staff.user.privileged_account_created", target_id=str(staff.public_id)
    ).exists()


def test_login_style_saves_do_not_add_audit_rows_or_queries(make_staff, django_assert_num_queries):
    user = make_staff(role="Order Manager")
    before = AuditLog.objects.count()
    with django_assert_num_queries(1):  # only the UPDATE: no snapshot query on the hot path
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
    assert AuditLog.objects.count() == before


# ============================================================================ Django Admin parity
def _request(user, method="get"):
    request = getattr(RequestFactory(), method)("/")
    request.user = user
    return request


def test_group_admin_is_super_admin_only(make_staff, root):
    ga = admin.site._registry[Group]
    reader = adhoc(make_staff, "auditlog_view")
    sneaky = make_staff()
    sneaky.user_permissions.add(*Permission.objects.filter(content_type__app_label="auth", content_type__model="group"))
    for user in (reader, sneaky, make_staff(role="Order Manager")):
        request = _request(user)
        assert not ga.has_module_permission(request) and not ga.has_change_permission(request)
        assert not ga.has_add_permission(request) and not ga.has_delete_permission(request)
    request = _request(root)
    assert ga.has_module_permission(request) and ga.has_add_permission(request)


def test_role_groups_are_read_only_in_group_admin_but_adhoc_groups_are_editable(root):
    ga = admin.site._registry[Group]
    request = _request(root)
    role, adhoc_group = Group.objects.get(name="Order Manager"), Group.objects.create(name="Temp")
    assert not ga.has_change_permission(request, role) and not ga.has_delete_permission(request, role)
    assert ga.has_change_permission(request, adhoc_group) and ga.has_delete_permission(request, adhoc_group)


def test_group_admin_changes_are_attributed_and_audited(root, client):
    client.force_login(root)
    created = client.post("/admin/auth/group/add/", {"name": "Auditors-temp", "permissions": []})
    assert created.status_code == 302
    group = Group.objects.get(name="Auditors-temp")
    perm = Permission.objects.get(content_type__app_label="accounts", codename="auditlog_view")
    changed = client.post(
        f"/admin/auth/group/{group.pk}/change/", {"name": "Auditors-renamed", "permissions": [perm.pk]}
    )
    assert changed.status_code == 302
    deleted = client.post(f"/admin/auth/group/{group.pk}/delete/", {"post": "yes"})
    assert deleted.status_code == 302
    assert {"staff.group.created", "staff.group.renamed", "staff.group.deleted", "staff.role.permissions_add"} <= set(
        actions()
    )
    mine = [
        r
        for r in AuditLog.objects.filter(action="staff.role.permissions_add")
        if r.metadata["group"] == "Auditors-renamed"
    ]
    assert len(mine) == 1 and mine[0].actor_id == root.pk and mine[0].metadata["via_sync"] is False
    assert AuditLog.objects.get(action="staff.group.deleted").metadata["group"] == "Auditors-renamed"


def test_role_group_cannot_be_changed_in_group_admin_even_by_post(root, client):
    client.force_login(root)
    group = Group.objects.get(name="Import Manager")
    perm = Permission.objects.get(codename="products_publish")
    r = client.post(f"/admin/auth/group/{group.pk}/change/", {"name": group.name, "permissions": [perm.pk]})
    assert r.status_code in (302, 403) and not group.permissions.filter(codename="products_publish").exists()


def test_user_admin_blocks_removing_the_last_active_super_admin(root):
    ua = admin.site._registry[User]
    root.is_superuser = False
    with pytest.raises(DjangoPermissionDenied):
        ua._refuse_removing_last_super_admin(root)
    root.is_superuser, root.status = True, AccountStatus.SUSPENDED
    with pytest.raises(DjangoPermissionDenied):
        ua._refuse_removing_last_super_admin(root)
    root.status = AccountStatus.ACTIVE
    ua._refuse_removing_last_super_admin(root)  # unchanged: fine


def test_user_admin_status_is_read_only_on_your_own_account(root, make_staff):
    ua = admin.site._registry[User]
    other = make_staff(role="Order Manager")
    assert "status" in ua.get_readonly_fields(_request(root), root)
    assert "status" not in ua.get_readonly_fields(_request(root), other)
    assert isinstance(ua, UserAdmin)


def test_admin_password_change_is_audited_and_ends_sessions(root, make_staff, client):
    target = make_staff(role="Order Manager")
    UserSession.objects.create(user=target)
    client.force_login(root)
    r = client.post(
        f"/admin/accounts/user/{target.pk}/password/",
        {"password1": "N3w-Correct-Horse-7z", "password2": "N3w-Correct-Horse-7z"},
    )
    assert r.status_code == 302
    row = AuditLog.objects.get(action="staff.user.password_set_by_admin")
    assert (
        row.target_id == str(target.public_id) and row.actor_id == root.pk and row.metadata["target_is_staff"] is True
    )
    assert "N3w-Correct" not in json.dumps(row.metadata)
    assert not UserSession.objects.filter(user=target, revoked_at__isnull=True).exists()


def test_admin_user_changes_do_not_double_audit(root, make_staff, client):
    target = make_staff(role="Order Manager")
    client.force_login(root)
    ua = admin.site._registry[User]
    request = _request(root, "post")
    form = type("F", (), {"changed_data": ["status"], "initial": {"status": "active"}})()
    target.status = AccountStatus.SUSPENDED
    ua.save_model(request, target, form, change=True)
    assert len(actions("staff.user.access_changed")) == 1  # the admin's row only, not the model-save safety net too
    assert Permission.objects.count() and timezone.now()
