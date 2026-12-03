"""
System monitoring for staff (Phase 10, Stage 6). Read-only.

What this module will and will not do
-------------------------------------
* It never calls a payment, shipping, AI, translation, marketplace or exchange-rate provider. Provider entries are
  built from configuration and from results the application already stored (payments, jobs, staff provider tests).
* The only active probes are local and cheap: a `SELECT 1`, a Redis `PING` (2 s timeout) and, for the broker queues,
  `LLEN`. A Celery worker `inspect().ping()` is available only on request (`probe_workers=True`, 1 s timeout).
* Every entry says how its status was obtained (`evidence`) so nobody mistakes "configured" for "working":

  evidence        meaning
  --------------  -------------------------------------------------------------------------------------------
  active_probe    checked during this request
  stored_state    derived from rows / timestamps the application stored earlier (`as_of` says how old)
  configuration   derived from settings / admin configuration only; reachability was NOT checked
  none            nothing is known

  status          meaning
  --------------  -------------------------------------------------------------------------------------------
  ok              the evidence is fresh and positive (a probe passed now, or stored results are within threshold)
  configured      configuration is complete (and admin-verified where required); the service was NOT probed
  degraded        evidence of a partial problem (stale, some failures, a fallback in use)
  failing         a probe or recent stored results show failure
  not_verified    enabled but a required verification (eligibility, provider test) is missing
  mock            a mock / demo / fixture implementation is in use: not a real integration
  disabled        deliberately off
  not_configured  required configuration is missing
  unknown         not checked and no stored evidence
  unavailable     the check itself could not run (e.g. the result backend could not be queried)

Output carries no secrets, no personal customer data, no task arguments / results / tracebacks and no connection
strings: exception class names only. As a last line of defence the payload is passed through `redact_value(pii=True)`.
"""

from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Count, Max, Min, Q
from django.utils import timezone

from apps.common import health as health_checks
from apps.common.redaction import redact_text, redact_value
from apps.common.tasks import HEARTBEAT_CACHE_KEY

OK, CONFIGURED, DEGRADED, FAILING = "ok", "configured", "degraded", "failing"
NOT_VERIFIED, MOCK, DISABLED, NOT_CONFIGURED = "not_verified", "mock", "disabled", "not_configured"
UNKNOWN, UNAVAILABLE = "unknown", "unavailable"
STATUSES = (OK, CONFIGURED, DEGRADED, FAILING, NOT_VERIFIED, MOCK, DISABLED, NOT_CONFIGURED, UNKNOWN, UNAVAILABLE)
EVIDENCE = ("active_probe", "stored_state", "configuration", "none")

RECENT = timedelta(hours=24)
STUCK_STARTED = timedelta(hours=1)  # a Celery task reported STARTED this long ago has probably lost its worker
RECENT_ERRORS_LIMIT = 20
SECTIONS = ("health", "celery", "jobs", "pipelines", "providers", "events")


def _entry(status: str, evidence: str, **details) -> dict:
    assert status in STATUSES and evidence in EVIDENCE
    return {"status": status, "evidence": evidence, **details}


def _error_name(exc: Exception) -> str:
    return type(exc).__name__  # class name only: messages can carry hostnames, DSNs or data


def _from_probe(result) -> dict:
    return _entry(
        OK if result.status == "ok" else FAILING,
        "active_probe",
        latency_ms=result.latency_ms,
        error=result.error,
        checked_at=timezone.now(),
    )


# ---------------------------------------------------------------------------------------------------- health
def health() -> dict:
    """Application liveness info, readiness (database, Redis, broker) and pending migrations."""
    checks = {
        "database": _from_probe(health_checks.check_database()),
        "redis": _from_probe(health_checks.check_redis()),
    }
    broker = health_checks.check_broker()
    if broker is not None:
        checks["broker"] = _from_probe(broker)
    checks["database"]["vendor"] = connection.vendor  # what is actually connected, e.g. "sqlite" or "microsoft"
    checks["migrations"] = _migrations()
    ready = all(c["status"] == OK for name, c in checks.items() if name != "migrations")
    return {
        "application": {
            "service": "maral-backend",
            "version": settings.APP_VERSION,
            "commit": settings.GIT_COMMIT,
            "debug": bool(settings.DEBUG),
            "time": timezone.now(),
        },
        "readiness": OK if ready else FAILING,
        "readiness_note": "Database, Redis and (if separate) the broker answered a probe. Celery workers are not part of it.",
        "checks": checks,
    }


