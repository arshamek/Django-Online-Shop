"""Shared helpers for the Phase 10 Stage 6 tests (synthetic data only)."""

from django.contrib.auth.models import Group, Permission

API = "/api/v1"

STAFF_ROLES = ["Product Manager", "Import Manager", "Finance Manager", "Order Manager", "Customer Support"]


def adhoc(make_staff, *codenames, name=None):
    """A staff user whose only permissions are these accounts.* codenames (a separate, ad-hoc group)."""
    group = Group.objects.create(name=name or f"adhoc6-{'-'.join(codenames) or 'none'}")
    group.permissions.add(*Permission.objects.filter(content_type__app_label="accounts", codename__in=codenames))
    return make_staff(role=group.name)


def make_import_job(status="queued", **extra):
    from apps.imports.models import ImportJob
    from apps.product_sources.models import ProductSource

    source, _ = ProductSource.objects.get_or_create(code="t6-source", defaults={"name": "Stage 6 test source"})
    job_type = ImportJob._meta.get_field("job_type").choices[0][0]
    return ImportJob.objects.create(source=source, job_type=job_type, status=status, **extra)


def make_translation_job(status="queued", entity_id=1, **extra):
    from apps.translations.models import TranslationJob

    return TranslationJob.objects.create(
        entity_type="product", entity_id=entity_id, target_language="en", status=status, **extra
    )


def task_result(status="FAILURE", name="imports.run_job", when=None, **extra):
    from django.utils import timezone
    from django_celery_results.models import TaskResult

    row = TaskResult.objects.create(task_id=f"t6-{TaskResult.objects.count()}", task_name=name, status=status, **extra)
    if when is not None:
        TaskResult.objects.filter(pk=row.pk).update(date_done=when, date_created=when)
    else:
        TaskResult.objects.filter(pk=row.pk).update(date_done=timezone.now())
    return row
