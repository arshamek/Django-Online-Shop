"""
Phase 10, Stage 2 - administration foundation: new permissions and roles, publish / manual-rate gates, scoped audit
visibility, transactional audit, UserAdmin / group hardening, internal support notes, read-only admin registrations.
All numbers and names are synthetic.
"""

import json
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.management import call_command
from django.db import transaction
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import AccountStatus, User
from apps.accounts.roles import ROLE_PERMISSIONS, sync_roles
from apps.audit import access as audit_access
from apps.audit import services as audit
from apps.audit.actor import acting_as
from apps.audit.models import AuditLog
from apps.catalog.models import Product, ProductStatus
from apps.catalog.services import publishing
from apps.common.exceptions import BusinessRuleViolation
from apps.currencies.models import ExchangeRate
from apps.currencies.services import manual
from apps.support import services as support
from apps.support.models import AppendOnlyError, SupportNote
from tests import catalog_factories as f
from tests.phase7_helpers import API, make_address, make_product, new_checkout, place_order, put_in_cart, setup_shop

pytestmark = pytest.mark.django_db


# --------------------------------------------------------------------------------------------- helpers
def adhoc(make_staff, *codenames, name=None):
    """Staff user whose only permissions are `codenames` (a separate, ad-hoc group)."""
    group = Group.objects.create(name=name or f"adhoc-{'-'.join(codenames)}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


def actions_of(client, prefix=None):
    params = {"action": prefix} if prefix else {}
    response = client.get(f"{API}/staff/audit-logs", params, format="json")
    return response, {
        row["action"] for row in response.json().get("results", [])
    } if response.status_code == 200 else set()


@pytest.fixture
def customer(make_user):
    return make_user()


@pytest.fixture
def support_agent(make_staff, login):
    return login(make_staff(role="Customer Support"))


def buy_order(make_user, login):
    """A real (unpaid) order for a fresh customer -> (customer, Order)."""
    from apps.orders.models import Order

    setup_shop()
    buyer = make_user()
    client = login(buyer)
    _, (variant,) = make_product({"amount": "1000"})
    put_in_cart(client, variant)
    response = place_order(client, new_checkout(client, make_address(buyer)), key=f"k-{timezone.now().timestamp()}")
    assert response.status_code == 201, response.content
    return buyer, client, Order.objects.get(public_id=response.json()["orders"][0]["id"])


# ------------------------------------------------------------------------------------- roles / matrix
def test_new_permissions_exist_in_the_database():
    codenames = set(Permission.objects.filter(content_type__app_label="accounts").values_list("codename", flat=True))
    assert {
        "products_publish", "rates_manual_set", "support_notes_view", "support_notes_manage",
        "auditlog_finance_view", "auditlog_orders_view", "dashboard_view", "reports_view", "monitoring_view",
    } <= codenames  # fmt: skip


def test_role_matrix_decisions():
    p = ROLE_PERMISSIONS
    assert "products_publish" in p["Product Manager"] and "products_publish" not in p["Import Manager"]
    assert not any("rates_manual_set" in perms for perms in p.values()), "manual rates are not part of any role"
    assert not any("auditlog_view" in perms for perms in p.values()), "the full audit log is Super Admin only"
    assert "auditlog_finance_view" in p["Finance Manager"] and "auditlog_orders_view" in p["Order Manager"]
    assert not any(c.startswith("auditlog") for c in p["Customer Support"])
    assert {"support_notes_view", "support_notes_manage"} <= set(p["Customer Support"])
    for role in ("Product Manager", "Import Manager", "Finance Manager", "Order Manager"):
        assert not any(c.startswith("support_notes") for c in p[role])


def test_database_groups_match_the_role_definitions():
    for role, codenames in ROLE_PERMISSIONS.items():
        assert set(Group.objects.get(name=role).permissions.values_list("codename", flat=True)) == set(codenames)


# ------------------------------------------------------------------------------------ publish gate
@pytest.fixture
def draft_product():
    return f.product(status=ProductStatus.DRAFT)


def test_service_refuses_publishing_without_the_permission(make_staff, draft_product):
    with pytest.raises(PermissionDenied):
        publishing.change_status(draft_product, "active", actor=make_staff(role="Import Manager"))
    draft_product.refresh_from_db()
    assert draft_product.status == ProductStatus.DRAFT
    # non-publishing changes and system callers are unaffected
    publishing.change_status(draft_product, "in_review", actor=make_staff(role="Import Manager"))
    publishing.change_status(draft_product, "active")  # actor=None: system path
    assert Product.objects.get(pk=draft_product.pk).status == ProductStatus.ACTIVE


def test_catalog_status_endpoint_needs_products_publish_to_activate(make_staff, login, draft_product):
    editor = login(adhoc(make_staff, "catalog_manage"))
    url = f"{API}/staff/products/{draft_product.public_id}/status"
    assert editor.post(url, {"status": "active"}, format="json").status_code == 403
    assert editor.post(url, {"status": "in_review"}, format="json").status_code == 200
    manager = login(make_staff(role="Product Manager"))
    ok = manager.post(url, {"status": "active"}, format="json")
    assert ok.status_code == 200 and ok.data["status"] == "active"
    event = AuditLog.objects.filter(
        action="catalog.product.status_changed", target_id=str(draft_product.public_id)
    ).latest("id")
    assert event.metadata["after"] == "active"


def test_import_manager_cannot_publish_but_product_manager_can_reach_the_endpoint(make_staff, login):
    url = f"{API}/staff/imports/products/00000000-0000-4000-8000-000000000000/publish"
    assert login(make_staff(role="Import Manager")).post(url).status_code == 403
    assert login(make_staff(role="Product Manager")).post(url).status_code == 404  # allowed in; id does not exist


def test_product_admin_hides_activate_and_locks_status(make_staff):
    ma = admin.site._registry[Product]
    editor = adhoc(make_staff, "catalog_manage")
    assert "activate" not in ma.get_actions(request_for(editor))
    assert "activate" in ma.get_actions(request_for(make_staff(role="Product Manager")))
    assert {"status", "published_at"} <= set(ma.get_readonly_fields(request_for(editor)))


def test_product_admin_activation_is_gated_and_audited(make_staff, monkeypatch, draft_product):
    ma = admin.site._registry[Product]
    seen = []
    monkeypatch.setattr(ma, "message_user", lambda *a, **k: seen.append(a[1]))
    qs = Product.objects.filter(pk=draft_product.pk)
    ma._change_status(request_for(adhoc(make_staff, "catalog_manage")), qs, "active")
    assert seen and Product.objects.get(pk=draft_product.pk).status == ProductStatus.DRAFT
    ma._change_status(request_for(make_staff(role="Product Manager")), qs, "active")
    assert Product.objects.get(pk=draft_product.pk).status == ProductStatus.ACTIVE
    assert AuditLog.objects.filter(action="catalog.product.status_changed", metadata__via="django_admin").exists()


# --------------------------------------------------------------------------------- manual rate gate
def test_manual_rate_service_refuses_actors_without_the_permission(make_staff):
    for actor in (None, make_staff(role="Finance Manager"), make_staff(role="Product Manager")):
        with pytest.raises(PermissionDenied):
            manual.set_manual_rate(base="USD", quote="IRR", rate="500000", actor=actor, note="why")
    assert not ExchangeRate.objects.filter(is_manual=True).exists()


def test_manual_rate_endpoint_and_admin_need_rates_manual_set(make_staff, login):
    finance = make_staff(role="Finance Manager")
    body = {"base": "USD", "rate": "500000", "note": "why"}
    assert login(finance).post(f"{API}/staff/currencies/rates", body, format="json").status_code == 403
    assert login(finance).get(f"{API}/staff/currencies/rates").status_code == 200  # reviewing stays with Finance
    ma = admin.site._registry[ExchangeRate]
    assert not ma.has_add_permission(request_for(finance))
    assert ma.has_add_permission(
        request_for(adhoc(make_staff, "pricing_manage", "rates_manual_set", name="rate-admin"))
    )
    assert ma.has_add_permission(request_for(make_staff(superuser=True)))


# ----------------------------------------------------------------------------------- audit scoping
def seed_audit():
    for action in (
        "payment.captured", "payment_provider.updated", "refund.opened", "pricing.reprice", "currencies.manual_rate_set",
        "order.status_changed", "shipment.status", "staff.customer.viewed", "support.note.created",
    ):  # fmt: skip
        audit.record(action, target=("probe", action))


FINANCE_ONLY = {
    "payment.captured",
    "payment_provider.updated",
    "refund.opened",
    "pricing.reprice",
    "currencies.manual_rate_set",
}
ORDERS_ONLY = {"order.status_changed", "shipment.status"}


def test_finance_manager_sees_only_finance_events(make_staff, login):
    seed_audit()
    response, seen = actions_of(login(make_staff(role="Finance Manager")))
    assert response.status_code == 200
    assert FINANCE_ONLY <= seen and not (seen & (ORDERS_ONLY | {"staff.customer.viewed", "support.note.created"}))
    assert not any(a.startswith(("staff.", "support.", "order.", "shipment.")) for a in seen)


def test_order_manager_sees_only_order_and_shipment_events(make_staff, login):
    seed_audit()
    response, seen = actions_of(login(make_staff(role="Order Manager")))
    assert response.status_code == 200
    assert ORDERS_ONLY <= seen and not (seen & FINANCE_ONLY)
    assert not any(a.startswith(("staff.", "support.", "payment", "refund", "pricing", "currencies")) for a in seen)


def test_super_admin_sees_everything_and_support_sees_nothing(make_staff, login):
    seed_audit()
    _, seen = actions_of(login(make_staff(superuser=True)))
    assert (FINANCE_ONLY | ORDERS_ONLY | {"staff.customer.viewed", "support.note.created"}) <= seen
    response, _ = actions_of(login(make_staff(role="Customer Support")))
    assert response.status_code == 403
    assert actions_of(login(make_staff(role="Product Manager")))[0].status_code == 403


def test_query_parameters_cannot_widen_the_scope(make_staff, login):
    seed_audit()
    finance = login(make_staff(role="Finance Manager"))
    response, seen = actions_of(finance, prefix="order.")
    assert response.status_code == 200 and seen == set()
    response, seen = actions_of(finance, prefix="")
    assert not (seen & ORDERS_ONLY)
    assert finance.get(f"{API}/staff/audit-logs", {"target_id": "order.status_changed"}).json()["results"] == []


def test_scoped_user_with_two_permissions_sees_the_union(make_staff, login):
    seed_audit()
    both = login(adhoc(make_staff, "auditlog_finance_view", "auditlog_orders_view"))
    _, seen = actions_of(both)
    assert (FINANCE_ONLY | ORDERS_ONLY) <= seen and "staff.customer.viewed" not in seen


def test_audit_admin_is_scoped_on_the_server(make_staff):
    seed_audit()
    ma = admin.site._registry[AuditLog]
    finance, support_user = make_staff(role="Finance Manager"), make_staff(role="Customer Support")
    assert ma.has_module_permission(request_for(finance)) and not ma.has_module_permission(request_for(support_user))
    rows = set(ma.get_queryset(request_for(finance)).values_list("action", flat=True))
    assert FINANCE_ONLY <= rows and not (rows & ORDERS_ONLY)
    assert ma.get_queryset(request_for(support_user)).count() == 0
    assert audit_access.has_full_access(make_staff(superuser=True))
    assert not audit_access.has_full_access(finance)


# --------------------------------------------------------------------------------- transactional audit
def test_catalog_status_change_rolls_back_when_the_audit_write_fails(make_staff, login, draft_product, monkeypatch):
    manager = login(make_staff(role="Product Manager"))

    def boom(*args, **kwargs):
        raise RuntimeError("audit store down")

    monkeypatch.setattr(audit, "record", boom)
    response = manager.post(
        f"{API}/staff/products/{draft_product.public_id}/status", {"status": "in_review"}, format="json"
    )
    monkeypatch.undo()
    assert response.status_code == 500
    draft_product.refresh_from_db()
    assert draft_product.status == ProductStatus.DRAFT


def test_staff_customer_suspension_rolls_back_when_the_audit_write_fails(make_staff, customer, monkeypatch):
    from apps.accounts.services import staff as staff_service

    def boom(*args, **kwargs):
        raise RuntimeError("audit store down")

    agent = make_staff(role="Customer Support")  # created before the audit store "fails"
    monkeypatch.setattr(audit, "record", boom)
    with pytest.raises(RuntimeError):
        staff_service.suspend(None, agent, customer, "abuse")
    monkeypatch.undo()
    customer.refresh_from_db()
    assert customer.status == AccountStatus.ACTIVE


def test_order_transition_and_audit_are_one_unit(make_user, make_staff, login, monkeypatch):
    buyer, _, order = buy_order(make_user, login)
    manager = login(make_staff(role="Order Manager"))

    def boom(*args, **kwargs):
        raise RuntimeError("audit store down")

    monkeypatch.setattr(audit, "record", boom)
    failed = manager.post(
        f"{API}/staff/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "x", "confirm": True}, format="json"
    )
    monkeypatch.undo()
    assert failed.status_code == 500
    order.refresh_from_db()
    assert (
        order.status == "PENDING_PAYMENT"
        and not AuditLog.objects.filter(action="order.status_changed", target_id=str(order.public_id)).exists()
    )
    ok = manager.post(
        f"{API}/staff/orders/{order.public_id}/transition", {"to_status": "CANCELLED", "reason": "x", "confirm": True}, format="json"
    )
    assert ok.status_code == 200
    assert AuditLog.objects.filter(action="order.status_changed", target_id=str(order.public_id)).exists()


# ------------------------------------------------------------------------------- UserAdmin hardening
@pytest.fixture
def user_admin():
    return admin.site._registry[User]


@pytest.fixture
def limited_admin(make_staff):
    """A non-superuser staff member who holds every Django user permission (the dangerous combination)."""
    return adhoc(make_staff, "view_user", "add_user", "change_user", "delete_user", name="user-editors")


def test_non_superusers_cannot_create_users_or_see_staff_accounts(user_admin, limited_admin, make_staff, customer):
    super_user, other_staff = make_staff(superuser=True), make_staff(role="Finance Manager")
    request = request_for(limited_admin)
    assert not user_admin.has_add_permission(request) and user_admin.has_add_permission(request_for(super_user))
    visible = set(user_admin.get_queryset(request).values_list("pk", flat=True))
    assert customer.pk in visible and not ({super_user.pk, other_staff.pk, limited_admin.pk} & visible)
    assert user_admin.has_change_permission(request, customer)
    assert not user_admin.has_change_permission(request, other_staff) and not user_admin.has_change_permission(
        request, super_user
    )
    assert not user_admin.has_delete_permission(request, super_user)


def test_access_fields_are_read_only_unless_a_superuser_edits_someone_else(
    user_admin, limited_admin, make_staff, customer
):
    access = set(user_admin.ACCESS_FIELDS)
    assert access <= set(user_admin.get_readonly_fields(request_for(limited_admin), customer))
    boss = make_staff(superuser=True)
    assert not access & set(user_admin.get_readonly_fields(request_for(boss), customer))
    assert access <= set(user_admin.get_readonly_fields(request_for(boss), boss)), "no self-promotion / self-lockout"


def test_save_model_refuses_access_changes_from_non_superusers(user_admin, limited_admin, customer):
    form = SimpleNamespace(changed_data=["is_superuser"], initial={"is_superuser": False})
    customer.is_superuser = True
    with pytest.raises(DjangoPermissionDenied):
        user_admin.save_model(request_for(limited_admin), customer, form, True)
    assert not User.objects.get(pk=customer.pk).is_superuser


def test_superuser_access_changes_are_audited_with_before_and_after(user_admin, make_staff, customer):
    boss = make_staff(superuser=True)
    customer.status = AccountStatus.SUSPENDED
    form = SimpleNamespace(changed_data=["status"], initial={"status": AccountStatus.ACTIVE})
    user_admin.save_model(request_for(boss), customer, form, True)
    event = AuditLog.objects.get(action="staff.user.access_changed", target_id=str(customer.public_id))
    assert event.actor_id == boss.pk
    assert event.metadata["before"] == {"status": "active"} and event.metadata["after"] == {"status": "suspended"}


def test_group_assignment_needs_a_superuser_actor_and_is_audited(customer, make_staff):
    group = Group.objects.create(name="ad-hoc")
    with acting_as(make_staff(role="Customer Support")), pytest.raises(DjangoPermissionDenied), transaction.atomic():
        customer.groups.add(group)
    with acting_as(make_staff(role="Customer Support")), pytest.raises(DjangoPermissionDenied), transaction.atomic():
        customer.user_permissions.add(Permission.objects.get(codename="refunds_manage"))
    assert customer.groups.count() == 0
    boss = make_staff(superuser=True)
    with acting_as(boss):
        customer.groups.add(group)
    event = AuditLog.objects.filter(action="staff.groups.add", target_id=str(customer.public_id)).latest("id")
    assert event.actor_id == boss.pk and event.metadata["groups"] == ["ad-hoc"]


def test_reverse_side_group_changes_are_guarded_too(customer, make_staff):
    group = Group.objects.create(name="ad-hoc-2")
    with acting_as(make_staff(role="Finance Manager")), pytest.raises(DjangoPermissionDenied), transaction.atomic():
        group.user_set.add(customer)
    assert customer.groups.count() == 0


def test_role_groups_are_only_changed_by_sync_roles_and_every_change_is_audited():
    finance = Group.objects.get(name="Finance Manager")
    extra = Permission.objects.get(codename="rates_manual_set")
    with pytest.raises(DjangoPermissionDenied), transaction.atomic():
        finance.permissions.add(extra)
    with pytest.raises(DjangoPermissionDenied), transaction.atomic():
        finance.permissions.clear()
    with pytest.raises(DjangoPermissionDenied), transaction.atomic():
        extra.group_set.add(finance)  # reverse side
    assert not finance.permissions.filter(codename="rates_manual_set").exists()
    sync_roles()  # the sanctioned path still works
    assert set(finance.permissions.values_list("codename", flat=True)) == set(ROLE_PERMISSIONS["Finance Manager"])
    adhoc_group = Group.objects.create(name="bespoke")
    adhoc_group.permissions.add(extra)
    event = AuditLog.objects.filter(action="staff.role.permissions_add", metadata__group="bespoke").latest("id")
    assert event.metadata["permissions"] == ["rates_manual_set"] and event.metadata["via_sync"] is False


def test_user_deletion_from_admin_is_audited(user_admin, make_staff, customer):
    boss = make_staff(superuser=True)
    user_admin.delete_model(request_for(boss), customer)
    assert AuditLog.objects.filter(action="staff.user.deleted", actor=boss).exists()


# ------------------------------------------------------------------------------------ support notes
def test_staff_can_add_and_read_notes_and_the_audit_row_has_no_note_text(support_agent, customer):
    secret = "customer was rude about the delivery and asked about a refund"
    url = f"{API}/staff/customers/{customer.public_id}/notes"
    created = support_agent.post(url, {"body": secret}, format="json")
    assert created.status_code == 201 and created.json()["body"] == secret and created.json()["order"] is None
    listed = support_agent.get(url)
    assert listed.status_code == 200 and listed.json()["count"] == 1
    event = AuditLog.objects.get(action="support.note.created")
    assert event.metadata["length"] == len(secret) and secret not in json.dumps(event.metadata)
    assert AuditLog.objects.filter(action="support.notes.viewed", target_id=str(customer.public_id)).exists()


def test_notes_can_be_attached_to_the_customers_order_and_do_not_leak_between_customers(make_user, make_staff, login):
    buyer, _, order = buy_order(make_user, login)
    stranger = make_user()
    agent = login(make_staff(role="Customer Support"))
    posted = agent.post(f"{API}/staff/orders/{order.public_id}/notes", {"body": "call before delivery"}, format="json")
    assert posted.status_code == 201 and posted.json()["order"] == order.code
    assert posted.json()["customer_id"] == str(buyer.public_id)
    assert agent.get(f"{API}/staff/customers/{buyer.public_id}/notes").json()["count"] == 1
    assert agent.get(f"{API}/staff/orders/{order.public_id}/notes").json()["count"] == 1
    assert agent.get(f"{API}/staff/customers/{stranger.public_id}/notes").json()["count"] == 0


def test_note_endpoints_enforce_permissions(customer, make_user, make_staff, login, api_client):
    url = f"{API}/staff/customers/{customer.public_id}/notes"
    assert api_client.get(url).status_code in (401, 403)
    assert login(make_user()).get(url).status_code == 403  # a customer
    for role in ("Finance Manager", "Order Manager", "Product Manager", "Import Manager"):
        client = login(make_staff(role=role))
        assert client.get(url).status_code == 403 and client.post(url, {"body": "x"}, format="json").status_code == 403
    viewer = login(adhoc(make_staff, "support_notes_view"))
    assert viewer.get(url).status_code == 200 and viewer.post(url, {"body": "x"}, format="json").status_code == 403
    writer = login(adhoc(make_staff, "support_notes_manage"))
    assert writer.get(url).status_code == 403 and writer.post(url, {"body": "x"}, format="json").status_code == 201


def test_notes_cannot_target_staff_accounts_or_unknown_ids(support_agent, make_staff):
    staff_member = make_staff(role="Finance Manager")
    assert (
        support_agent.post(
            f"{API}/staff/customers/{staff_member.public_id}/notes", {"body": "x"}, format="json"
        ).status_code
        == 404
    )
    assert support_agent.get(f"{API}/staff/customers/00000000-0000-4000-8000-000000000000/notes").status_code == 404


def test_note_validation(support_agent, customer, make_user, make_staff):
    url = f"{API}/staff/customers/{customer.public_id}/notes"
    assert support_agent.post(url, {"body": "   "}, format="json").status_code == 400
    assert support_agent.post(url, {"body": "x" * 2001}, format="json").status_code == 400
    assert support_agent.post(url, {}, format="json").status_code == 400
    agent = make_staff(role="Customer Support")
    other = make_user()
    from apps.orders.models import Order

    with pytest.raises(BusinessRuleViolation) as excinfo:
        support.add_note(actor=agent, customer=other, body="x", order=Order(user=customer))
    assert excinfo.value.get_codes() == "order_customer_mismatch"
    with pytest.raises(BusinessRuleViolation):
        support.add_note(actor=agent, customer=make_staff(role="Finance Manager"), body="x")
    with pytest.raises(PermissionDenied):
        support.add_note(actor=make_staff(role="Finance Manager"), customer=other, body="x")
    with pytest.raises(PermissionDenied):
        support.notes_for(make_staff(role="Order Manager"), customer=other)


def test_notes_are_append_only(customer, make_staff):
    note = support.add_note(actor=make_staff(role="Customer Support"), customer=customer, body="first")
    note.body = "edited"
    with pytest.raises(AppendOnlyError):
        note.save()
    with pytest.raises(AppendOnlyError):
        note.delete()
    with pytest.raises(AppendOnlyError):
        SupportNote.objects.all().update(body="x")
    with pytest.raises(AppendOnlyError):
        SupportNote.objects.all().delete()
    assert SupportNote.objects.get(pk=note.pk).body == "first"


def test_private_notes_never_reach_customer_facing_responses(make_user, make_staff, login):
    buyer, client, order = buy_order(make_user, login)
    marker = "PRIVATE-NOTE-MARKER-7731"
    login(make_staff(role="Customer Support")).post(
        f"{API}/staff/orders/{order.public_id}/notes", {"body": marker}, format="json"
    )
    for path in (
        "/me",
        "/orders",
        f"/orders/{order.code}",
        f"/orders/{order.code}/history",
        f"/orders/{order.code}/tracking",
    ):
        response = client.get(f"{API}{path}")
        assert response.status_code == 200, path
        assert marker not in response.content.decode(), path
    assert client.get(f"{API}/staff/customers/{buyer.public_id}/notes").status_code == 403


def test_support_note_admin_permissions(make_staff):
    ma = admin.site._registry[SupportNote]
    reader, writer = adhoc(make_staff, "support_notes_view"), make_staff(role="Customer Support")
    assert ma.has_module_permission(request_for(reader)) and not ma.has_add_permission(request_for(reader))
    assert ma.has_add_permission(request_for(writer))
    assert not ma.has_change_permission(request_for(writer)) and not ma.has_delete_permission(request_for(writer))
    assert not ma.has_module_permission(request_for(make_staff(role="Finance Manager")))


def test_support_note_admin_saves_through_the_audit_trail(make_staff, customer):
    ma = admin.site._registry[SupportNote]
    agent = make_staff(role="Customer Support")
    form = ma.get_form(request_for(agent))(data={"customer": customer.pk, "body": " admin note "})
    assert form.is_valid(), form.errors
    obj = form.save(commit=False)
    ma.save_model(request_for(agent), obj, form, False)
    assert SupportNote.objects.get(pk=obj.pk).author_public_id == agent.public_id and obj.body == "admin note"
    assert AuditLog.objects.filter(action="support.note.created", metadata__via="django_admin").exists()
    staff_target = ma.get_form(request_for(agent))(
        data={"customer": make_staff(role="Finance Manager").pk, "body": "x"}
    )
    assert not staff_target.is_valid()


# ----------------------------------------------------------------------- admin registrations / schema
def test_import_center_and_procurement_admin_are_read_only_and_permissioned(make_staff):
    from apps.imports.models import ImportJob, ImportLog
    from apps.orders.models import ProcurementRecord
    from apps.product_sources.models import ExternalProduct

    importer, finance = make_staff(role="Import Manager"), make_staff(role="Finance Manager")
    for model in (ImportJob, ImportLog, ExternalProduct):
        ma = admin.site._registry[model]
        assert ma.has_module_permission(request_for(importer)) and not ma.has_module_permission(request_for(finance))
        assert not (ma.has_add_permission(request_for(importer)) or ma.has_change_permission(request_for(importer)) or ma.has_delete_permission(request_for(importer)))  # fmt: skip
    procurement = admin.site._registry[ProcurementRecord]
    assert procurement.has_module_permission(request_for(finance)) and not procurement.has_module_permission(
        request_for(importer)
    )
    assert not procurement.has_change_permission(request_for(finance)) and not procurement.has_delete_permission(
        request_for(finance)
    )


def test_migrations_are_in_sync_with_the_models():
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)  # SystemExit(1) when a migration is missing