def _migrations() -> dict:
    try:
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    except Exception as exc:  # noqa: BLE001 - a monitoring page must not raise
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))
    return _entry(OK if not pending else DEGRADED, "active_probe", pending=len(pending), checked_at=timezone.now())


# ---------------------------------------------------------------------------------------------------- celery
def celery(*, probe_workers: bool = False) -> dict:
    """
    Celery status from available evidence: the beat heartbeat, stored task results, the broker queues.
    Workers are only pinged when `probe_workers` is set. No evidence is reported as `unknown`, never as healthy.
    """
    now = timezone.now()
    heartbeat = _heartbeat(now)
    results = _task_results(now)
    queues = _queues()
    workers = _workers(probe_workers)

    if heartbeat["status"] == OK:
        overall = OK if results["status"] in (OK, UNKNOWN) else DEGRADED
    elif results.get("last_success_at") and now - results["last_success_at"] < timedelta(hours=1):
        overall = DEGRADED  # tasks are completing but the heartbeat is missing: beat may be down
    elif heartbeat["status"] == UNKNOWN and results["status"] in (UNKNOWN, UNAVAILABLE):
        overall = UNKNOWN
    else:
        overall = DEGRADED if results["status"] != FAILING else FAILING
    return {
        "status": overall,
        "summary_note": "Derived from the beat heartbeat and stored task results; see each part for its evidence.",
        "heartbeat": heartbeat,
        "task_results": results,
        "queues": queues,
        "workers": workers,
    }


def _heartbeat(now) -> dict:
    try:
        raw = cache.get(HEARTBEAT_CACHE_KEY)
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))
    if not raw:
        return _entry(
            UNKNOWN,
            "none",
            note="No heartbeat in the cache: beat/worker may be down, the cache may have been flushed, or the cache "
            "is per-process (local memory).",
        )
    from django.utils.dateparse import parse_datetime

    beat_at = parse_datetime(str(raw))
    if beat_at is None:
        return _entry(UNKNOWN, "stored_state", note="Unreadable heartbeat value.")
    limit = timedelta(seconds=settings.BEAT_HEARTBEAT_SECONDS * 3)
    age = now - beat_at
    return _entry(
        OK if age <= limit else DEGRADED,
        "stored_state",
        as_of=beat_at,
        age_seconds=int(age.total_seconds()),
        stale_after_seconds=int(limit.total_seconds()),
    )


def _task_results(now) -> dict:
    try:
        from django_celery_results.models import TaskResult

        window = TaskResult.objects.filter(date_done__gte=now - RECENT)
        counts = {r["status"]: r["n"] for r in window.order_by().values("status").annotate(n=Count("pk"))}
        last_success = TaskResult.objects.filter(status="SUCCESS").aggregate(t=Max("date_done"))["t"]
        last_failure = TaskResult.objects.filter(status="FAILURE").aggregate(t=Max("date_done"))["t"]
        stuck = TaskResult.objects.filter(status="STARTED", date_created__lt=now - STUCK_STARTED).count()
    except Exception as exc:  # noqa: BLE001 - result backend missing / unreachable
        return _entry(UNAVAILABLE, "none", error=_error_name(exc), note="Stored task results could not be read.")
    total = sum(counts.values())
    failures = counts.get("FAILURE", 0)
    if not total and last_success is None and last_failure is None:
        status = UNKNOWN  # nothing was ever stored: do not call it healthy
    elif failures and failures * 2 >= max(total, 1):
        status = FAILING
    elif failures or stuck:
        status = DEGRADED
    else:
        status = OK
    return _entry(
        status,
        "stored_state",
        window_hours=int(RECENT.total_seconds() // 3600),
        by_status_last_24h=counts,
        last_success_at=last_success,
        last_failure_at=last_failure,
        possibly_stuck_started=stuck,
        note="Task names, counts and times only. Arguments, results and tracebacks are never exposed here.",
    )


def _queues() -> dict:
    url = settings.CELERY_BROKER_URL
    if not url.startswith(("redis://", "rediss://")):
        return _entry(UNKNOWN, "none", note="Queue length is only readable for a Redis broker.")
    names = {getattr(settings, "CELERY_TASK_DEFAULT_QUEUE", "celery")}
    for queue in getattr(settings, "CELERY_TASK_QUEUES", None) or ():
        names.add(getattr(queue, "name", str(queue)))
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
        try:
            lengths = {name: int(client.llen(name)) for name in sorted(names)}
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))
    return _entry(OK, "active_probe", waiting_messages=lengths, checked_at=timezone.now())


