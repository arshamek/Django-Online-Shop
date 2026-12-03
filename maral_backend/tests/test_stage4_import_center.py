"""Phase 10, Stage 4 - Import Center: job history filters, listing filters, bulk reject, source status, admin actions."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.test import RequestFactory
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.imports.models import ImportJob
from apps.product_sources.models import ExternalProduct, MatchStatus
from apps.product_sources.models import PipelineStatus as S
from tests.imports_helpers import import_one, make_product, world
from tests.phase7_helpers import API
from tests.test_imports_pipeline import ready_listing

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("no_enqueue")]
BASE = f"{API}/staff/imports"
UNKNOWN = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def importer(make_staff, login):
    return login(make_staff(role="Import Manager"))


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


def job(src, status="succeeded", days_ago=0, **extra):
    row = ImportJob.objects.create(source=src, job_type=extra.pop("job_type", "full"), status=status, **extra)
    if days_ago:
        ImportJob.objects.filter(pk=row.pk).update(created_at=timezone.now() - timezone.timedelta(days=days_ago))
    return row


# -------------------------------------------------------------------------------------- job history
def test_job_history_filters(importer):
    src, *_ = world()
    failed = job(src, "failed", n_failed=3, trigger="manual", provider_mode="fixture")
    ok = job(src, "succeeded", trigger="scheduled", provider_mode="live", days_ago=10)
    part = job(src, "partially_failed", n_failed=1, job_type="incremental", days_ago=40)

    def ids(**params):
        r = importer.get(f"{BASE}/jobs", params)
        assert r.status_code == 200, r.content
        return {x["id"] for x in r.json()["results"]}

    allj = {str(j.public_id) for j in (failed, ok, part)}
    assert ids() == allj
    assert ids(status="failed") == {str(failed.public_id)}
    assert ids(job_type="incremental") == {str(part.public_id)}
    assert ids(trigger="scheduled") == {str(ok.public_id)} and ids(provider_mode="live") == {str(ok.public_id)}
    assert ids(has_failures="true") == {str(failed.public_id), str(part.public_id)} and ids(has_failures="false") == {
        str(ok.public_id)
    }
    assert ids(source=src.code) == allj and ids(source="namshi") == set()
    today = timezone.localdate()
    assert ids(created_from=(today - timezone.timedelta(days=15)).isoformat()) == {
        str(failed.public_id),
        str(ok.public_id),
    }
    assert ids(created_to=(today - timezone.timedelta(days=20)).isoformat()) == {str(part.public_id)}
    assert ids(
        created_from=(today - timezone.timedelta(days=15)).isoformat(),
        created_to=(today - timezone.timedelta(days=5)).isoformat(),
    ) == {str(ok.public_id)}
    for bad in ({"status": "nope"}, {"job_type": "nope"}, {"has_failures": "maybe"}, {"created_from": "yesterday"}):
        assert importer.get(f"{BASE}/jobs", bad).status_code == 400, bad
    page = importer.get(f"{BASE}/jobs", {"page_size": 2}).json()
    assert len(page["results"]) == 2 and page["next"] and page["count"] == 3
    row = importer.get(f"{BASE}/jobs", {"status": "failed"}).json()["results"][0]
    assert row["source"] and "progress" in row and "retry_count" in row  # existing detail fields stay


# --------------------------------------------------------------------------------------- listings
def test_listing_filters(importer):
    src, *_ = world()
    a = import_one(src, make_product("A1", title="Acme Runner Shoe"), origin="fixture").ext
    b = import_one(src, make_product("B1", title="Acme Trail Shoe"), origin="live").ext
    ExternalProduct.objects.filter(pk=a.pk).update(pipeline_status=S.PENDING_REVIEW)
    ExternalProduct.objects.filter(pk=b.pk).update(
        pipeline_status=S.PROCESSING, updated_at=timezone.now() - timezone.timedelta(days=30)
    )

    def ids(**params):
        r = importer.get(f"{BASE}/products", params)
        assert r.status_code == 200, r.content
        return {x["id"] for x in r.json()["results"]}

    assert ids(data_origin="fixture") == {str(a.public_id)} and ids(data_origin="live") == {str(b.public_id)}
    assert ids(needs_review="true") == {str(a.public_id)}
    today = timezone.localdate()
    assert ids(updated_from=today.isoformat()) == {str(a.public_id)}
    assert ids(updated_to=(today - timezone.timedelta(days=10)).isoformat()) == {str(b.public_id)}
    assert ids(q="trail") == {str(b.public_id)}
    assert importer.get(f"{BASE}/products", {"updated_from": "soon"}).status_code == 400


# ----------------------------------------------------------------------------------------- sources
def test_sources_show_pending_review_last_job_and_no_secrets(importer):
    src, *_ = world()
    ext = import_one(src, make_product("S1")).ext
    ExternalProduct.objects.filter(pk=ext.pk).update(pipeline_status=S.PENDING_REVIEW)
    job(src, "failed", days_ago=3)  # an older job must not be reported as the last one
    newer = job(src, "succeeded")
    body = importer.get(f"{BASE}/sources")
    row = (
        next(r for r in body.json()["results"] if r["code"] == src.code)
        if "results" in body.json()
        else next(r for r in body.json() if r["code"] == src.code)
    )
    assert row["pending_review"] == 1
    assert row["last_job"]["id"] == str(newer.public_id) and row["last_job"]["status"] == "succeeded"
    text = body.content.decode().lower()
    assert "password" not in text and "api_key" not in text and "secret" not in text


# ---------------------------------------------------------------------------------------- bulk reject
def test_bulk_reject_is_per_item_audited_and_never_touches_published_listings(importer, make_staff):
    src, *_ = world()
    published = ready_listing(src)  # first: it imports the default product, later titles must differ
    one = import_one(src, make_product("R1", title="Acme Court Shoe")).ext
    two = import_one(src, make_product("R2", title="Acme Hiking Boot")).ext
    publisher = make_staff(role="Product Manager")
    from apps.imports.services.publication import publish

    publish(published, publisher)
    ids = [str(one.public_id), str(two.public_id), str(published.public_id), UNKNOWN]
    r = importer.post(f"{BASE}/products/bulk-reject", {"ids": ids, "reason": "wrong brand"}, format="json")
    assert r.status_code == 200 and r.json()["requested"] == 4 and r.json()["rejected"] == 2
    by = {x["id"]: x for x in r.json()["results"]}
    assert by[str(one.public_id)]["ok"] and by[str(two.public_id)]["pipeline_status"] == "ARCHIVED"
    assert by[str(published.public_id)] == {**by[str(published.public_id)], "ok": False, "error": "already_published"}
    assert by[UNKNOWN] == {"id": UNKNOWN, "ok": False, "error": "not_found"}
    published.refresh_from_db()
    assert published.pipeline_status == S.PUBLISHED and published.match_status != MatchStatus.REJECTED
    assert AuditLog.objects.filter(action="imports.product.rejected", metadata__bulk=True).count() == 2
    assert ExternalProduct.objects.get(pk=one.pk).reviewed_by_id is not None


def test_bulk_reject_permissions_and_validation(importer, make_staff, login):
    assert importer.post(f"{BASE}/products/bulk-reject", {"ids": []}, format="json").status_code == 400
    assert importer.post(f"{BASE}/products/bulk-reject", {"ids": ["x"]}, format="json").status_code == 400
    many = [f"00000000-0000-4000-8000-{i:012d}" for i in range(51)]
    assert importer.post(f"{BASE}/products/bulk-reject", {"ids": many}, format="json").status_code == 400
    for role in ("Product Manager", "Finance Manager", "Customer Support"):
        client = login(make_staff(role=role))
        assert client.post(f"{BASE}/products/bulk-reject", {"ids": [UNKNOWN]}, format="json").status_code == 403, role
    assert importer.post(f"{BASE}/products/bulk-reject", {"ids": [UNKNOWN]}, format="json").status_code == 200


def test_there_is_no_bulk_approve_or_bulk_publish(importer):
    for name in ("bulk-approve", "bulk-publish"):
        assert importer.post(f"{BASE}/products/{name}", {"ids": [UNKNOWN]}, format="json").status_code in (404, 405)


# ----------------------------------------------------------------------------------- Django Admin
def test_import_admin_actions_use_the_services_and_audit(make_staff, monkeypatch):
    src, *_ = world()
    ma = admin.site._registry[ImportJob]
    user = make_staff(role="Import Manager")
    failed, running = job(src, "failed"), job(src, "running", job_type="single")
    errors = []
    monkeypatch.setattr(ma, "message_user", lambda request, text, **kw: errors.append(str(text)))
    ma.retry_selected(request_for(user), ImportJob.objects.filter(pk__in=[failed.pk, running.pk]))
    assert (
        ImportJob.objects.get(pk=failed.pk).status == "queued" and ImportJob.objects.get(pk=failed.pk).retry_count == 1
    )
    assert ImportJob.objects.get(pk=running.pk).status == "running"  # not retryable: refused, reported
    assert len(errors) == 1 and str(running.public_id) in errors[0]
    assert AuditLog.objects.filter(action="imports.job.retried", metadata__via="django_admin").count() == 1
    ma.cancel_selected(request_for(user), ImportJob.objects.filter(pk=running.pk))
    assert ImportJob.objects.get(pk=running.pk).cancel_requested is True
    assert AuditLog.objects.filter(action="imports.job.cancel_requested", metadata__via="django_admin").count() == 1


def test_import_admin_rows_stay_read_only_and_reject_needs_the_review_permission(make_staff, monkeypatch):
    src, *_ = world()
    ma = admin.site._registry[ExternalProduct]
    importer_user, pm = make_staff(role="Import Manager"), make_staff(role="Product Manager")
    assert "reject_selected" in ma.get_actions(request_for(importer_user))
    assert "reject_selected" not in ma.get_actions(request_for(pm))
    assert not (ma.has_add_permission(request_for(importer_user)) or ma.has_change_permission(request_for(importer_user)) or ma.has_delete_permission(request_for(importer_user)))  # fmt: skip
    published = ready_listing(src)
    ext = import_one(src, make_product("AR1", title="Acme Court Shoe")).ext
    from apps.imports.services.publication import publish

    publish(published, pm)
    errors = []
    monkeypatch.setattr(ma, "message_user", lambda request, text, **kw: errors.append(str(text)))
    ma.reject_selected(request_for(importer_user), ExternalProduct.objects.filter(pk__in=[ext.pk, published.pk]))
    assert ExternalProduct.objects.get(pk=ext.pk).pipeline_status == S.ARCHIVED
    assert ExternalProduct.objects.get(pk=published.pk).pipeline_status == S.PUBLISHED and len(errors) == 1
    assert AuditLog.objects.filter(action="imports.product.rejected", metadata__via="django_admin").count() == 1


def test_publishing_is_still_impossible_for_an_import_manager_through_every_import_path(importer, make_staff):
    src, *_ = world()
    ext = ready_listing(src)
    assert importer.post(f"{BASE}/products/{ext.public_id}/publish").status_code == 403
    from rest_framework.exceptions import PermissionDenied

    from apps.imports.services.publication import publish

    with pytest.raises(PermissionDenied):
        publish(ext, make_staff(role="Import Manager"))
    assert ExternalProduct.objects.get(pk=ext.pk).pipeline_status == S.READY_TO_PUBLISH
    assert Group.objects.get(name="Import Manager").permissions.filter(codename="products_publish").count() == 0
    assert not Permission.objects.filter(group__name="Import Manager", codename="products_publish").exists()
