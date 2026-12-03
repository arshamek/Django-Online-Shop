"""Phase 10, Stage 4 - Translation Center: list, gaps, side-by-side detail, approve / reject, bulk approve, history, admin."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.test import RequestFactory
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.catalog.models import Product, ProductTranslation
from apps.translations.models import TranslationJob
from tests import catalog_factories as f
from tests.phase7_helpers import API

pytestmark = pytest.mark.django_db
BASE = f"{API}/staff/translations"
UNKNOWN = "00000000-0000-4000-8000-000000000000"


def adhoc(make_staff, *codenames):
    group = Group.objects.create(name=f"adhoc4t-{'-'.join(codenames)}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


@pytest.fixture
def manager(make_staff, login):
    return login(make_staff(role="Product Manager"))


@pytest.fixture
def editor(make_staff, login):
    return login(adhoc(make_staff, "catalog_manage"))


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


def translated(slug="tr-1", en_status="machine", en_origin="machine", **en):
    """fa (source) + en row with the given status."""
    product = f.product(slug, names={"fa": "کفش ورزشی"})
    ProductTranslation.objects.filter(product=product, language="fa").update(
        description="توضیح کامل", short_description="کوتاه"
    )
    row = ProductTranslation.objects.create(
        product=product,
        language="en",
        name=en.pop("name", "Sports shoe"),
        status=en_status,
        origin=en_origin,
        provider="fake",
        model="m1",
        **en,
    )
    return product, row


# ------------------------------------------------------------------------------------------- listing
def test_items_list_filters_and_pagination(manager):
    p1, r1 = translated("a-shoe", name="Alpha shoe")
    p2, r2 = translated("b-bag", en_status="approved", en_origin="human", name="Beta bag")
    ProductTranslation.objects.create(product=p2, language="tr", name="Çanta", status="needs_review", origin="machine")

    def rows(**params):
        r = manager.get(f"{BASE}/items", params)
        assert r.status_code == 200, r.content
        return {(x["slug"], x["language"]) for x in r.json()["results"]}

    assert rows() == {("a-shoe", "fa"), ("a-shoe", "en"), ("b-bag", "fa"), ("b-bag", "en"), ("b-bag", "tr")}
    assert rows(language="en") == {("a-shoe", "en"), ("b-bag", "en")}
    assert rows(status="approved") == {("b-bag", "en")} and rows(status="needs_review") == {("b-bag", "tr")}
    assert rows(origin="machine") == {("a-shoe", "en"), ("b-bag", "tr")}
    assert rows(product="a-shoe") == {("a-shoe", "fa"), ("a-shoe", "en")}
    assert rows(product=str(p2.public_id), language="tr") == {("b-bag", "tr")}
    assert rows(q="alpha") == {("a-shoe", "en")}
    today = timezone.localdate().isoformat()
    assert len(rows(updated_from=today, updated_to=today)) == 5 and rows(updated_to="2000-01-01") == set()
    ProductTranslation.objects.filter(pk=r1.pk).update(updated_at=timezone.now() - timezone.timedelta(days=40))
    assert ("a-shoe", "en") not in rows(updated_from=today)
    page = manager.get(f"{BASE}/items", {"page_size": 2}).json()
    assert len(page["results"]) == 2 and page["next"] and page["count"] == 5
    row = manager.get(f"{BASE}/items", {"language": "en", "product": "a-shoe"}).json()["results"][0]
    assert row["is_source_language"] is False and row["origin"] == "machine" and row["provider"] == "fake"
    for bad in ({"language": "xx"}, {"status": "bogus"}, {"origin": "bogus"}, {"updated_from": "nope"}):
        assert manager.get(f"{BASE}/items", bad).status_code == 400, bad


def test_translation_center_is_not_open_to_other_roles(make_staff, login):
    for role in ("Finance Manager", "Order Manager", "Customer Support", "Import Manager"):
        client = login(make_staff(role=role))
        for path in ("/items", "/gaps?language=en", "/languages", f"/items/{UNKNOWN}/en"):
            assert client.get(f"{BASE}{path}").status_code == 403, (role, path)


# ----------------------------------------------------------------------------------------------- gaps
def test_gaps_missing_incomplete_and_needs_attention(manager):
    has_en, _ = translated("has-en", description="Full", short_description="Short")
    f.product("no-en", names={"fa": "بدون انگلیسی"})
    f.product("en-source", names={"en": "English source"}, source_language="en")
    partial, row = translated("partial", en_status="human", en_origin="human")
    ProductTranslation.objects.filter(pk=row.pk).update(description="", short_description="")
    stale, _ = translated("stale-one", en_status="stale", description="Full", short_description="Short")

    def gaps(kind, language="en"):
        r = manager.get(f"{BASE}/gaps", {"language": language, "kind": kind})
        assert r.status_code == 200, r.content
        return {x["slug"]: x for x in r.json()["results"]}

    missing = gaps("missing")
    assert (
        set(missing) == {"no-en"}
        and missing["no-en"]["can_translate"] is True
        and missing["no-en"]["problem"] == "missing"
    )
    assert "en-source" not in missing  # English is already its source language
    assert set(gaps("missing", "ar")) >= {"has-en", "no-en", "partial", "stale-one"}
    assert set(gaps("incomplete")) == {"partial"}
    attention = gaps("needs_attention")
    assert set(attention) == {"has-en", "stale-one"} and attention["stale-one"]["status"] == "stale"
    assert manager.get(f"{BASE}/gaps", {"language": "en", "kind": "bogus"}).status_code == 400
    assert manager.get(f"{BASE}/gaps", {"kind": "missing"}).status_code == 400


def test_a_product_without_source_text_cannot_be_translated(manager):
    product = Product.objects.create(slug="empty-source", brand=f.brand(), category=f.category())
    r = manager.get(f"{BASE}/gaps", {"language": "en"}).json()["results"]
    assert {x["slug"]: x["can_translate"] for x in r}["empty-source"] is False and product.pk


# --------------------------------------------------------------------------------------------- detail
def test_detail_shows_original_and_translation_side_by_side(manager, editor):
    product, row = translated("side", name="Sports shoe", description="Full description")
    TranslationJob.objects.create(
        entity_type="product",
        entity_id=product.pk,
        target_language="en",
        status="failed",
        error_code="provider_unavailable",
        attempts=2,
    )
    data = manager.get(f"{BASE}/items/{product.public_id}/en").json()
    assert (
        data["original"]["language"] == "fa"
        and data["original"]["name"] == "کفش ورزشی"
        and data["original"]["description"] == "توضیح کامل"
    )
    assert data["translation"]["name"] == "Sports shoe" and data["translation"]["description"] == "Full description"
    assert data["translation"]["status"] == "machine" and data["translation"]["machine_generated"] is True
    assert data["translation"]["human_reviewed"] is False and data["translation"]["source_hash_matches"] is False
    assert data["groups"]["row"] == {"origin": "machine", "status": "machine"}
    assert data["latest_job"]["status"] == "failed" and data["latest_job"]["error_code"] == "provider_unavailable"
    assert (
        data["can_approve"] is True
        and editor.get(f"{BASE}/items/{product.public_id}/en").json()["can_approve"] is False
    )
    missing = manager.get(f"{BASE}/items/{product.public_id}/ar").json()
    assert missing["translation"] is None and missing["original"] is not None
    assert manager.get(f"{BASE}/items/{product.public_id}/fa").json()["is_source_language"] is True
    assert manager.get(f"{BASE}/items/{UNKNOWN}/en").status_code == 404
    assert manager.get(f"{BASE}/items/{product.public_id}/xx").status_code == 400
    ProductTranslation.objects.filter(pk=row.pk).update(status="approved", origin="human")
    assert manager.get(f"{BASE}/items/{product.public_id}/en").json()["translation"]["human_reviewed"] is True


def test_a_matching_source_hash_marks_the_translation_current(manager):
    from apps.translations.services import entities

    product, row = translated("hash")
    ProductTranslation.objects.filter(pk=row.pk).update(
        source_text_hash=entities.ADAPTERS["product"].load(product.pk).source_hash
    )
    assert manager.get(f"{BASE}/items/{product.public_id}/en").json()["translation"]["source_hash_matches"] is True


# --------------------------------------------------------------------------------------- approve / reject
def test_approving_needs_its_own_permission_and_is_audited(manager, editor):
    product, row = translated("appr")
    url = f"{BASE}/products/{product.public_id}/en/approve"
    assert editor.post(url, {}, format="json").status_code == 403
    assert ProductTranslation.objects.get(pk=row.pk).status == "machine"
    assert manager.post(url, {}, format="json").status_code == 200
    row.refresh_from_db()
    assert row.status == "approved" and row.reviewed_at is not None
    event = AuditLog.objects.filter(action="translations.approved").latest("id")
    assert (
        event.metadata["before"] == "machine"
        and event.metadata["after"] == "approved"
        and event.metadata["language"] == "en"
    )


def test_a_stale_translation_cannot_be_approved_and_missing_text_cannot_either(manager):
    product, row = translated("stale-appr", en_status="stale")
    url = f"{BASE}/products/{product.public_id}/en/approve"
    r = manager.post(url, {}, format="json")
    assert r.status_code in (400, 409, 422) and "stale" in r.content.decode()
    assert ProductTranslation.objects.get(pk=row.pk).status == "stale"
    none = manager.post(f"{BASE}/products/{product.public_id}/ar/approve", {}, format="json")
    assert none.status_code in (400, 409, 422) and "nothing_to_approve" in none.content.decode()


def test_rejecting_requires_a_reason_and_the_approver_permission(manager, editor):
    product, row = translated("rej", en_status="approved", en_origin="human")
    url = f"{BASE}/items/{product.public_id}/en/reject"
    assert editor.post(url, {"reason": "bad"}, format="json").status_code == 403
    assert manager.post(url, {}, format="json").status_code == 400
    assert manager.post(url, {"reason": "   "}, format="json").status_code == 400
    assert ProductTranslation.objects.get(pk=row.pk).status == "approved"
    r = manager.post(url, {"reason": "Wrong brand name"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "needs_review"
    row.refresh_from_db()
    assert row.status == "needs_review" and row.name == "Sports shoe"  # the text is kept
    event = AuditLog.objects.filter(action="translations.rejected").latest("id")
    assert (
        event.metadata["reason"] == "Wrong brand name"
        and event.metadata["before"] == "approved"
        and event.metadata["after"] == "needs_review"
    )
    missing = manager.post(f"{BASE}/items/{product.public_id}/ar/reject", {"reason": "x"}, format="json")
    assert missing.status_code in (400, 409, 422) and "nothing_to_reject" in missing.content.decode()


def test_correcting_an_approved_translation_needs_the_approver_permission(manager, editor):
    product, row = translated("corr", en_status="approved", en_origin="human")
    url = f"{BASE}/products/{product.public_id}/en"
    assert editor.put(url, {"fields": {"name": "Edited"}}, format="json").status_code == 403
    assert ProductTranslation.objects.get(pk=row.pk).name == "Sports shoe"
    assert manager.put(url, {"fields": {"name": "Edited"}}, format="json").status_code == 200
    row.refresh_from_db()
    assert row.name == "Edited" and row.status == "human"  # edited text is no longer "approved"
    assert (
        editor.put(url, {"fields": {"name": "Editor edit"}}, format="json").status_code == 200
    )  # not approved any more


# ------------------------------------------------------------------------------------------------ bulk
def test_bulk_approve_reports_each_item_and_needs_the_permission(manager, editor):
    ok, _ = translated("bulk-ok")
    stale, _ = translated("bulk-stale", en_status="stale")
    items = [
        {"product": str(ok.public_id), "language": "en"},
        {"product": str(stale.public_id), "language": "en"},
        {"product": str(ok.public_id), "language": "ar"},
        {"product": UNKNOWN, "language": "en"},
    ]
    assert editor.post(f"{BASE}/bulk-approve", {"items": items}, format="json").status_code == 403
    assert ProductTranslation.objects.get(product=ok, language="en").status == "machine"
    r = manager.post(f"{BASE}/bulk-approve", {"items": items}, format="json").json()
    assert (r["requested"], r["approved"]) == (4, 1)
    assert [x["ok"] for x in r["results"]] == [True, False, False, False]
    assert (
        r["results"][1]["error"] == "stale_translation"
        and r["results"][2]["error"] == "nothing_to_approve"
        and r["results"][3]["error"] == "not_found"
    )
    assert ProductTranslation.objects.get(product=ok, language="en").status == "approved"
    assert ProductTranslation.objects.get(product=stale, language="en").status == "stale"
    assert AuditLog.objects.filter(action="translations.approved", metadata__bulk=True).count() == 1


def test_bulk_approve_validation(manager):
    assert manager.post(f"{BASE}/bulk-approve", {"items": []}, format="json").status_code == 400
    assert (
        manager.post(
            f"{BASE}/bulk-approve", {"items": [{"product": UNKNOWN, "language": "xx"}]}, format="json"
        ).status_code
        == 400
    )
    many = [{"product": UNKNOWN, "language": "en"}] * 51
    assert manager.post(f"{BASE}/bulk-approve", {"items": many}, format="json").status_code == 400


# ----------------------------------------------------------------------------- languages and history
def test_languages_overview_is_read_only_and_counts_rows(manager):
    translated("lang-1")
    translated("lang-2", en_status="approved", en_origin="human")
    data = manager.get(f"{BASE}/languages").json()
    by = {x["code"]: x for x in data["languages"]}
    assert list(by) == ["fa", "en", "ar", "tr"] and by["fa"]["primary"] is True
    assert by["en"]["translations_by_status"] == {"machine": 1, "approved": 1} and by["en"]["products_missing"] == 0
    assert by["ar"]["products_missing"] == 2 and by["fa"]["products_with_this_source_language"] == 2
    assert manager.post(f"{BASE}/languages", {}, format="json").status_code in (403, 405)


def test_history_lists_the_events_of_one_language_only(manager):
    product, _ = translated("hist-tr")
    manager.put(f"{BASE}/products/{product.public_id}/ar", {"fields": {"name": "حذاء"}}, format="json")
    manager.post(f"{BASE}/products/{product.public_id}/en/approve", {}, format="json")
    manager.post(f"{BASE}/items/{product.public_id}/en/reject", {"reason": "re-check"}, format="json")
    en = manager.get(f"{BASE}/items/{product.public_id}/en/history").json()
    assert [e["action"] for e in en["results"]] == ["translations.rejected", "translations.approved"]
    assert all(e["actor_id"] for e in en["results"]) and en["count"] == 2
    ar = manager.get(f"{BASE}/items/{product.public_id}/ar/history").json()
    assert [e["action"] for e in ar["results"]] == ["translations.corrected"]
    assert manager.get(f"{BASE}/items/{UNKNOWN}/en/history").status_code == 404


# --------------------------------------------------------------------------------------- Django Admin
def test_translation_admin_is_read_only_and_approval_is_gated(make_staff, monkeypatch):
    from apps.translations.models import TranslationRecord

    ma = admin.site._registry[ProductTranslation]
    manager_user, editor_user = make_staff(role="Product Manager"), adhoc(make_staff, "catalog_manage")
    assert not (ma.has_add_permission(request_for(manager_user)) or ma.has_change_permission(request_for(manager_user)) or ma.has_delete_permission(request_for(manager_user)))  # fmt: skip
    assert "approve_selected" in ma.get_actions(request_for(manager_user))
    assert "approve_selected" not in ma.get_actions(request_for(editor_user))
    assert "delete_selected" not in ma.get_actions(request_for(manager_user))
    record_admin = admin.site._registry[TranslationRecord]
    assert not record_admin.has_change_permission(request_for(manager_user)) and not record_admin.has_add_permission(
        request_for(manager_user)
    )
    assert not ma.has_module_permission(request_for(make_staff(role="Finance Manager")))


def test_admin_approve_action_uses_the_same_rules_and_is_audited(make_staff, monkeypatch):
    ma = admin.site._registry[ProductTranslation]
    ok, ok_row = translated("adm-ok")
    stale, stale_row = translated("adm-stale", en_status="stale")
    messages = []
    monkeypatch.setattr(ma, "message_user", lambda request, text, **kw: messages.append(str(text)))
    ma.approve_selected(
        request_for(make_staff(role="Product Manager")),
        ProductTranslation.objects.filter(pk__in=[ok_row.pk, stale_row.pk]),
    )
    assert ProductTranslation.objects.get(pk=ok_row.pk).status == "approved"
    assert ProductTranslation.objects.get(pk=stale_row.pk).status == "stale"
    assert len(messages) == 1 and "adm-stale/en" in messages[0]
    assert AuditLog.objects.filter(action="translations.approved", metadata__via="django_admin").count() == 1
    # even if the action is called directly, an editor is refused by the service
    ma.approve_selected(
        request_for(adhoc(make_staff, "catalog_manage")), ProductTranslation.objects.filter(pk=stale_row.pk)
    )
    assert ProductTranslation.objects.get(pk=stale_row.pk).status == "stale"
