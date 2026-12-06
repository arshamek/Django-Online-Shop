"""
Phase 12 reliability: health/readiness, error reporting, preflight gate, alerting, Celery wiring.
Status: written in Phase 12, NOT executed in the authoring environment (see docs/testing/TEST_REPORT.md).
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.administration.services import alerts
from apps.common import error_reporting, health, preflight
from tests.phase7_helpers import make_address, make_product, new_checkout, place_order, put_in_cart, setup_shop

BASE = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.django_db


# ======================================================================================== health / readiness
def test_liveness_touches_no_dependency(django_assert_num_queries):
    with django_assert_num_queries(0):
        response = APIClient().get("/health/")
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert response.json()["status"] == "ok"


def test_readiness_fails_closed_and_leaks_no_connection_details(monkeypatch):
    def broken(url):
        raise ConnectionError(f"cannot reach {url} password=s3cret-redis-pass")

    monkeypatch.setattr(health, "ping_redis", broken)
    response = APIClient().get("/ready/")
    assert response.status_code == 503 and response.json()["status"] == "not_ready"
    assert response.json()["checks"]["redis"]["error"] == "ConnectionError"  # class name only
    assert "s3cret" not in response.content.decode()


def test_readiness_fails_when_the_database_is_down(monkeypatch):
    monkeypatch.setattr(health, "ping_redis", lambda url: None)
    monkeypatch.setattr(health, "check_database", lambda: health.CheckResult("error", 1.0, "OperationalError"))
    response = APIClient().get("/ready/")
    assert response.status_code == 503 and response.json()["checks"]["database"]["status"] == "error"


def test_readiness_passes_when_everything_answers(monkeypatch):
    monkeypatch.setattr(health, "ping_redis", lambda url: None)
    response = APIClient().get("/ready/")
    assert response.status_code == 200 and response.json()["status"] == "ready"


# ======================================================================================== error reporting
def test_event_scrubbing_removes_bodies_cookies_query_strings_and_pii():
    event = {
        "message": "failed for sara@example.com +989121234567",
        "request": {
            "url": "https://api.example/api/v1/auth/password-reset/confirm?token=abc123",
            "headers": {"Authorization": "Bearer abcdefgh12345678", "Cookie": "__Secure-maral_sid=zzz"},
            "cookies": {"sid": "zzz"},
            "data": {"password": "hunter2hunter2"},
            "query_string": "token=abc123",
        },
        "user": {"id": 7, "email": "sara@example.com", "ip_address": "203.0.113.7"},
        "extra": {"api_key": "k-123456", "ok": "visible"},
    }
    out = error_reporting.scrub_event(event)
    flat = json.dumps(out)
    for leaked in ("abc123", "hunter2", "sara@example.com", "989121234567", "203.0.113.7", "k-123456", "zzz"):
        assert leaked not in flat, leaked
    assert out["user"] == {"id": 7} and out["extra"]["ok"] == "visible"
    assert out["request"]["url"] == "https://api.example/api/v1/auth/password-reset/confirm"


def test_event_that_cannot_be_scrubbed_is_dropped_not_sent():
    assert error_reporting.scrub_event(object()) is None  # fail closed


def test_error_reporting_stays_off_without_a_safe_dsn(monkeypatch):
    kw = {"environment": "production", "release": "t"}
    assert error_reporting.init_error_reporting(dsn="", **kw) is False
    assert error_reporting.init_error_reporting(dsn="http://k@o.example/1", **kw) is False  # https only
    monkeypatch.setitem(sys.modules, "sentry_sdk", None)  # simulates "package not installed"
    assert error_reporting.init_error_reporting(dsn="https://k@o.example/1", **kw) is False


# ======================================================================================== preflight gate
def good_conf(**over):
    conf = {
        "DEBUG": False, "TRUSTED_PROXY_COUNT": 1, "CORS_ALLOWED_ORIGINS": ["https://shop.example"],
        "CORS_ALLOW_ALL_ORIGINS": False, "CSRF_TRUSTED_ORIGINS": ["https://shop.example"],
        "SESSION_COOKIE_SAMESITE": "Lax", "SESSION_COOKIE_SECURE": True,
        "CACHES": {"default": {"BACKEND": "django_redis.cache.RedisCache"}},
        "PAYMENTS_ALLOW_FAKE_PROVIDER": False, "SHIPPING_ALLOW_MOCK_CARRIER": False,
        "CURRENCY_ALLOW_FIXTURE_PROVIDER": False, "TRANSLATION_ALLOW_FAKE_PROVIDER": False,
        "IMPORTS_ALLOW_FIXTURE_PUBLISH": False, "PAYMENT_PROVIDER_ADAPTERS": ["pkg.RealGateway"],
        "PAYMENTS_CALLBACK_BASE_URL": "https://api.shop.example", "IMPORTS_PROVIDER_MODE": "live",
        "AI_SETTINGS": {"provider": "anthropic"}, "PAYMENT_SETTINGS": {"gateway": ""},
        "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend", "EMAIL_HOST": "smtp.example",
        "SMS_BACKEND": "pkg.RealSMS",
        "DATABASES": {"default": {"USER": "maral_app", "OPTIONS": {"extra_params": "Encrypt=yes;TrustServerCertificate=no"}}},
        "API_DOCS_ENABLED": False, "ADMIN_URL": "ops-7f3a/",
        "STORAGES": {"default": {"BACKEND": "storages.backends.s3.S3Storage"}},
        "SENTRY_DSN": "https://k@o.ingest.example/1", "LOG_JSON": True,
    }  # fmt: skip
    return SimpleNamespace(**{**conf, **over})


def test_preflight_is_silent_for_a_correct_configuration():
    assert preflight.run_preflight(good_conf()) == []


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"DEBUG": True}, "P001"),
        ({"TRUSTED_PROXY_COUNT": 0}, "P010"),
        ({"CORS_ALLOWED_ORIGINS": []}, "P011"),
        ({"CORS_ALLOWED_ORIGINS": ["http://shop.example"]}, "P012"),
        ({"CORS_ALLOWED_ORIGINS": ["https://*.example"]}, "P012"),
        ({"CORS_ALLOW_ALL_ORIGINS": True}, "P013"),
        ({"CSRF_TRUSTED_ORIGINS": []}, "P014"),
        ({"CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}}, "P020"),
        ({"PAYMENTS_ALLOW_FAKE_PROVIDER": True}, "P030"),
        ({"SHIPPING_ALLOW_MOCK_CARRIER": True}, "P030"),
        ({"CURRENCY_ALLOW_FIXTURE_PROVIDER": True}, "P031"),
        ({"IMPORTS_ALLOW_FIXTURE_PUBLISH": True}, "P031"),
        ({"PAYMENTS_CALLBACK_BASE_URL": "http://api.shop.example"}, "P033"),
        ({"EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend"}, "P040"),
        ({"DATABASES": {"default": {"USER": "sa", "OPTIONS": {"extra_params": "Encrypt=yes"}}}}, "P052"),
        ({"DATABASES": {"default": {"USER": "u", "OPTIONS": {"extra_params": "Encrypt=no"}}}}, "P051"),
    ],
)
def test_preflight_blocks_unsafe_configuration(override, code):
    findings = preflight.run_preflight(good_conf(**override))
    assert any(f.code == code and f.severity == preflight.ERROR for f in findings), findings
    assert preflight.exit_code(findings) == 1


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"PAYMENT_PROVIDER_ADAPTERS": []}, "P032"),
        ({"IMPORTS_PROVIDER_MODE": "fixture"}, "P034"),
        ({"AI_SETTINGS": {"provider": "fake"}}, "P035"),
        ({"SMS_BACKEND": "apps.accounts.delivery.DisabledSMSBackend"}, "P042"),
        ({"DATABASES": {"default": {"USER": "u", "OPTIONS": {"extra_params": "TrustServerCertificate=yes"}}}}, "P050"),
        ({"API_DOCS_ENABLED": True}, "P060"),
        ({"ADMIN_URL": "admin/"}, "P061"),
        ({"STORAGES": {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}}}, "P070"),
        ({"SENTRY_DSN": ""}, "P080"),
    ],
)
def test_preflight_warns_about_open_decisions_without_blocking(override, code):
    findings = preflight.run_preflight(good_conf(**override))
    assert [f.code for f in findings] == [code] and findings[0].severity == preflight.WARNING
    assert preflight.exit_code(findings) == 0 and preflight.exit_code(findings, strict=True) == 1


def _preflight_cli(env_over):
    env = {
        "SECRET_KEY": "k" * 60 + "!x9@Qz", "ALLOWED_HOSTS": "api.example.com", "PATH": "/usr/bin:/bin",
        "DJANGO_SETTINGS_MODULE": "config.settings.production", **env_over,
    }  # fmt: skip
    return subprocess.run(
        [sys.executable, "manage.py", "preflight", "--json"], cwd=BASE, env=env, capture_output=True, text=True
    )


def test_preflight_command_fails_for_the_bare_minimum_production_environment():
    result = _preflight_cli({})
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert result.returncode == 1 and report["ok"] is False
    assert {"P010", "P011", "P014"} <= {f["code"] for f in report["findings"]}


def test_preflight_command_passes_for_a_properly_configured_production_environment():
    result = _preflight_cli(
        {
            "TRUSTED_PROXY_COUNT": "1", "CORS_ALLOWED_ORIGINS": "https://shop.example",
            "CSRF_TRUSTED_ORIGINS": "https://shop.example", "EMAIL_HOST": "smtp.example", "DB_USER": "maral_app",
            "DB_TRUST_SERVER_CERTIFICATE": "no", "DJANGO_ADMIN_URL": "ops-7f3a/",
        }
    )  # fmt: skip
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert result.returncode == 0 and report["ok"] is True, report
    assert not [f for f in report["findings"] if f["severity"] == "ERROR"]


# ======================================================================================== alerting
def test_alerts_are_derived_from_the_monitoring_overview():
    overview = {
        "health": {"checks": {"database": {"status": "ok"}, "redis": {"status": "failing"}}},
        "celery": {"status": "degraded", "queues": {"status": "unavailable"}},
        "providers": {
            "payments": [{"provider": "zarinpal", "status": "failing"}, {"provider": "mock_intl", "status": "mock"}],
            "ai_assistant": {"status": "unknown"},
        },
    }
    found = {(a.severity, a.component) for a in alerts.collect_alerts(overview)}
    assert found == {
        ("critical", "health.checks.redis"),
        ("warning", "celery"),
        ("warning", "celery.queues"),
        ("critical", "providers.payments.zarinpal"),
    }
    strict = {a.component for a in alerts.collect_alerts(overview, strict=True)}
    assert "providers.ai_assistant" in strict
    assert alerts.exit_code(alerts.collect_alerts(overview)) == 2
    assert alerts.exit_code([]) == 0


def _live_payment(make_user, login):
    setup_shop()
    user = make_user()
    client = login(user)
    _, (variant,) = make_product({})
    put_in_cart(client, variant)
    return place_order(client, new_checkout(client, make_address(user)), key="alert-1").json()


def test_payment_alerts_flag_review_queue_stuck_payments_and_missing_reconciliation(make_user, login):
    from datetime import timedelta

    from django.utils import timezone

    from apps.payments.models import Payment, ReconciliationRun

    assert alerts.payment_alerts() == []  # nothing at risk, nothing to say
    _live_payment(make_user, login)
    components = {a.component: a.severity for a in alerts.payment_alerts()}
    assert components == {"payments.reconciliation": "critical"}  # money exists, reconciliation never ran

    ReconciliationRun.objects.create()
    assert alerts.payment_alerts() == []
    ReconciliationRun.objects.update(started_at=timezone.now() - timedelta(hours=3))
    assert {a.component for a in alerts.payment_alerts()} == {"payments.reconciliation"}

    ReconciliationRun.objects.create()
    Payment.objects.update(needs_review=True, created_at=timezone.now() - timedelta(hours=3))
    got = {a.component for a in alerts.payment_alerts()}
    assert "payments.review_queue" in got and "payments.stuck_live" in got


def test_ops_status_exit_codes_and_deduplicated_notification(monkeypatch):
    from apps.administration.management.commands import ops_status

    sent = []
    monkeypatch.setattr(ops_status, "post_webhook", lambda url, payload: sent.append(payload) or True)
    monkeypatch.setenv("OPS_ALERT_WEBHOOK_URL", "https://hooks.example/alert")

    monkeypatch.setattr(alerts, "evaluate", lambda **kw: [])
    with pytest.raises(SystemExit) as ok:
        call_command("ops_status")
    assert ok.value.code == 0 and sent == []

    critical = [alerts.Alert("critical", "providers.payments.zarinpal", "status is failing")]
    monkeypatch.setattr(alerts, "evaluate", lambda **kw: critical)
    for _ in range(2):
        with pytest.raises(SystemExit) as bad:
            call_command("ops_status", "--notify")
        assert bad.value.code == 2
    assert len(sent) == 1  # the same alert set is not re-sent on every run
    assert set(sent[0]) == {"service", "version", "alerts"}


def test_alert_webhook_refuses_plain_http():
    from apps.administration.management.commands.ops_status import post_webhook

    assert post_webhook("http://hooks.example/alert", {"a": 1}) is False


# ======================================================================================== celery wiring
def test_every_beat_entry_points_to_a_registered_task_on_a_consumed_queue(settings):
    from config.celery import app

    app.loader.import_default_modules()
    for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
        assert entry["task"] in app.tasks, f"beat entry {name!r} points to unknown task {entry['task']!r}"
        assert entry["options"]["queue"] in settings.CELERY_QUEUE_NAMES, name


def test_production_worker_consumes_every_declared_queue(settings):
    compose = (BASE / "deploy" / "docker-compose.prod.yml").read_text()
    consumed = set(re.search(r"-Q\s+([a-z_,]+)", compose).group(1).split(","))
    assert consumed == set(settings.CELERY_QUEUE_NAMES), "a queue nobody consumes silently drops its tasks"
    assert "beat" in compose and "--schedule" in compose  # exactly one scheduler, with a writable schedule file
