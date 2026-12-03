"""Phase 10, Stage 6 - system monitoring: access, honesty about evidence, no provider calls, redaction."""

import json
import socket
from dataclasses import replace
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import OperationalError
from django.utils import timezone

from apps.accounts.models import AccountStatus
from apps.accounts.roles import SUPER_ADMIN
from apps.administration.services import monitoring
from apps.common import health
from apps.common.tasks import HEARTBEAT_CACHE_KEY
from apps.payments.providers.mock import MockIranianGateway
from tests.stage6_helpers import API, STAFF_ROLES, adhoc, make_import_job, make_translation_job, task_result

pytestmark = pytest.mark.django_db
BASE = f"{API}/staff/monitoring"


class RealLikeGateway(MockIranianGateway):
    """A stand-in for a real (non-mock) adapter: it never talks to anything."""

    key = "real_like"
    capabilities = replace(MockIranianGateway.capabilities, is_mock=False)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    monkeypatch.setattr(health, "ping_redis", lambda url: None)


@pytest.fixture
def root_client(make_staff, login):
    return login(make_staff(superuser=True))


@pytest.fixture
def forbid_network(monkeypatch):
    """Any outbound HTTP / socket connection during the request fails the test."""
    import http.client
    import urllib.request

    def boom(*a, **k):
        raise AssertionError("monitoring tried to open a network connection")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", boom)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


# ------------------------------------------------------------------------------------------- access
@pytest.mark.parametrize("role", STAFF_ROLES)
def test_no_role_can_open_monitoring_by_default(role, make_staff, login):
    client = login(make_staff(role=role))
    for suffix in ("", "/health", "/celery", "/jobs", "/pipelines", "/providers", "/events"):
        assert client.get(BASE + suffix).status_code == 403, suffix


def test_only_super_admin_or_explicit_grant(make_staff, login, make_user):
    assert login(make_staff(superuser=True)).get(BASE).status_code == 200
    assert login(adhoc(make_staff, "monitoring_view")).get(BASE).status_code == 200
    assert login(adhoc(make_staff, "dashboard_view", "auditlog_view", "staff_users_view")).get(BASE).status_code == 403
    assert login(make_user()).get(BASE).status_code == 403
    from rest_framework.test import APIClient

    assert APIClient().get(BASE).status_code in (401, 403)


def test_suspended_super_admin_loses_access(make_staff, login):
    user = make_staff(superuser=True)
    client = login(user)
    user.status = AccountStatus.SUSPENDED
    user.save(update_fields=["status"])
    assert client.get(BASE).status_code in (401, 403)


def test_read_only_and_unknown_section(root_client):
    assert root_client.post(BASE, {}, format="json").status_code in (403, 405)  # no write method exists
    assert root_client.get(f"{BASE}/nope").status_code == 404
    for name in monitoring.SECTIONS:
        assert root_client.get(f"{BASE}/{name}").status_code == 200


def test_django_admin_page_follows_the_same_permission(make_staff, client):
    client.force_login(make_staff(role="Finance Manager"))
    assert client.get("/admin/administration/monitoring/").status_code == 403
    client.force_login(make_staff(superuser=True))
    response = client.get("/admin/administration/monitoring/")
    assert response.status_code == 200 and b"System monitoring" in response.content


# ------------------------------------------------------------------------------------- no provider calls
def test_loading_monitoring_never_contacts_a_provider(root_client, forbid_network, settings, make_staff):
    from apps.ai_assistant.models import AssistantConfig
    from apps.payments.models import EligibilityStatus, PaymentProviderConfig

    settings.AI_SETTINGS = {**settings.AI_SETTINGS, "api_key": "sk-test-NOT-REAL", "model": "m"}
    settings.TRANSLATION_PROVIDER = "llm"
    settings.PAYMENT_PROVIDER_ADAPTERS = ["tests.test_stage6_monitoring.RealLikeGateway"]
    AssistantConfig.objects.update_or_create(pk=1, defaults={"provider": "anthropic"})
    PaymentProviderConfig.objects.create(
        key="real_like", is_enabled=True, eligibility_status=EligibilityStatus.VERIFIED, mode="sandbox"
    )
    body = root_client.get(BASE).json()
    # Configured is not "ok": nothing was probed, and the page says so.
    assert body["providers"]["payments"][-1]["status"] == "configured" or any(
        p["key"] == "real_like" and p["status"] == "configured" for p in body["providers"]["payments"]
    )
    assert body["providers"]["ai_assistant"]["status"] == "not_verified"
    assert body["providers"]["translation"]["status"] == "configured"
    for entry in (*body["providers"]["payments"], body["providers"]["ai_assistant"], body["providers"]["translation"]):
        assert entry["status"] != "ok" and entry["evidence"] in ("configuration", "stored_state")