def _workers(probe: bool) -> dict:
    if not probe:
        return _entry(UNKNOWN, "none", note="Workers were not pinged. Request it explicitly with ?probe_workers=true.")
    try:
        from config.celery import app

        replies = app.control.inspect(timeout=1.0).ping() or {}
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))
    if not replies:
        return _entry(FAILING, "active_probe", responding=0, note="No worker answered within 1 second.")
    return _entry(OK, "active_probe", responding=len(replies), checked_at=timezone.now())


# ------------------------------------------------------------------------------------------------------ jobs
def jobs() -> dict:
    """Failed and pending background work, by area. Counts and ages only (no payloads)."""
    from apps.imports.models import ACTIVE_STATUSES, ImportJob
    from apps.imports.models import JobStatus as ImportStatus
    from apps.payments.models import Payment, PaymentStatus
    from apps.translations.models import JobStatus as TStatus
    from apps.translations.models import TranslationJob

    now = timezone.now()
    out: dict = {"as_of": now, "evidence": "stored_state"}
    try:
        stale_cutoff = now - timedelta(minutes=settings.IMPORTS_STALE_JOB_MINUTES)
        imports = ImportJob.objects.aggregate(
            queued=Count("pk", filter=Q(status=ImportStatus.QUEUED)),
            running=Count("pk", filter=Q(status=ImportStatus.RUNNING)),
            waiting=Count("pk", filter=Q(status=ImportStatus.WAITING)),
            failed=Count("pk", filter=Q(status=ImportStatus.FAILED, updated_at__gte=now - RECENT)),
            partially_failed=Count("pk", filter=Q(status=ImportStatus.PARTIALLY_FAILED, updated_at__gte=now - RECENT)),
            stalled=Count(
                "pk",
                filter=Q(status=ImportStatus.RUNNING)
                & (Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=stale_cutoff)),
            ),
            oldest_active=Min("created_at", filter=Q(status__in=ACTIVE_STATUSES)),
        )
        imports["oldest_active_age_seconds"] = _age(now, imports.pop("oldest_active"))
        out["imports"] = {**imports, "failed_window": "last 24 hours"}
    except Exception as exc:  # noqa: BLE001
        out["imports"] = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    try:
        tcut = now - timedelta(minutes=settings.TRANSLATION_STALE_JOB_MINUTES)
        translations = TranslationJob.objects.aggregate(
            queued=Count("pk", filter=Q(status=TStatus.QUEUED)),
            running=Count("pk", filter=Q(status=TStatus.RUNNING)),
            failed_retrying=Count("pk", filter=Q(status=TStatus.FAILED)),
            dead_needs_staff=Count("pk", filter=Q(status=TStatus.DEAD)),
            stalled=Count("pk", filter=Q(status=TStatus.RUNNING, locked_at__lt=tcut)),
            oldest_queued=Min("next_attempt_at", filter=Q(status=TStatus.QUEUED)),
        )
        translations["oldest_queued_age_seconds"] = _age(now, translations.pop("oldest_queued"))
        out["translations"] = translations
    except Exception as exc:  # noqa: BLE001
        out["translations"] = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    try:
        out["payments"] = {
            "open_attempts": Payment.objects.filter(
                status__in=(PaymentStatus.INITIATED, PaymentStatus.PENDING)
            ).count(),
            "needing_review": Payment.objects.filter(needs_review=True).count(),
            "failed_last_24h": Payment.objects.filter(
                status=PaymentStatus.FAILED, updated_at__gte=now - RECENT
            ).count(),
        }
    except Exception as exc:  # noqa: BLE001
        out["payments"] = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    out["celery_failures_last_24h"] = _celery_failures(now)
    return out


