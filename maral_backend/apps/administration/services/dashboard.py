"""
Administration dashboard. Two separate payloads with separate permissions:

* `operational()`  counts and states only, no money            -> `accounts.dashboard_view`
* `financial()`    revenue, profit, refunds, outstanding money -> `accounts.dashboard_finance_view`

Both read the database only. Opening the dashboard never starts an import, a translation, a rate refresh or any
provider request (exchange-rate freshness is computed from stored rates).
"""

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone
from django_celery_results.models import TaskResult

from apps.ai_assistant.models import InquiryStatus, PurchaseInquiry, UsageRecord
from apps.currencies.models import Currency, ExchangeRateSource, RateRoute
from apps.currencies.services.health import source_health
from apps.currencies.services.resolver import RateError, resolve_rate
from apps.imports.models import ImportJob, ImportJobItem, ItemStatus
from apps.imports.models import JobStatus as ImportJobStatus
from apps.orders.models import Order, OrderStatus
from apps.payments.models import Payment, PaymentStatus
from apps.product_sources.models import ExternalProduct
from apps.shipping.models import Shipment
from apps.translations.models import JobStatus as TranslationStatus
from apps.translations.models import TranslationJob

from ..money import CURRENCY
from . import finance

IN_PROGRESS = (
    OrderStatus.PAID,
    OrderStatus.PROCESSING,
    OrderStatus.PURCHASE_PENDING,
    OrderStatus.PURCHASED,
    OrderStatus.IN_TRANSIT,
    OrderStatus.CUSTOMS_PROCESSING,
    OrderStatus.READY_TO_SHIP,
    OrderStatus.SHIPPED,
)
REFUND_STATES = (OrderStatus.REFUND_PENDING, OrderStatus.PARTIALLY_REFUNDED, OrderStatus.REFUNDED)


def _envelope(kind: str, rng, now) -> dict:
    return {"dashboard": kind, "currency": CURRENCY, "range": rng.as_dict(), "generated_at": now}


def orders_block(rng) -> dict:
    """Orders PLACED in the range (cohort), counted by their CURRENT status."""
    qs = Order.objects.filter(placed_at__gte=rng.start, placed_at__lt=rng.end)
    agg = qs.aggregate(
        total=Count("pk"),
        pending=Count("pk", filter=Q(status=OrderStatus.PENDING_PAYMENT)),
        in_progress=Count("pk", filter=Q(status__in=IN_PROGRESS)),
        completed=Count("pk", filter=Q(status=OrderStatus.DELIVERED)),
        cancelled=Count("pk", filter=Q(status=OrderStatus.CANCELLED) | Q(cancelled_at__isnull=False)),
        refund_related=Count("pk", filter=Q(status__in=REFUND_STATES)),
    )
    by_status = {r["status"]: r["n"] for r in qs.order_by().values("status").annotate(n=Count("pk"))}
    return {**agg, "by_status": by_status}


def imports_block(rng) -> dict:
    products = ExternalProduct.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
    jobs = ImportJob.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
    return {
        "products_imported": {
            "total": products.count(),
            "by_data_origin": {
                r["data_origin"]: r["n"] for r in products.order_by().values("data_origin").annotate(n=Count("pk"))
            },
            "note": "`fixture` is demo data and never marketplace data.",
        },
        "pipeline_now": {
            r["pipeline_status"]: r["n"]
            for r in ExternalProduct.objects.order_by().values("pipeline_status").annotate(n=Count("pk"))
        },
        "jobs": {r["status"]: r["n"] for r in jobs.order_by().values("status").annotate(n=Count("pk"))},
        "failed_jobs": jobs.filter(status__in=[ImportJobStatus.FAILED, ImportJobStatus.PARTIALLY_FAILED]).count(),
        "failed_items": ImportJobItem.objects.filter(
            status=ItemStatus.FAILED, job__created_at__gte=rng.start, job__created_at__lt=rng.end
        ).count(),
        "listings_in_failed_state_now": ExternalProduct.objects.filter(pipeline_status="FAILED").count(),
    }


def translations_block() -> dict:
    counts = {r["status"]: r["n"] for r in TranslationJob.objects.order_by().values("status").annotate(n=Count("pk"))}
    pending = sum(
        counts.get(s, 0) for s in (TranslationStatus.QUEUED, TranslationStatus.RUNNING, TranslationStatus.FAILED)
    )
    return {
        "pending": pending,
        "dead_needs_staff": counts.get(TranslationStatus.DEAD, 0),
        "by_status": counts,
        "note": "Pending = queued + running + failed-and-retrying. Current queue state, not range-based.",
    }


