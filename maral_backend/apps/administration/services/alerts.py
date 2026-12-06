"""
Operational alerts (Phase 12). Turns the read-only monitoring overview plus a few payment checks into a list of alerts
with a severity, for an EXTERNAL watcher (`manage.py ops_status`, the `watchdog` compose service).

Why external: if Celery or Redis is down, a Celery task cannot report that Celery is down.

The decision logic (`collect_alerts`, `payment_alerts`) is pure/small so it is unit-tested without any provider.
Alert messages are built here from fixed text and component names: no customer data, no secrets, no exception text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

CRITICAL, WARNING = "critical", "warning"
_SEVERITY = {"failing": CRITICAL, "degraded": WARNING, "unavailable": WARNING}
_STRICT_EXTRA = {"unknown": WARNING, "not_verified": WARNING}


@dataclass(frozen=True)
class Alert:
    severity: str
    component: str
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


def _label(node, index) -> str:
    if isinstance(node, dict):
        for key in ("provider", "key", "code", "name"):
            if isinstance(node.get(key), str):
                return node[key]
    return str(index)


def _walk(node, path: tuple[str, ...]):
    if isinstance(node, dict):
        status = node.get("status")
        if isinstance(status, str):
            yield path, status
        for key, value in node.items():
            if key != "status" and isinstance(value, (dict, list)):
                yield from _walk(value, (*path, str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, (*path, _label(value, index)))


def collect_alerts(overview: dict, *, strict: bool = False) -> list[Alert]:
    severity = {**_SEVERITY, **(_STRICT_EXTRA if strict else {})}
    alerts = []
    for path, status in _walk(overview, ()):
        level = severity.get(status)
        if level and path:
            alerts.append(Alert(level, ".".join(path), f"status is {status}"))
    return alerts


def payment_alerts(now=None) -> list[Alert]:
    from apps.payments.models import LIVE, Payment, ReconciliationRun

    now = now or timezone.now()
    alerts = []
    review = Payment.objects.filter(needs_review=True).count()
    if review:
        alerts.append(Alert(WARNING, "payments.review_queue", f"{review} payment(s) await finance review"))
    stuck = Payment.objects.filter(status__in=LIVE, created_at__lt=now - timedelta(hours=2)).count()
    if stuck:
        alerts.append(Alert(WARNING, "payments.stuck_live", f"{stuck} payment(s) unresolved for more than 2 hours"))
    interval = max(int(settings.PAYMENTS_RECONCILE_INTERVAL_MINUTES), 1)
    last = ReconciliationRun.objects.order_by("-started_at").values_list("started_at", flat=True).first()
    exposed = Payment.objects.filter(created_at__gte=now - timedelta(days=7)).exists()
    if exposed and (last is None or last < now - timedelta(minutes=interval * 3)):
        alerts.append(
            Alert(CRITICAL, "payments.reconciliation", f"no reconciliation run in the last {interval * 3} minutes")
        )
    return alerts


def evaluate(*, probe_workers: bool = True, strict: bool = False) -> list[Alert]:
    from . import monitoring

    alerts = collect_alerts(monitoring.overview(probe_workers=probe_workers), strict=strict)
    alerts += payment_alerts()
    return sorted(alerts, key=lambda a: (a.severity != CRITICAL, a.component))


def exit_code(alerts: list[Alert]) -> int:
    if any(a.severity == CRITICAL for a in alerts):
        return 2
    return 1 if alerts else 0