def test_workers_are_not_pinged_unless_asked(root_client, monkeypatch):
    from config.celery import app

    calls = []
    monkeypatch.setattr(app.control, "inspect", lambda *a, **k: calls.append(1) or pytest.fail("pinged"))
    body = root_client.get(f"{BASE}/celery").json()
    assert calls == [] and body["workers"]["status"] == "unknown" and body["workers"]["evidence"] == "none"


def test_worker_ping_on_request(root_client, monkeypatch):
    from config.celery import app

    class Inspect:
        def __init__(self, reply):
            self.reply = reply

        def ping(self):
            return self.reply

    monkeypatch.setattr(app.control, "inspect", lambda *a, **k: Inspect({"w1@host": {"ok": "pong"}}))
    assert root_client.get(f"{BASE}/celery?probe_workers=true").json()["workers"]["status"] == "ok"
    monkeypatch.setattr(app.control, "inspect", lambda *a, **k: Inspect(None))
    assert root_client.get(f"{BASE}/celery?probe_workers=true").json()["workers"]["status"] == "failing"

    def broken(*a, **k):
        raise ConnectionError("broker down")

    monkeypatch.setattr(app.control, "inspect", broken)
    workers = root_client.get(f"{BASE}/celery?probe_workers=true").json()["workers"]
    assert workers["status"] == "unavailable" and workers["error"] == "ConnectionError"


# ------------------------------------------------------------------------------------------- celery
def test_celery_with_no_evidence_is_unknown_not_healthy(root_client):
    cache.delete(HEARTBEAT_CACHE_KEY)
    body = root_client.get(f"{BASE}/celery").json()
    assert body["status"] == "unknown" and body["heartbeat"]["status"] == "unknown"
    assert body["task_results"]["status"] == "unknown"


def test_celery_heartbeat_fresh_and_stale(root_client):
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now().isoformat())
    task_result("SUCCESS", "common.heartbeat")
    body = root_client.get(f"{BASE}/celery").json()
    assert body["heartbeat"]["status"] == "ok" and body["status"] == "ok"
    cache.set(HEARTBEAT_CACHE_KEY, (timezone.now() - timedelta(hours=2)).isoformat())
    stale = root_client.get(f"{BASE}/celery").json()
    assert stale["heartbeat"]["status"] == "degraded" and stale["status"] != "ok"


def test_celery_failures_and_stuck_tasks_are_reported(root_client):
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now().isoformat())
    task_result("SUCCESS")
    task_result("FAILURE", "imports.run_job")
    task_result("STARTED", "imports.run_job", when=timezone.now() - timedelta(hours=3))
    body = root_client.get(f"{BASE}/celery").json()
    assert body["task_results"]["status"] == "degraded" and body["task_results"]["possibly_stuck_started"] == 1
    assert body["status"] == "degraded"
    jobs = root_client.get(f"{BASE}/jobs").json()["celery_failures_last_24h"]
    assert jobs["total"] == 1 and jobs["by_task"][0]["task"] == "imports.run_job"


def test_celery_results_backend_unavailable(root_client, monkeypatch):
    from django_celery_results.models import TaskResult

    def broken(*a, **k):
        raise OperationalError("no such table with secret-host.example")

    monkeypatch.setattr(TaskResult.objects, "filter", broken)
    cache.delete(HEARTBEAT_CACHE_KEY)
    response = root_client.get(f"{BASE}/celery")
    body = response.json()
    assert response.status_code == 200
    assert body["task_results"]["status"] == "unavailable" and body["task_results"]["error"] == "OperationalError"
    assert body["status"] == "unknown" and "secret-host" not in response.content.decode()
    assert root_client.get(f"{BASE}/events").status_code == 200  # other sections survive too