def currency_block(now) -> dict:
    sources = [
        {
            "code": s.code,
            "provider": s.provider_key,
            "kind": s.kind,
            "enabled": s.is_enabled,
            "health": source_health(s, now),
            "last_success_at": s.last_success_at,
            "consecutive_failures": s.consecutive_failures,
        }
        for s in ExchangeRateSource.objects.all()
    ]
    routes, counts = [], {"ok": 0, "stale_fallback": 0, "unavailable": 0}
    for route in RateRoute.objects.filter(is_enabled=True):
        try:
            r = resolve_rate(route.base_id, route.quote_id, route.purpose, now)  # stored rates only, no provider call
            state = "stale_fallback" if r.is_stale else "ok"
            routes.append({"pair": f"{route.base_id}/{route.quote_id}", "purpose": route.purpose, "state": state,
                           "source": r.source_code, "rate_at": r.rate_at,
                           "age_seconds": int((now - r.rate_at).total_seconds()) if r.rate_at else None})  # fmt: skip
        except RateError as exc:
            state = "unavailable"
            routes.append(
                {
                    "pair": f"{route.base_id}/{route.quote_id}",
                    "purpose": route.purpose,
                    "state": state,
                    "reason": exc.code,
                }
            )
        counts[state] += 1
    missing = [
        c
        for c in Currency.objects.filter(is_source=True, is_active=True).values_list("code", flat=True)
        if not RateRoute.objects.filter(base=c, quote="IRR", purpose="purchase", is_enabled=True).exists()
    ]
    return {
        "sources": sources,
        "routes": routes,
        "routes_summary": counts,
        "source_currencies_without_purchase_route": missing,
    }


def payments_block(rng) -> dict:
    qs = Payment.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
    by = {}
    for r in qs.order_by().values("provider_mode", "status").annotate(n=Count("pk")):
        by.setdefault(r["provider_mode"] or "unknown", {})[r["status"]] = r["n"]
    return {
        "by_provider_mode_and_status": by,
        "live_attempts_open_now": Payment.objects.filter(
            status__in=[PaymentStatus.INITIATED, PaymentStatus.PENDING]
        ).count(),
        "needing_review_now": Payment.objects.filter(needs_review=True).count(),
        "note": "`live` is real money. `sandbox`, `mock` and `unknown` are not.",
    }


def shipping_block(rng) -> dict:
    shipments = Shipment.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
    return {
        "shipments_by_status": {
            r["status"]: r["n"] for r in shipments.order_by().values("status").annotate(n=Count("pk"))
        },
        "orders_ready_to_ship_now": Order.objects.filter(status=OrderStatus.READY_TO_SHIP).count(),
        "orders_shipped_now": Order.objects.filter(status=OrderStatus.SHIPPED).count(),
    }


def jobs_block(rng) -> dict:
    failed = TaskResult.objects.filter(status="FAILURE", date_done__gte=rng.start, date_done__lt=rng.end)
    top = failed.order_by().values("task_name").annotate(n=Count("pk")).order_by("-n", "task_name")[:10]
    return {
        "celery_task_failures": failed.count(),
        "by_task": [{"task": r["task_name"], "failures": r["n"]} for r in top],
        "translation_jobs_dead_now": TranslationJob.objects.filter(status=TranslationStatus.DEAD).count(),
        "note": "Task names and counts only; arguments and tracebacks are not exposed here.",
    }


def inquiries_block(rng) -> dict:
    pending = PurchaseInquiry.objects.filter(status__in=[InquiryStatus.NEW, InquiryStatus.UNDER_REVIEW])
    return {
        "pending": pending.count(),
        "new": pending.filter(status=InquiryStatus.NEW).count(),
        "under_review": pending.filter(status=InquiryStatus.UNDER_REVIEW).count(),
        "created_in_range": PurchaseInquiry.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end).count(),
    }


def ai_block(rng) -> dict:
    qs = UsageRecord.objects.filter(created_at__gte=rng.start, created_at__lt=rng.end)
    agg = qs.aggregate(
        requests=Count("pk"),
        input_tokens=Sum("input_tokens"),
        output_tokens=Sum("output_tokens"),
        avg_latency_ms=Avg("latency_ms"),
        demo=Count("pk", filter=Q(demo_mode=True)),
        flagged=Count("pk", filter=Q(flagged_content=True)),
    )
    return {
        "requests": agg["requests"],
        "by_status": {r["status"]: r["n"] for r in qs.order_by().values("status").annotate(n=Count("pk"))},
        "by_provider": {r["provider"]: r["n"] for r in qs.order_by().values("provider").annotate(n=Count("pk"))},
        "input_tokens": agg["input_tokens"] or 0,
        "output_tokens": agg["output_tokens"] or 0,
        "average_latency_ms": None if agg["avg_latency_ms"] is None else round(agg["avg_latency_ms"]),
        "demo_mode_requests": agg["demo"],
        "flagged_content_requests": agg["flagged"],
    }


def operational(rng, now=None) -> dict:
    now = now or timezone.now()
    return {
        **_envelope("operational", rng, now),
        "orders": orders_block(rng),
        "imports": imports_block(rng),
        "translations": translations_block(),
        "currency": currency_block(now),
        "payments": payments_block(rng),
        "shipping": shipping_block(rng),
        "background_jobs": jobs_block(rng),
        "purchase_inquiries": inquiries_block(rng),
        "ai_usage": ai_block(rng),
    }


def financial(rng, now=None) -> dict:
    now = now or timezone.now()
    return {
        **_envelope("financial", rng, now),
        "revenue": finance.revenue_summary(rng),
        "profit": finance.profit_summary(rng),
        "outstanding": finance.outstanding(now),
        "definitions": "docs/administration/FINANCIAL_DEFINITIONS.md",
    }
