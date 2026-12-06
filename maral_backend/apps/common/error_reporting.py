"""
Error monitoring (Phase 12). Optional: nothing is sent unless SENTRY_DSN is set AND `sentry-sdk` is installed.

Privacy rules (see docs/production/MONITORING.md and SECURITY.md):

* ``send_default_pii`` is off, request bodies are never attached and local variables are never captured.
* Every event passes through :func:`scrub_event`, which reuses ``apps.common.redaction`` (the same key list the audit log
  and the structured-log processor use) so there is ONE definition of "sensitive".
* Scrubbing fails CLOSED: if it raises, the event is dropped instead of being sent unscrubbed.
"""

from __future__ import annotations

import logging
from typing import Any

from .redaction import redact_text, redact_value

logger = logging.getLogger("maral.error_reporting")

# Request parts that can carry credentials or customer data and are never useful for triage.
_DROPPED_REQUEST_KEYS = ("cookies", "headers", "data", "query_string", "env")


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """`before_send` hook. Returns the scrubbed event, or None (drop) if scrubbing is impossible."""
    try:
        request = event.get("request")
        if isinstance(request, dict):
            for key in _DROPPED_REQUEST_KEYS:
                request.pop(key, None)
            if isinstance(request.get("url"), str):
                request["url"] = request["url"].split("?", 1)[0]  # query strings can hold tokens (reset links, OTP)
        user = event.get("user")
        if isinstance(user, dict):
            event["user"] = {"id": user["id"]} if user.get("id") is not None else {}  # id only: no email / phone / ip
        scrubbed = redact_value(event, pii=True)
        message = scrubbed.get("message")
        if isinstance(message, str):
            scrubbed["message"] = redact_text(message)
        return scrubbed
    except Exception:  # noqa: BLE001 - never ship an event we could not scrub
        logger.warning("error event dropped: scrubbing failed")
        return None


def init_error_reporting(
    *, dsn: str, environment: str, release: str, traces_sample_rate: float = 0.0
) -> bool:
    """Initialise Sentry. Returns True when reporting is active. Never raises: monitoring must not stop the app."""
    if not dsn:
        return False
    if not dsn.startswith("https://"):
        logger.warning("SENTRY_DSN ignored: it must be an https URL")
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.celery import CeleryIntegration
        from sentry_sdk.integrations.django import DjangoIntegration
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed; error reporting is OFF")
        return False
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment,
            release=release,
            send_default_pii=False,
            max_request_body_size="never",
            include_local_variables=False,
            traces_sample_rate=traces_sample_rate,
            before_send=scrub_event,
            integrations=[DjangoIntegration(), CeleryIntegration()],
        )
    except Exception:  # noqa: BLE001
        logger.warning("error reporting could not be initialised")
        return False
    return True