# ----------------------------------------------------------------------------------------- jobs / pipelines
def test_failed_and_pending_jobs_are_counted(root_client):
    make_import_job("queued")
    make_import_job("failed")
    make_import_job("running")  # no heartbeat -> stalled
    make_translation_job("queued", 1)
    make_translation_job("dead", 2)
    make_translation_job("failed", 3)
    body = root_client.get(f"{BASE}/jobs").json()
    assert body["imports"]["queued"] == 1 and body["imports"]["failed"] == 1 and body["imports"]["stalled"] == 1
    assert body["translations"]["queued"] == 1 and body["translations"]["dead_needs_staff"] == 1
    assert body["translations"]["failed_retrying"] == 1
    pipelines = root_client.get(f"{BASE}/pipelines").json()
    assert pipelines["translation_jobs_by_status"]["dead"] == 1 and pipelines["import_provider_mode"] == "fixture"


# ----------------------------------------------------------------------------------------- providers
def test_missing_provider_configuration_is_reported_not_hidden(root_client, settings):
    from apps.ai_assistant.models import AssistantConfig

    settings.AI_SETTINGS = {**settings.AI_SETTINGS, "api_key": "", "model": ""}
    settings.TRANSLATION_PROVIDER = "llm"
    settings.PAYMENT_PROVIDER_ADAPTERS = ["tests.test_stage6_monitoring.RealLikeGateway"]
    AssistantConfig.objects.update_or_create(pk=1, defaults={"provider": "anthropic"})
    providers = root_client.get(f"{BASE}/providers").json()
    assert providers["ai_assistant"]["status"] == "not_configured" and providers["ai_assistant"]["mode"] == "demo"
    assert providers["translation"]["status"] == "not_configured"
    real = next(p for p in providers["payments"] if p["key"] == "real_like")
    assert real["status"] == "not_configured"  # adapter exists, nobody configured it
    assert next(p for p in providers["shipping"] if p["key"] == "table")["status"] == "not_configured"


def test_payment_provider_states(root_client, settings):
    from apps.payments.models import PaymentProviderConfig

    settings.PAYMENT_PROVIDER_ADAPTERS = ["tests.test_stage6_monitoring.RealLikeGateway"]

    def status():
        providers = root_client.get(f"{BASE}/providers").json()["payments"]
        return next(p["status"] for p in providers if p["key"] == "real_like")

    cfg = PaymentProviderConfig.objects.create(key="real_like", is_enabled=False)
    assert status() == "disabled"
    cfg.is_enabled = True
    cfg.save()
    assert status() == "not_verified"
    cfg.eligibility_status, cfg.mode = "verified", "live"
    cfg.save()
    assert status() == "not_verified"  # live needs a recorded sandbox verification
    cfg.sandbox_verified_at = timezone.now()
    cfg.save()
    assert status() == "configured"
    mocks = root_client.get(f"{BASE}/providers").json()["payments"]
    assert all(p["status"] in ("mock", "disabled") for p in mocks if p["is_mock"])


def test_ai_provider_states(root_client, settings):
    from apps.ai_assistant.models import AssistantConfig

    settings.AI_SETTINGS = {**settings.AI_SETTINGS, "api_key": "sk-test-NOT-REAL", "model": "m"}
    config, _ = AssistantConfig.objects.update_or_create(pk=1, defaults={"provider": "anthropic", "enabled": True})

    def state():
        return root_client.get(f"{BASE}/providers").json()["ai_assistant"]

    assert state()["status"] == "not_verified"
    config.last_provider_test_ok, config.last_provider_test_at = True, timezone.now()
    config.save()
    assert state()["status"] == "configured" and state()["evidence"] == "stored_state"
    config.last_provider_test_ok, config.last_provider_test_error = False, "auth_failed for user@example.com"
    config.save()
    failing = state()
    assert failing["status"] == "failing" and "user@example.com" not in json.dumps(failing)
    config.enabled = False
    config.save()
    assert state()["status"] == "disabled"


def test_translation_fake_provider_is_labelled_mock(root_client, settings):
    settings.TRANSLATION_PROVIDER = "fake"
    assert root_client.get(f"{BASE}/providers").json()["translation"]["status"] == "mock"