def _age(now, then) -> int | None:
    return int((now - then).total_seconds()) if then else None


def _celery_failures(now) -> dict:
    try:
        from django_celery_results.models import TaskResult

        failed = TaskResult.objects.filter(status="FAILURE", date_done__gte=now - RECENT)
        by_task = (
            failed.order_by().values("task_name").annotate(n=Count("pk"), last=Max("date_done")).order_by("-n")[:10]
        )
        return {
            "total": failed.count(),
            "by_task": [{"task": r["task_name"], "failures": r["n"], "last_at": r["last"]} for r in by_task],
        }
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))


# ------------------------------------------------------------------------------------------------- pipelines
def pipelines() -> dict:
    """Import and translation processing: where listings / translations currently sit."""
    from apps.product_sources.models import ExternalProduct
    from apps.translations.models import TranslationJob

    try:
        imports = {
            r["pipeline_status"]: r["n"]
            for r in ExternalProduct.objects.order_by().values("pipeline_status").annotate(n=Count("pk"))
        }
        translations = {
            r["status"]: r["n"] for r in TranslationJob.objects.order_by().values("status").annotate(n=Count("pk"))
        }
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))
    return {
        "evidence": "stored_state",
        "as_of": timezone.now(),
        "import_listings_by_pipeline_status": imports,
        "translation_jobs_by_status": translations,
        "import_provider_mode": settings.IMPORTS_PROVIDER_MODE,
        "note": "`fixture` import mode means demo data only; no marketplace was contacted.",
    }


# ---------------------------------------------------------------------------------------------- providers
def providers() -> dict:
    """Provider status from configuration and stored results. No provider is contacted."""
    return {
        "note": "No provider is contacted by this page. `configured` means set up, NOT reachable or working.",
        "payments": _safely(_payments),
        "shipping": _safely(_shipping),
        "ai_assistant": _safely(_ai),
        "translation": _safely(_translation),
        "exchange_rates": _safely(_exchange_rates),
        "import_sources": _safely(_import_sources),
    }


