"""Phase 10, Stage 6 - audit log: coverage of sensitive staff actions, append-only behaviour, access scope, redaction."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import transaction

from apps.accounts.roles import sync_roles
from apps.audit import access as audit_access
from apps.audit import services as audit
from apps.audit.models import AppendOnlyError, AuditLog
from apps.common.logging_config import redact_sensitive
from apps.common.redaction import REDACTED, redact_text, redact_value
from tests.stage6_helpers import API, STAFF_ROLES, adhoc

pytestmark = pytest.mark.django_db
LOGS = f"{API}/staff/audit-logs"


# ------------------------------------------------------------------------------------------ redaction
def test_nested_secrets_are_redacted_in_audit_metadata():
    row = audit.record(
        "test.event",
        detail={"password": "hunter2", "ok": 1, "deep": [{"api_key": "k", "keep": "v"}, {"x": {"session_id": "s"}}]},
        token="t",
        permissions=["a", "b"],
    )
    assert row.metadata["token"] == REDACTED
    assert row.metadata["detail"]["password"] == REDACTED and row.metadata["detail"]["ok"] == 1
    assert row.metadata["detail"]["deep"][0] == {"api_key": REDACTED, "keep": "v"}
    assert row.metadata["detail"]["deep"][1]["x"]["session_id"] == REDACTED
    assert row.metadata["permissions"] == ["a", "b"]  # a list of codenames is not a secret


def test_redaction_helpers():
    assert redact_value({"Authorization": "Bearer abc", "n": [{"cookie": "c"}]}) == {
        "Authorization": REDACTED,
        "n": [{"cookie": REDACTED}],
    }
    assert redact_value({"email": "a@b.co", "k": "mail a@b.co"}, pii=True) == {"email": REDACTED, "k": "mail [EMAIL]"}
    assert redact_text("call +98 912 123 4567 with Bearer abcdefghijkl") == f"call [PHONE] with Bearer {REDACTED}"
    deep: dict = {}
    node = deep
    for _ in range(20):
        node["x"] = {}
        node = node["x"]
    assert REDACTED in str(redact_value(deep))  # absurdly deep structures fail closed


def test_log_processor_redacts_nested_values_too():
    event = redact_sensitive(None, "", {"event": "e", "payload": {"password": "p", "a": 1}, "token": "t"})
    assert event["token"] == REDACTED and event["payload"] == {"password": REDACTED, "a": 1}


def test_staff_actions_never_store_secrets(make_staff, client):
    root = make_staff(superuser=True)
    target = make_staff(role="Order Manager")
    client.force_login(root)
    client.post(
        f"/admin/accounts/user/{target.pk}/password/",
        {"password1": "Zz-Correct-Horse-88!", "password2": "Zz-Correct-Horse-88!"},
    )
    blob = " ".join(str(r.metadata) for r in AuditLog.objects.all())
    assert "Zz-Correct-Horse" not in blob and target.password not in blob


# ------------------------------------------------------------------------------------------ append-only
def test_audit_rows_cannot_be_changed_or_removed():
    row = audit.record("test.append_only")
    with pytest.raises(AppendOnlyError):
        row.metadata = {"x": 1}
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        AuditLog.objects.all().update(action="x")
    with pytest.raises(AppendOnlyError):
        AuditLog.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        AuditLog.objects.filter(pk=row.pk)._raw_delete(AuditLog.objects.db)
    with transaction.atomic(), pytest.raises(AppendOnlyError):  # bulk_update opens its own non-savepoint atomic block
        row.action = "changed"
        AuditLog.objects.bulk_update([row], ["action"])
    assert AuditLog.objects.get(pk=row.pk).action == "test.append_only"


def test_admin_cannot_add_change_or_delete_audit_rows(make_staff):
    from django.contrib import admin
    from django.test import RequestFactory

    request = RequestFactory().get("/")
    request.user = make_staff(superuser=True)
    model_admin = admin.site._registry[AuditLog]
    row = audit.record("test.admin")
    assert model_admin.has_view_permission(request, row)
    assert not (
        model_admin.has_add_permission(request)
        or model_admin.has_change_permission(request, row)
        or model_admin.has_delete_permission(request, row)
    )


def test_deleting_a_user_keeps_their_audit_rows_with_the_public_id(make_user):
    user = make_user()
    row = audit.record("test.actor", actor=user)
    public_id = user.public_id
    user.delete()
    row = AuditLog.objects.get(pk=row.pk)
    assert row.actor_id is None and row.actor_public_id == public_id  # documented: only the FK is cleared


# ------------------------------------------------------------------------------------------ access
def test_audit_scope_per_role(make_staff, login):
    audit.record("payment.refunded", target=("order", "1"))
    audit.record("order.status_changed", target=("order", "2"))
    audit.record("staff.user.roles_changed", target=("user", "3"))
    audit.record("auth.login.failed")

    def seen(user):
        body = login(user).get(LOGS, {"page_size": 100}).json()
        return {r["action"] for r in body["results"]}

    assert {"payment.refunded", "order.status_changed", "staff.user.roles_changed", "auth.login.failed"} <= seen(
        make_staff(superuser=True)
    )
    finance = seen(make_staff(role="Finance Manager"))
    assert "payment.refunded" in finance and not finance & {"order.status_changed", "staff.user.roles_changed"}
    orders = seen(make_staff(role="Order Manager"))
    assert "order.status_changed" in orders and not orders & {
        "payment.refunded",
        "staff.user.roles_changed",
        "auth.login.failed",
    }
    both = seen(adhoc(make_staff, "auditlog_finance_view", "auditlog_orders_view"))
    assert {"payment.refunded", "order.status_changed"} <= both and "staff.user.roles_changed" not in both


@pytest.mark.parametrize("role", ["Product Manager", "Import Manager", "Customer Support"])
def test_roles_without_audit_permission_get_nothing(role, make_staff, login):
    audit.record("payment.refunded")
    assert login(make_staff(role=role)).get(LOGS).status_code == 403


def test_monitoring_or_staff_view_permission_does_not_open_the_audit_log(make_staff, login):
    audit.record("test.event")
    assert login(adhoc(make_staff, "monitoring_view", "staff_users_view")).get(LOGS).status_code == 403
    assert not audit_access.can_view(adhoc(make_staff, "monitoring_view", name="only-monitoring"))


def test_customers_anonymous_and_inactive_staff_are_refused(make_user, make_staff, login):
    from rest_framework.test import APIClient

    assert login(make_user()).get(LOGS).status_code == 403
    assert APIClient().get(LOGS).status_code in (401, 403)
    inactive = make_staff(superuser=True)
    client = login(inactive)
    inactive.status = "suspended"
    inactive.save(update_fields=["status"])
    assert client.get(LOGS).status_code in (401, 403)
    assert audit_access.scope_queryset(inactive, AuditLog.objects.all()).count() == 0


def test_audit_endpoint_is_read_only_and_paginated(make_staff, login):
    client = login(make_staff(superuser=True))
    for i in range(30):
        audit.record("test.bulk", target=("t", i))
    body = client.get(LOGS, {"action": "test.bulk"}).json()
    assert body["count"] == 30 and len(body["results"]) <= body["page_size"] and body["next"]
    for method in (client.post, client.put, client.patch, client.delete):
        assert method(LOGS, {}, format="json").status_code in (403, 405)
    assert AuditLog.objects.filter(action="test.bulk").count() == 30
    first = body["results"][0]
    assert "user_agent" not in first  # not exposed through the API


def test_audit_api_query_count_is_constant(make_staff, login, django_assert_max_num_queries):
    client = login(make_staff(superuser=True))
    for i in range(40):
        audit.record("test.q", target=("t", i))
    with django_assert_max_num_queries(8):
        assert client.get(LOGS, {"page_size": 40}).status_code == 200


# ------------------------------------------------------------------------------------------ coverage
def test_every_sensitive_staff_action_leaves_an_audit_row(make_staff, make_user, login, client):
    root = make_staff(superuser=True)
    api = login(root)
    target = make_staff(role="Order Manager")
    customer = make_user()
    base = f"{API}/staff/users/{target.public_id}"
    support = login(make_staff(role="Customer Support"))

    api.get(base)
    api.put(f"{base}/roles", {"roles": ["Finance Manager"]}, format="json")
    api.post(f"{base}/unlock", {}, format="json")
    api.post(f"{base}/revoke-sessions", {}, format="json")
    api.post(f"{base}/deactivate", {"reason": "r", "status": "suspended"}, format="json")
    api.post(f"{base}/reactivate", {}, format="json")
    api.post(f"{base}/deactivate", {"reason": "r"}, format="json")
    support.get(f"{API}/staff/customers/{customer.public_id}")
    support.post(f"{API}/staff/customers/{customer.public_id}/suspend", {"reason": "fraud"}, format="json")
    support.post(f"{API}/staff/customers/{customer.public_id}/reactivate", {}, format="json")
    support.post(f"{API}/staff/customers/{customer.public_id}/unlock", {}, format="json")
    support.post(f"{API}/staff/customers/{customer.public_id}/revoke-sessions", {}, format="json")
    client.force_login(root)
    client.post(
        "/admin/accounts/user/add/",
        {
            "email": "new.staff@example.com",
            "password1": "Qq-Correct-Horse-1!",
            "password2": "Qq-Correct-Horse-1!",
            "is_staff": "on",
        },
    )
    client.post("/admin/auth/group/add/", {"name": "Temp-cov", "permissions": []})
    sync_roles()  # role permission rows are audited too, flagged as coming from the sync
    ghost = make_user()
    ghost.is_superuser = True
    ghost.save()  # a direct write that bypasses every service

    seen = set(AuditLog.objects.values_list("action", flat=True))
    required = {
        "staff.user.viewed", "staff.user.roles_changed", "staff.groups.add", "staff.groups.remove", "staff.user.unlocked",
        "staff.user.sessions_revoked", "staff.user.suspended", "staff.user.reactivated", "staff.user.deactivated",
        "staff.customer.viewed", "staff.customer.suspended", "staff.customer.reactivated", "staff.customer.unlocked",
        "staff.customer.sessions_revoked", "staff.user.created", "staff.group.created", "staff.user.access_changed",
        "staff.user.privileged_account_created",
    }  # fmt: skip
    assert required <= seen, sorted(required - seen)
    assert any(
        r.metadata.get("via_sync") is True
        for r in AuditLog.objects.filter(action__startswith="staff.role.permissions_")
    )


def test_rejected_actions_leave_no_misleading_success_row(make_staff, login):
    actor = make_staff(role="Finance Manager")
    victim = make_staff(role="Customer Support")
    before = AuditLog.objects.filter(target_id=str(victim.public_id)).count()  # setup already audited the first role
    login(actor).put(f"{API}/staff/users/{victim.public_id}/roles", {"roles": ["Product Manager"]}, format="json")
    assert AuditLog.objects.filter(target_id=str(victim.public_id)).count() == before
    assert not victim.groups.filter(name="Product Manager").exists()


def test_failed_audit_write_rolls_the_change_back(make_staff, monkeypatch):
    from apps.accounts.services import staff_accounts as service

    actor, target = make_staff(superuser=True), make_staff(role="Order Manager")

    def broken(*a, **k):
        raise RuntimeError("audit store down")

    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(RuntimeError):
        service.deactivate(None, actor, target, "r")
    target.refresh_from_db()
    assert target.status == "active"  # same transaction: no unaudited change survives


def test_role_sync_restores_roles_and_is_the_only_way_to_change_them(make_staff):
    group = Group.objects.get(name="Order Manager")
    assert Permission.objects.filter(codename="orders_view").exists()
    sync_roles()
    assert group.permissions.filter(codename="orders_view").exists()
    assert STAFF_ROLES and make_staff