def test_provider_section_survives_one_broken_part(root_client, monkeypatch):
    monkeypatch.setattr(monitoring, "_shipping", lambda: (_ for _ in ()).throw(RuntimeError("boom host=db.internal")))
    response = root_client.get(f"{BASE}/providers")
    body = response.json()
    assert body["shipping"] == {"status": "unavailable", "evidence": "none", "error": "RuntimeError"}
    assert "db.internal" not in response.content.decode() and body["payments"]


def test_a_failing_section_does_not_break_the_overview(root_client, monkeypatch):
    monkeypatch.setitem(monitoring._BUILDERS, "jobs", lambda: 1 / 0)
    body = root_client.get(BASE).json()
    assert body["jobs"]["status"] == "unavailable" and body["jobs"]["error"] == "ZeroDivisionError"
    assert body["health"]["readiness"] in ("ok", "failing")


# ------------------------------------------------------------------------------------------- health
def test_readiness_reflects_real_probe_results(root_client, monkeypatch):
    body = root_client.get(f"{BASE}/health").json()
    assert body["checks"]["database"]["status"] == "ok" and body["readiness"] == "ok"
    assert body["checks"]["database"]["evidence"] == "active_probe" and body["checks"]["database"]["vendor"]

    def down(url):
        raise ConnectionError("redis://:hunter2@cache.internal:6379")

    monkeypatch.setattr(health, "ping_redis", down)
    response = root_client.get(f"{BASE}/health")
    body = response.json()
    assert body["readiness"] == "failing" and body["checks"]["redis"]["status"] == "failing"
    assert body["checks"]["redis"]["error"] == "ConnectionError" and "hunter2" not in response.content.decode()


def test_database_vendor_is_what_is_connected_never_claimed(root_client):
    from django.db import connection

    assert root_client.get(f"{BASE}/health").json()["checks"]["database"]["vendor"] == connection.vendor
    assert "sql server" not in root_client.get(BASE).content.decode().lower()


# ------------------------------------------------------------------------------------------ redaction
def test_no_secrets_or_personal_data_in_output(root_client, make_user, settings):
    customer = make_user(email="private.customer@example.com", phone="+989121234567", first_name="Zahra")
    task_result(
        "FAILURE",
        "payments.reconcile",
        task_args=f"['{customer.email}']",
        task_kwargs="{'api_key': 'sk-live-SECRET123'}",
        result="Traceback ... password=hunter2 for private.customer@example.com",
        traceback="File x.py ... token=abc123",
    )
    settings.PAYMENT_PROVIDER_CREDENTIALS = {"fake": {"api_key": "sk-live-SECRET123", "secret": "s3cr3t"}}
    settings.AI_SETTINGS = {**settings.AI_SETTINGS, "api_key": "sk-ant-SECRET456", "model": "m"}
    text = root_client.get(BASE).content.decode()
    for needle in (
        "private.customer",
        "989121234567",
        "Zahra",
        "SECRET123",
        "SECRET456",
        "s3cr3t",
        "hunter2",
        "abc123",
    ):
        assert needle not in text, needle
    assert "payments.reconcile" in text  # the task name is useful and safe


def test_no_false_positive_redaction_in_normal_output(root_client):
    assert "[REDACTED]" not in root_client.get(BASE).content.decode()  # keys were chosen not to look sensitive


def test_payload_is_redacted_as_a_last_line_of_defence(monkeypatch):
    monkeypatch.setitem(
        monitoring._BUILDERS,
        "events",
        lambda: {"note": "mail me at a.b@example.com", "nested": {"api_key": "x", "email": "e@x.com"}},
    )
    out = monitoring.section("events")
    assert out == {"note": "mail me at [EMAIL]", "nested": {"api_key": "[REDACTED]", "email": "[REDACTED]"}}


def test_events_expose_counts_not_actors(root_client, make_staff):
    from apps.audit import services as audit

    audit.record("auth.login.failed", identifier_hint="x")
    audit.record("payment.flagged")
    body = root_client.get(f"{BASE}/events").json()
    assert body["security_and_payment_signals_last_24h"]["auth.login.failed"] == 1
    assert "actor" not in json.dumps(body) and body["application_logs"].startswith("not_available")
    assert SUPER_ADMIN