def _safely(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return _entry(UNAVAILABLE, "none", error=_error_name(exc))


def _payments() -> list[dict]:
    from apps.payments.models import EligibilityStatus, Payment, PaymentProviderConfig, PaymentStatus, ProviderMode
    from apps.payments.providers import registry

    now = timezone.now()
    configs = {c.key: c for c in PaymentProviderConfig.objects.all()}
    stats = {
        r["provider"]: r
        for r in Payment.objects.order_by()
        .values("provider")
        .annotate(
            last_verified=Max("verified_at"),
            failed_24h=Count("pk", filter=Q(status=PaymentStatus.FAILED, updated_at__gte=now - RECENT)),
            captured_24h=Count("pk", filter=Q(status=PaymentStatus.CAPTURED, updated_at__gte=now - RECENT)),
        )
    }
    credentials = getattr(settings, "PAYMENT_PROVIDER_CREDENTIALS", {}) or {}
    rows = []
    for key, adapter in sorted(registry.adapters().items()):
        config, st = configs.get(key), stats.get(key, {})
        caps = adapter.capabilities
        if caps.is_mock:
            status = DISABLED if config is not None and not config.is_enabled else MOCK
        elif config is None:
            status = NOT_CONFIGURED
        elif not config.is_enabled:
            status = DISABLED
        elif config.eligibility_status != EligibilityStatus.VERIFIED:
            status = NOT_VERIFIED
        elif config.mode == ProviderMode.LIVE and config.sandbox_verified_at is None:
            status = NOT_VERIFIED
        else:
            status = CONFIGURED
        rows.append(
            _entry(
                status,
                "configuration",
                key=key,
                kind=caps.kind,
                is_mock=caps.is_mock,
                mode=getattr(config, "mode", None),
                enabled=bool(config and config.is_enabled),
                eligibility=getattr(config, "eligibility_status", None),
                sandbox_verified_at=getattr(config, "sandbox_verified_at", None),
                access_configured=bool(credentials.get(key)),  # a yes/no, never the value
                last_server_verification_at=st.get("last_verified"),
                captured_last_24h=st.get("captured_24h", 0),
                failed_last_24h=st.get("failed_24h", 0),
                note="Reachability of the provider was not checked.",
            )
        )
    return rows


def _shipping() -> list[dict]:
    from apps.shipping.models import Shipment, ShippingMethod
    from apps.shipping.providers import registry

    methods = {
        r["provider_key"]: r["n"]
        for r in ShippingMethod.objects.filter(is_active=True).order_by().values("provider_key").annotate(n=Count("pk"))
    }
    last_sync = {
        r["provider_key"]: r["t"]
        for r in Shipment.objects.order_by().values("provider_key").annotate(t=Max("last_synced_at"))
    }
    rows = []
    for key, adapter in sorted(registry.adapters().items()):
        active = methods.get(key, 0)
        if adapter.capabilities.is_mock:
            status = MOCK
        elif active == 0:
            status = NOT_CONFIGURED
        else:
            status = CONFIGURED
        rows.append(
            _entry(
                status,
                "configuration",
                key=key,
                is_mock=adapter.capabilities.is_mock,
                active_methods=active,
                last_tracking_sync_at=last_sync.get(key),
                note="Own tariff tables: nothing external to reach."
                if key == "table"
                else "Carrier was not contacted.",
            )
        )
    return rows


def _ai() -> dict:
    from apps.ai_assistant.models import AssistantConfig, UsageRecord
    from apps.ai_assistant.services.providers import factory

    config = AssistantConfig.load()
    choice = factory.resolve(config)  # builds the adapter object only; no network call
    now = timezone.now()
    usage = UsageRecord.objects.filter(created_at__gte=now - RECENT).aggregate(
        requests=Count("pk"),
        provider_errors=Count("pk", filter=Q(status="provider_error")),
        fallbacks=Count("pk", filter=Q(status="fallback")),
        demo=Count("pk", filter=Q(demo_mode=True)),
    )
    if not config.enabled:
        status, evidence = DISABLED, "configuration"
    elif choice.demo_mode and not choice.configured:
        status, evidence = NOT_CONFIGURED, "configuration"  # live provider wanted, credentials missing, demo in use
    elif choice.demo_mode:
        status, evidence = MOCK, "configuration"
    elif config.last_provider_test_ok is False:
        status, evidence = FAILING, "stored_state"
    elif choice.verified:
        status, evidence = CONFIGURED, "stored_state"  # a staff provider test passed at `last_test_at`
    else:
        status, evidence = NOT_VERIFIED, "configuration"
    return _entry(
        status,
        evidence,
        enabled=config.enabled,
        provider=choice.provider.name,
        model=choice.provider.model or None,
        mode="demo" if choice.demo_mode else "live",
        access_configured=bool(settings.AI_SETTINGS.get("api_key")),
        last_test_at=config.last_provider_test_at,
        last_test_ok=config.last_provider_test_ok,
        last_test_error=redact_text(config.last_provider_test_error) or None,
        usage_last_24h=usage,
        note="Only a staff-run provider test proves the live provider works; none is run by this page.",
    )


def _translation() -> dict:
    from apps.translations.models import JobStatus, TranslationJob

    key = settings.TRANSLATION_PROVIDER
    ai = settings.AI_SETTINGS
    has_key = bool(ai.get("translation_api_key") or ai.get("api_key"))
    jobs = TranslationJob.objects.aggregate(
        last_ok=Max("finished_at", filter=Q(status=JobStatus.SUCCEEDED)),
        failed_24h=Count(
            "pk", filter=Q(status__in=(JobStatus.FAILED, JobStatus.DEAD), updated_at__gte=timezone.now() - RECENT)
        ),
    )
    if key == "fake":
        status = MOCK
    elif key == "llm":
        status = CONFIGURED if has_key else NOT_CONFIGURED
        if status == CONFIGURED and jobs["failed_24h"] and not jobs["last_ok"]:
            status = DEGRADED
    else:
        status = NOT_CONFIGURED
    return _entry(
        status,
        "configuration",
        provider=key,
        access_configured=has_key,
        last_successful_job_at=jobs["last_ok"],
        failed_jobs_last_24h=jobs["failed_24h"],
        note="`mock` = the fake provider: translations are placeholders, not machine translation.",
    )


def _exchange_rates() -> list[dict]:
    from apps.currencies.models import ExchangeRateSource, Health
    from apps.currencies.services.health import source_health

    mapping = {
        Health.HEALTHY: OK,
        Health.DEGRADED: DEGRADED,
        Health.FAILING: FAILING,
        Health.DISABLED: DISABLED,
        Health.UNKNOWN: UNKNOWN,
    }
    now = timezone.now()
    return [
        _entry(
            mapping.get(health_value := source_health(src, now), UNKNOWN),
            "stored_state",
            code=src.code,
            provider=src.provider_key,
            kind=src.kind,
            enabled=src.is_enabled,
            last_success_at=src.last_success_at,
            last_attempt_at=src.last_attempt_at,
            consecutive_failures=src.consecutive_failures,
            health=str(health_value),
        )
        for src in ExchangeRateSource.objects.all().order_by("code")
    ]


def _import_sources() -> dict:
    mode = settings.IMPORTS_PROVIDER_MODE
    creds = settings.IMPORTS_CREDENTIALS
    trendyol = creds.get("trendyol", {})
    return {
        "mode": mode,
        "status": MOCK if mode == "fixture" else UNKNOWN,
        "evidence": "configuration",
        "trendyol_api_access_configured": bool(trendyol.get("api_key") and trendyol.get("api_secret")),
        "namshi_feed_configured": bool(creds.get("namshi", {}).get("feed_path")),
        "note": "No marketplace API is contacted here. Fixture mode never reads real marketplace data.",
    }


# ------------------------------------------------------------------------------------------------- events
def events() -> dict:
    """
    Recent operational warnings and errors that are safely available: failed Celery tasks (name + time), failed
    payments / translation jobs / import jobs (counts) and security-relevant audit counts (counts only, no actors).
    Application log output goes to stdout and is not stored by the application, so it is not available here.
    """
    from apps.audit.models import AuditLog

    now = timezone.now()
    out: dict = {
        "as_of": now,
        "evidence": "stored_state",
        "application_logs": "not_available: the application logs to stdout; read them from your log collector.",
    }
    try:
        from django_celery_results.models import TaskResult

        recent = (
            TaskResult.objects.filter(status="FAILURE")
            .order_by("-date_done")
            .values_list("task_name", "date_done")[:RECENT_ERRORS_LIMIT]
        )
        out["recent_failed_tasks"] = [{"task": name, "at": at} for name, at in recent]
    except Exception as exc:  # noqa: BLE001
        out["recent_failed_tasks"] = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    try:
        watched = (
            "auth.login.failed",
            "auth.login.blocked",
            "auth.account.locked",
            "payment.flagged",
            "payment.refund_failed",
        )
        counts = {
            r["action"]: r["n"]
            for r in AuditLog.objects.filter(created_at__gte=now - RECENT, action__in=watched)
            .order_by()
            .values("action")
            .annotate(n=Count("pk"))
        }
        out["security_and_payment_signals_last_24h"] = {a: counts.get(a, 0) for a in watched}
    except Exception as exc:  # noqa: BLE001
        out["security_and_payment_signals_last_24h"] = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    return out


# ------------------------------------------------------------------------------------------------ assembly
_BUILDERS = {
    "health": health,
    "celery": celery,
    "jobs": jobs,
    "pipelines": pipelines,
    "providers": providers,
    "events": events,
}


def section(name: str, *, probe_workers: bool = False) -> dict:
    """One section, redacted. A section that raises is reported as `unavailable` instead of failing the page."""
    try:
        payload = celery(probe_workers=probe_workers) if name == "celery" else _BUILDERS[name]()
    except Exception as exc:  # noqa: BLE001
        payload = _entry(UNAVAILABLE, "none", error=_error_name(exc))
    return redact_value(payload, pii=True)


def overview(*, probe_workers: bool = False) -> dict:
    return {
        "generated_at": timezone.now(),
        "legend": "status: ok | configured | degraded | failing | not_verified | mock | disabled | not_configured | unknown | unavailable; evidence: active_probe | stored_state | configuration | none",
        **{name: section(name, probe_workers=probe_workers) for name in SECTIONS},
    }
