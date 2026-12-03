"""Phase 10, Stage 4 - product management: list/detail, translation guards, history, bulk status, brands, categories, admin."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.audit.models import AuditLog
from apps.brands.models import Brand
from apps.catalog.models import Product, ProductStatus, ProductTranslation, ProductVariant, VariantPrice
from apps.categories.models import Category
from apps.inventory.models import InventoryItem, Warehouse
from tests import catalog_factories as f
from tests.phase7_helpers import API

pytestmark = pytest.mark.django_db
BASE = f"{API}/staff"


def adhoc(make_staff, *codenames):
    group = Group.objects.create(name=f"adhoc4-{'-'.join(codenames)}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


@pytest.fixture
def manager(make_staff, login):
    return login(make_staff(role="Product Manager"))


@pytest.fixture
def editor(make_staff, login):
    """catalog_manage WITHOUT products_publish / translations_approve."""
    return login(adhoc(make_staff, "catalog_manage"))


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


# ------------------------------------------------------------------------------------ list + detail
def test_product_list_summaries_filters_sorting_and_pagination(manager):
    a, b = f.brand("Acme", "acme"), f.brand("Zed", "zed")
    c1, c2 = f.category("shoes"), f.category("bags")
    p1 = f.product(
        "alpha-shoe",
        names={"fa": "کفش", "en": "Shoe"},
        brand_obj=a,
        category_obj=c1,
        variants=[{"final": 100, "sku": "SKU-A1"}, {"final": 300}],
    )
    p2 = f.product(
        "beta-bag",
        names={"fa": "کیف"},
        brand_obj=b,
        category_obj=c2,
        status=ProductStatus.DRAFT,
        variants=[{"final": 200, "source_code": "namshi"}],
    )
    wh = Warehouse.objects.create(code="main", name="Main")
    InventoryItem.objects.create(variant=p1.variants.first(), warehouse=wh, on_hand=10, reserved=3, safety_stock=1)

    data = manager.get(f"{BASE}/products").json()
    rows = {r["slug"]: r for r in data["results"]}
    assert data["count"] == 2 and set(rows) == {"alpha-shoe", "beta-bag"}
    r1 = rows["alpha-shoe"]
    assert {"id", "slug", "status", "brand", "category", "updated_at"} <= set(r1)  # existing contract kept
    assert r1["name"] == "کفش" and r1["active_variants"] == 2
    assert r1["price_irr"] == {"min": "1000", "max": "3000"}
    assert r1["stock"] == {"on_hand": 10, "reserved": 3}
    assert r1["translation_overview"] == {"fa": "source", "en": "human", "ar": "missing", "tr": "missing"}
    assert rows["beta-bag"]["stock"] == {"on_hand": 0, "reserved": 0}

    def slugs(**params):
        return [r["slug"] for r in manager.get(f"{BASE}/products", params).json()["results"]]

    assert slugs(status="draft") == ["beta-bag"]
    assert slugs(brand="acme") == ["alpha-shoe"] and slugs(category="bags") == ["beta-bag"]
    assert slugs(source="namshi") == ["beta-bag"]
    assert slugs(q="SKU-A1") == ["alpha-shoe"] and slugs(q="کیف") == ["beta-bag"] and slugs(q="BETA") == ["beta-bag"]
    assert sorted(slugs(missing_translation="true")) == ["alpha-shoe", "beta-bag"]  # nobody has all four languages
    assert slugs(missing_translation="false") == []
    assert slugs(ordering="slug") == ["alpha-shoe", "beta-bag"] and slugs(ordering="-slug") == [
        "beta-bag",
        "alpha-shoe",
    ]
    assert slugs(ordering="price") == ["alpha-shoe", "beta-bag"] and slugs(ordering="-price") == [
        "beta-bag",
        "alpha-shoe",
    ]
    page = manager.get(f"{BASE}/products", {"page_size": 1}).json()
    assert len(page["results"]) == 1 and page["next"] and page["count"] == 2
    for bad in ({"ordering": "popularity"}, {"status": "nope"}, {"missing_translation": "maybe"}):
        assert manager.get(f"{BASE}/products", bad).status_code == 400, bad
    assert p2.status == ProductStatus.DRAFT


def test_product_list_query_count_does_not_grow_with_products(manager):
    def count():
        with CaptureQueriesContext(connection) as ctx:
            assert manager.get(f"{BASE}/products").status_code == 200
        return len(ctx.captured_queries)

    f.product(variants=[{}, {}])
    first = count()
    for _ in range(6):
        f.product(variants=[{}, {}, {}])
    assert count() == first


def test_product_detail_shows_stock_and_translation_status(manager):
    product = f.product("detail-me", names={"fa": "الف", "en": "A"})
    wh = Warehouse.objects.create(code="w", name="W")
    InventoryItem.objects.create(variant=product.variants.first(), warehouse=wh, on_hand=10, reserved=3, safety_stock=2)
    data = manager.get(f"{BASE}/products/{product.public_id}").json()
    assert data["variants"][0]["stock"] == {"on_hand": 10, "reserved": 3, "safety_stock": 2, "sellable": 5}
    assert data["translation_overview"]["en"] == "human" and data["translation_overview"]["tr"] == "missing"
    assert data["publish_blockers"] == []


# ------------------------------------------------------------------------------ translation guards
def new_product_body(slug="guarded", **translation):
    brand, category = f.brand("Acme", "acme"), f.category("shoes")
    return {
        "slug": slug,
        "brand": brand.slug,
        "category": category.slug,
        "source_language": "fa",
        "translations": {"fa": {"name": "نام", **translation}},
    }


def test_editor_cannot_create_approved_text_but_approver_can(editor, manager):
    assert (
        editor.post(f"{BASE}/products", new_product_body("p-edit", origin="source"), format="json").status_code == 403
    )
    assert not Product.objects.filter(slug="p-edit").exists()
    ok = editor.post(f"{BASE}/products", new_product_body("p-edit"), format="json")
    assert ok.status_code == 201 and ok.json()["translations"]["fa"]["status"] == "human"
    approved = manager.post(f"{BASE}/products", new_product_body("p-approved", origin="source"), format="json")
    assert approved.status_code == 201 and approved.json()["translations"]["fa"]["status"] == "approved"


def test_editor_cannot_overwrite_an_approved_translation(editor, manager):
    product = f.product("p-locked", names={"fa": "قفل"})
    ProductTranslation.objects.filter(product=product).update(status="approved", origin="human")
    url = f"{BASE}/products/{product.public_id}"
    assert editor.patch(url, {"translations": {"fa": {"name": "تغییر"}}}, format="json").status_code == 403
    assert editor.put(f"{url}/translations/fa", {"name": "تغییر"}, format="json").status_code == 403
    assert ProductTranslation.objects.get(product=product, language="fa").name == "قفل"
    assert manager.put(f"{url}/translations/fa", {"name": "تغییر"}, format="json").status_code == 200
    # an unrelated language is still editable by the editor
    assert editor.put(f"{url}/translations/en", {"name": "Locked"}, format="json").status_code == 200


# --------------------------------------------------------------------------------------------- history
def test_product_history_lists_only_that_products_catalogue_events(manager, make_staff, login):
    p1, p2 = f.product("hist-1"), f.product("hist-2")
    manager.post(f"{BASE}/products/{p1.public_id}/status", {"status": "archived"}, format="json")
    manager.post(f"{BASE}/products/{p2.public_id}/status", {"status": "archived"}, format="json")
    manager.put(f"{BASE}/products/{p1.public_id}/translations/en", {"name": "One"}, format="json")
    data = manager.get(f"{BASE}/products/{p1.public_id}/history").json()
    assert [e["action"] for e in data["results"]] == [
        "catalog.product.translation_saved",
        "catalog.product.status_changed",
    ]
    assert data["results"][0]["actor_id"] and data["results"][1]["details"]["after"] == "archived"
    assert data["count"] == 2
    assert login(make_staff(role="Finance Manager")).get(f"{BASE}/products/{p1.public_id}/history").status_code == 403
    assert manager.get(f"{BASE}/products/00000000-0000-4000-8000-000000000000/history").status_code == 404


# ----------------------------------------------------------------------------------------- variant price
def test_variant_price_change_keeps_before_and_after_in_the_audit_log(manager):
    product = f.product("priced", variants=[{"final": 100, "original": 50, "currency": "TRY"}])
    variant = product.variants.get()
    body = {"price": {"original_amount": "60.00", "original_currency": "TRY", "list_irr": "2000", "final_irr": "1500"}}
    assert manager.patch(f"{BASE}/variants/{variant.public_id}", body, format="json").status_code == 200
    event = AuditLog.objects.filter(action="catalog.variant.updated").latest("id")
    assert event.metadata["price_before"] == {
        "original_amount": "50.00",
        "original_currency": "TRY",
        "list_irr": "1000",
        "final_irr": "1000",
    }
    assert (
        event.metadata["price_after"]["final_irr"] == "1500"
        and event.metadata["price_after"]["original_amount"] == "60.00"
    )
    # a change that is not a price does not carry price snapshots
    manager.patch(f"{BASE}/variants/{variant.public_id}", {"is_active": False}, format="json")
    assert "price_before" not in AuditLog.objects.filter(action="catalog.variant.updated").latest("id").metadata


# ---------------------------------------------------------------------------------------- bulk status
def test_bulk_status_applies_the_same_rules_per_product_and_audits_each(manager):
    ok1, ok2 = f.product("b-1"), f.product("b-2")
    gone = "00000000-0000-4000-8000-000000000000"
    r = manager.post(
        f"{BASE}/products/bulk-status",
        {"ids": [str(ok1.public_id), str(ok2.public_id), gone], "status": "archived"},
        format="json",
    )
    assert r.status_code == 200 and r.json()["requested"] == 3 and r.json()["succeeded"] == 2
    by = {x["id"]: x for x in r.json()["results"]}
    assert (
        by[gone] == {"id": gone, "ok": False, "error": "not_found"} and by[str(ok1.public_id)]["status"] == "archived"
    )
    assert Product.objects.get(pk=ok1.pk).status == "archived"
    assert AuditLog.objects.filter(action="catalog.product.status_changed", metadata__bulk=True).count() == 2


def test_bulk_publishing_needs_products_publish_and_respects_publish_blockers(manager, editor):
    publishable = f.product("pub-ok", status=ProductStatus.DRAFT)
    blocked = f.product("pub-blocked", status=ProductStatus.DRAFT, variants=[{"price": False}])
    body = {"ids": [str(publishable.public_id), str(blocked.public_id)], "status": "active"}
    assert editor.post(f"{BASE}/products/bulk-status", body, format="json").status_code == 403
    assert Product.objects.filter(status="active", slug__startswith="pub-").count() == 0
    r = manager.post(f"{BASE}/products/bulk-status", body, format="json").json()
    assert r["succeeded"] == 1
    assert {x["id"]: x["ok"] for x in r["results"]} == {str(publishable.public_id): True, str(blocked.public_id): False}
    assert Product.objects.get(pk=blocked.pk).status == "draft"


def test_bulk_status_validation(manager):
    assert (
        manager.post(f"{BASE}/products/bulk-status", {"ids": [], "status": "archived"}, format="json").status_code
        == 400
    )
    assert (
        manager.post(
            f"{BASE}/products/bulk-status",
            {"ids": ["00000000-0000-4000-8000-000000000000"] * 1, "status": "bogus"},
            format="json",
        ).status_code
        == 400
    )
    many = [f"00000000-0000-4000-8000-{i:012d}" for i in range(101)]
    assert (
        manager.post(f"{BASE}/products/bulk-status", {"ids": many, "status": "archived"}, format="json").status_code
        == 400
    )


def test_there_is_no_way_to_publish_without_the_permission(editor, make_staff, login):
    product = f.product("sneaky", status=ProductStatus.DRAFT)
    assert (
        editor.post(f"{BASE}/products/{product.public_id}/status", {"status": "active"}, format="json").status_code
        == 403
    )
    assert (
        editor.post(
            f"{BASE}/products/bulk-status", {"ids": [str(product.public_id)], "status": "active"}, format="json"
        ).status_code
        == 403
    )
    importer = login(make_staff(role="Import Manager"))
    assert (
        importer.post(
            f"{BASE}/products/bulk-status", {"ids": [str(product.public_id)], "status": "active"}, format="json"
        ).status_code
        == 403
    )
    assert importer.post(f"{BASE}/imports/products/{product.public_id}/publish").status_code == 403
    assert Product.objects.get(pk=product.pk).status == "draft"


# ---------------------------------------------------------------------------------------------- brands
def test_brand_lifecycle_validation_and_audit(manager, make_staff, login):
    created = manager.post(
        f"{BASE}/brands", {"slug": "nova", "name": " Nova ", "translations": {"fa": "نوا"}}, format="json"
    )
    assert (
        created.status_code == 201
        and created.json()["name"] == "Nova"
        and created.json()["translations"] == {"fa": "نوا"}
    )
    assert manager.post(f"{BASE}/brands", {"slug": "nova", "name": "X"}, format="json").status_code == 409
    assert (
        manager.post(
            f"{BASE}/brands", {"slug": "bad", "name": "X", "translations": {"xx": "y"}}, format="json"
        ).status_code
        == 400
    )
    assert manager.post(f"{BASE}/brands", {"slug": "no name"}, format="json").status_code == 400
    brand_id = created.json()["id"]
    patched = manager.patch(
        f"{BASE}/brands/{brand_id}", {"name": "Nova Plus", "translations": {"en": "Nova+"}}, format="json"
    ).json()
    assert patched["name"] == "Nova Plus" and patched["translations"] == {"fa": "نوا", "en": "Nova+"}
    event = AuditLog.objects.filter(action="catalog.brand.updated").latest("id")
    assert (
        event.metadata["before"] == {"name": "Nova", "is_active": True}
        and event.metadata["after"]["name"] == "Nova Plus"
    )
    listing = manager.get(f"{BASE}/brands", {"q": "nova", "is_active": "true"}).json()
    assert listing["count"] == 1 and listing["results"][0]["products"] == 0
    assert manager.get(f"{BASE}/brands", {"is_active": "maybe"}).status_code == 400
    assert login(make_staff(role="Import Manager")).get(f"{BASE}/brands").status_code == 403
    assert AuditLog.objects.filter(action="catalog.brand.created").exists()


def test_a_brand_with_active_products_cannot_be_deactivated(manager):
    brand = f.brand("Busy", "busy")
    product = f.product("uses-brand", brand_obj=brand)
    url = f"{BASE}/brands/{brand.public_id}"
    r = manager.patch(url, {"is_active": False}, format="json")
    assert r.status_code == 409 and Brand.objects.get(pk=brand.pk).is_active
    assert manager.get(url).json()["active_products"] == 1
    manager.post(f"{BASE}/products/{product.public_id}/status", {"status": "archived"}, format="json")
    assert manager.patch(url, {"is_active": False}, format="json").status_code == 200
    assert not Brand.objects.get(pk=brand.pk).is_active


# ------------------------------------------------------------------------------------------ categories
def test_category_tree_rules(manager):
    root = manager.post(f"{BASE}/categories", {"slug": "root", "translations": {"fa": {"name": "ریشه"}}}, format="json")
    assert root.status_code == 201 and root.json()["depth"] == 0
    child = manager.post(
        f"{BASE}/categories", {"slug": "child", "parent": "root", "sort_order": 3}, format="json"
    ).json()
    grand = manager.post(f"{BASE}/categories", {"slug": "grand", "parent": "child"}, format="json").json()
    assert (child["depth"], grand["depth"], child["parent"]) == (1, 2, "root")
    assert manager.post(f"{BASE}/categories", {"slug": "root"}, format="json").status_code == 409
    assert manager.post(f"{BASE}/categories", {"slug": "x", "parent": "missing"}, format="json").status_code == 400
    root_id = root.json()["id"]
    # moving a category under its own descendant would create a cycle
    cyc = manager.patch(f"{BASE}/categories/{root_id}", {"parent": "grand"}, format="json")
    assert cyc.status_code == 400 and Category.objects.get(slug="root").parent_id is None
    assert manager.patch(f"{BASE}/categories/{root_id}", {"parent": "root"}, format="json").status_code == 400
    # moving a subtree re-computes depth below it
    other = manager.post(f"{BASE}/categories", {"slug": "other"}, format="json").json()
    manager.patch(f"{BASE}/categories/{child['id']}", {"parent": "other"}, format="json")
    assert Category.objects.get(slug="grand").depth == 2 and Category.objects.get(slug="child").parent.slug == "other"
    # deactivation is refused while sub-categories or active products use it
    assert manager.patch(f"{BASE}/categories/{other['id']}", {"is_active": False}, format="json").status_code == 409
    assert manager.patch(f"{BASE}/categories/{grand['id']}", {"is_active": False}, format="json").status_code == 200
    f.product("in-cat", category_obj=Category.objects.get(slug="root"))
    assert manager.patch(f"{BASE}/categories/{root_id}", {"is_active": False}, format="json").status_code == 409
    listing = manager.get(f"{BASE}/categories", {"parent": "other"}).json()
    assert [r["slug"] for r in listing["results"]] == ["child"]
    assert AuditLog.objects.filter(action="catalog.category.updated", metadata__before__is_active=True).exists()


# --------------------------------------------------------------------------------------- Django Admin
def test_product_admin_delete_rules_and_actions(make_staff):
    ma = admin.site._registry[Product]
    pm = make_staff(role="Product Manager")
    draft, active = f.product("del-draft", status=ProductStatus.DRAFT), f.product("del-active")
    request = request_for(pm)
    assert ma.has_delete_permission(request)  # module level unchanged
    assert ma.has_delete_permission(request, draft) and not ma.has_delete_permission(request, active)
    assert "delete_selected" not in ma.get_actions(request)
    assert "translation_status" in ma.list_display
    assert ma.translation_status(Product.objects.prefetch_related("translations").get(pk=draft.pk)).startswith("fa:")


def _formset(user, product, row, name):
    inline = admin.site._registry[Product].inlines[0](Product, admin.site)
    cls = inline.get_formset(request_for(user), product)
    data = {
        "translations-TOTAL_FORMS": "1",
        "translations-INITIAL_FORMS": "1",
        "translations-MIN_NUM_FORMS": "0",
        "translations-MAX_NUM_FORMS": "1000",
        "translations-0-id": str(row.pk),
        "translations-0-product": str(product.pk),
        "translations-0-language": row.language,
        "translations-0-name": name,
        "translations-0-short_description": "",
    }
    return cls(data, instance=product)


def test_translation_inline_cannot_change_status_or_edit_approved_text_without_approval(make_staff):
    product = f.product("inline", names={"fa": "اصل", "en": "Original"})
    row = ProductTranslation.objects.get(product=product, language="en")
    ProductTranslation.objects.filter(pk=row.pk).update(status="approved")
    row.refresh_from_db()
    inline = admin.site._registry[Product].inlines[0](Product, admin.site)
    assert {"origin", "status"} <= set(inline.readonly_fields)  # the form cannot set approval
    editor, approver = adhoc(make_staff, "catalog_manage"), make_staff(role="Product Manager")
    assert not _formset(editor, product, row, "Edited").is_valid()
    formset = _formset(approver, product, row, "Edited")
    assert formset.is_valid(), formset.errors
    # saving an approver's edit returns the text to human: the approval is dropped
    ma = admin.site._registry[Product]
    ma.save_formset(request_for(approver), SimpleNamespace(), formset, True)
    row.refresh_from_db()
    assert (row.name, row.status, row.origin, row.reviewed_by_id) == ("Edited", "human", "human", None)


def test_unapproved_translation_inline_edit_is_allowed_for_editors(make_staff):
    product = f.product("inline-2", names={"fa": "اصل", "en": "Original"})
    row = ProductTranslation.objects.get(product=product, language="en")
    editor = adhoc(make_staff, "catalog_manage")
    formset = _formset(editor, product, row, "Edited by editor")
    assert formset.is_valid(), formset.errors
    admin.site._registry[Product].save_formset(request_for(editor), SimpleNamespace(), formset, True)
    assert ProductTranslation.objects.get(pk=row.pk).name == "Edited by editor"


def test_deleting_an_approved_translation_in_admin_needs_approval(make_staff):
    from django.core.exceptions import PermissionDenied

    product = f.product("inline-3", names={"fa": "اصل", "en": "Original"})
    row = ProductTranslation.objects.get(product=product, language="en")
    ProductTranslation.objects.filter(pk=row.pk).update(status="approved")
    editor = adhoc(make_staff, "catalog_manage")
    inline = admin.site._registry[Product].inlines[0](Product, admin.site)
    cls = inline.get_formset(request_for(editor), product)
    data = {
        "translations-TOTAL_FORMS": "1", "translations-INITIAL_FORMS": "1", "translations-MIN_NUM_FORMS": "0",
        "translations-MAX_NUM_FORMS": "1000", "translations-0-id": str(row.pk), "translations-0-product": str(product.pk),
        "translations-0-language": "en", "translations-0-name": "Original", "translations-0-short_description": "",
        "translations-0-DELETE": "on",
    }  # fmt: skip
    formset = cls(data, instance=product)
    assert formset.is_valid(), formset.errors
    with pytest.raises(PermissionDenied):
        admin.site._registry[Product].save_formset(request_for(editor), SimpleNamespace(), formset, True)
    assert ProductTranslation.objects.filter(pk=row.pk).exists()


def test_variant_prices_are_untouched_by_listing(manager):
    product = f.product("untouched", variants=[{"final": 123}])
    manager.get(f"{BASE}/products")
    assert VariantPrice.objects.get(variant__product=product).final_irr == D(1230)
    assert ProductVariant.objects.filter(product=product).count() == 1
