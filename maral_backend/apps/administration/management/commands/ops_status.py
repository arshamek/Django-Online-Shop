"""
`python manage.py ops_status [--probe-workers] [--strict] [--json] [--notify]`

Exit code: 0 healthy, 1 warnings, 2 critical (monitoring-plugin convention). Meant to run OUTSIDE the Celery stack
(cron / the `watchdog` compose service). With --notify, a critical or changed alert set is POSTed once per
--renotify-minutes to OPS_ALERT_WEBHOOK_URL (https only, no redirects, 5 s timeout).
"""

import hashlib
import json
import os
import urllib.error
import urllib.request

import structlog
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand

from apps.administration.services import alerts as alert_service

logger = structlog.get_logger("maral.ops")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # an alert endpoint must answer directly
        return None


def post_webhook(url: str, payload: dict) -> bool:
    if not url.startswith("https://"):
        logger.warning("ops.notify.skipped", reason="OPS_ALERT_WEBHOOK_URL must be https")
        return False
    request = urllib.request.Request(  # noqa: S310 - https enforced above
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=5) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError):
        logger.warning("ops.notify.failed")
        return False


class Command(BaseCommand):
    help = "Evaluate system health and provider/job alerts. Exit 0 ok, 1 warning, 2 critical."

    def add_arguments(self, parser):
        parser.add_argument("--probe-workers", action="store_true")
        parser.add_argument("--strict", action="store_true", help="Also alert on unknown / not_verified.")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--notify", action="store_true")
        parser.add_argument("--renotify-minutes", type=int, default=30)

    def handle(self, *args, **opts):
        alerts = alert_service.evaluate(probe_workers=opts["probe_workers"], strict=opts["strict"])
        code = alert_service.exit_code(alerts)
        for alert in alerts:
            log = logger.error if alert.severity == alert_service.CRITICAL else logger.warning
            log("ops.alert", component=alert.component, severity=alert.severity, detail=alert.message)
        if opts["json"]:
            self.stdout.write(json.dumps({"exit_code": code, "alerts": [a.as_dict() for a in alerts]}))
        else:
            for alert in alerts:
                self.stdout.write(f"{alert.severity.upper():<8} {alert.component}: {alert.message}")
            self.stdout.write(f"ops_status: {len(alerts)} alert(s) -> exit {code}")
        if opts["notify"] and alerts:
            self._notify(alerts, opts["renotify_minutes"])
        raise SystemExit(code)

    def _notify(self, alerts, renotify_minutes: int) -> None:
        url = os.environ.get("OPS_ALERT_WEBHOOK_URL", "")
        if not url:
            return
        digest = hashlib.sha256("|".join(f"{a.severity}:{a.component}" for a in alerts).encode()).hexdigest()[:16]
        key = f"ops-alert-sent:{digest}"
        if cache.get(key):
            return  # same alert set already sent recently
        payload = {
            "service": "maral-backend",
            "version": settings.APP_VERSION,
            "alerts": [a.as_dict() for a in alerts],
        }
        if post_webhook(url, payload):
            cache.set(key, 1, renotify_minutes * 60)
