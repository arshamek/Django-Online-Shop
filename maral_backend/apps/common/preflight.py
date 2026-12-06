"""
Production preflight (Phase 12): the go-live gate for configuration that Django's own ``check --deploy`` cannot judge
because it is specific to this shop (payments, providers, proxies, cache, mail, storage).

``run_preflight()`` is pure: it reads settings and returns findings, it opens no connections. The management command
``python manage.py preflight`` prints them and exits non-zero on any ERROR (and on WARNING with ``--strict``).

ERROR   = the system would be unsafe, or would silently lose money / mail / protection. Blocks the deploy.
WARNING = works, but is weaker than intended or an owner decision is still open. Needs a named human to accept it.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings

ERROR, WARNING = "ERROR", "WARNING"


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.severity:<7} {self.code}  {self.message}"


def _is_https_origin(value: str) -> bool:
    return value.startswith("https://") and "*" not in value


def run_preflight(conf=settings) -> list[Finding]:
    out: list[Finding] = []

    def add(severity: str, code: str, message: str) -> None:
        out.append(Finding(severity, code, message))

    g = lambda name, default=None: getattr(conf, name, default)  # noqa: E731

    # ---- core -------------------------------------------------------------------------------------------------
    if g("DEBUG"):
        add(ERROR, "P001", "DEBUG is on.")

    # ---- network edge -----------------------------------------------------------------------------------------
    if int(g("TRUSTED_PROXY_COUNT", 0)) < 1:
        add(
            ERROR,
            "P010",
            "TRUSTED_PROXY_COUNT is 0. Behind the reverse proxy every client then shares the proxy's address: one "
            "throttle bucket for the whole shop, and the audit log records the proxy as the client. Set it to the number "
            "of trusted proxies in front of Django (1 with the bundled nginx).",
        )
    origins = list(g("CORS_ALLOWED_ORIGINS", []))
    if not origins:
        add(ERROR, "P011", "CORS_ALLOWED_ORIGINS is empty: the browser storefront cannot call the API.")
    bad = [o for o in origins if not _is_https_origin(o)]
    if bad:
        add(ERROR, "P012", f"CORS_ALLOWED_ORIGINS must be https origins without wildcards: {bad}")
    if g("CORS_ALLOW_ALL_ORIGINS", False):
        add(ERROR, "P013", "CORS_ALLOW_ALL_ORIGINS is on while credentials are allowed.")
    csrf_bad = [o for o in g("CSRF_TRUSTED_ORIGINS", []) if not _is_https_origin(o)]
    if csrf_bad or not g("CSRF_TRUSTED_ORIGINS", []):
        add(ERROR, "P014", f"CSRF_TRUSTED_ORIGINS must list the https storefront origin(s); offending/empty: {csrf_bad}")
    if str(g("SESSION_COOKIE_SAMESITE", "Lax")).lower() == "none" and not g("SESSION_COOKIE_SECURE"):
        add(ERROR, "P015", "SameSite=None cookies without Secure.")

    # ---- shared state -----------------------------------------------------------------------------------------
    backend = g("CACHES", {}).get("default", {}).get("BACKEND", "")
    if "redis" not in backend.lower():
        add(
            ERROR,
            "P020",
            f"The default cache is {backend or 'unset'}, not Redis. With several gunicorn workers a per-process cache "
            "breaks rate limiting, the catalogue cache version and the Celery heartbeat.",
        )

    # ---- money: no stand-ins ----------------------------------------------------------------------------------
    for name in ("PAYMENTS_ALLOW_FAKE_PROVIDER", "SHIPPING_ALLOW_MOCK_CARRIER"):
        if g(name):
            add(ERROR, "P030", f"{name} must be false: it moves no money / ships nothing.")
    for name in ("CURRENCY_ALLOW_FIXTURE_PROVIDER", "TRANSLATION_ALLOW_FAKE_PROVIDER", "IMPORTS_ALLOW_FIXTURE_PUBLISH"):
        if g(name):
            add(ERROR, "P031", f"{name} must be false: synthetic data would reach customers.")
    if not g("PAYMENT_PROVIDER_ADAPTERS", []):
        add(
            WARNING,
            "P032",
            "No real payment provider adapter is configured: checkout cannot collect real money. Expected until an "
            "authorised provider adapter is delivered and eligibility is verified (docs/payments/PROVIDER_INTEGRATION_GUIDE.md).",
        )
    elif not str(g("PAYMENTS_CALLBACK_BASE_URL", "")).startswith("https://"):
        add(ERROR, "P033", "PAYMENTS_CALLBACK_BASE_URL must be https.")
    if g("IMPORTS_PROVIDER_MODE", "fixture") == "fixture":
        add(WARNING, "P034", "IMPORTS_PROVIDER_MODE=fixture: no live catalogue import. Intentional only before authorisation.")
    if g("AI_SETTINGS", {}).get("provider", "fake") == "fake":
        add(WARNING, "P035", "AI_PROVIDER=fake: the shopping assistant uses a mocked adapter.")
    if str(g("PAYMENT_SETTINGS", {}).get("gateway", "")).lower() == "fake":
        add(WARNING, "P036", "PAYMENT_GATEWAY=fake (reserved setting, consumed by no code). Remove it from the environment.")

    # ---- mail / SMS: password reset and verification must be deliverable --------------------------------------
    email_backend = g("EMAIL_BACKEND", "")
    if any(x in email_backend for x in ("console", "locmem", "dummy", "filebased")):
        add(ERROR, "P040", f"EMAIL_BACKEND={email_backend}: password reset / verification mail would never be delivered.")
    elif not g("EMAIL_HOST") or g("EMAIL_HOST") == "localhost":
        add(WARNING, "P041", "EMAIL_HOST is empty/localhost: confirm outbound mail is really relayed.")
    if "Disabled" in str(g("SMS_BACKEND", "")):
        add(WARNING, "P042", "SMS backend is disabled: phone verification / OTP returns 503. Email-only sign-up works.")

    # ---- database transport -----------------------------------------------------------------------------------
    db = g("DATABASES", {}).get("default", {})
    extra = str(db.get("OPTIONS", {}).get("extra_params", ""))
    if "TrustServerCertificate=yes" in extra:
        add(
            WARNING,
            "P050",
            "SQL Server TrustServerCertificate=yes: the certificate is not validated, so a network attacker can "
            "impersonate the database. Install a real certificate and set DB_TRUST_SERVER_CERTIFICATE=no.",
        )
    if "Encrypt=no" in extra or "Encrypt=optional" in extra:
        add(ERROR, "P051", "SQL Server connection is not encrypted.")
    if str(db.get("USER", "")).lower() == "sa":
        add(ERROR, "P052", "The application connects as 'sa'. Use a least-privilege login (docs/production/DEPLOYMENT.md).")

    # ---- exposure ---------------------------------------------------------------------------------------------
    if g("API_DOCS_ENABLED", False):
        add(WARNING, "P060", "API_DOCS_ENABLED=true: the full API schema is public. Restrict it at the proxy or disable it.")
    if g("ADMIN_URL", "admin/") == "admin/":
        add(WARNING, "P061", "DJANGO_ADMIN_URL is the default 'admin/'. Obscure it and restrict it at the proxy.")

    # ---- storage ----------------------------------------------------------------------------------------------
    storage = g("STORAGES", {}).get("default", {}).get("BACKEND", "")
    if "FileSystemStorage" in storage:
        add(
            WARNING,
            "P070",
            "Media uses local filesystem storage: it must be a persistent volume that is backed up and shared by every "
            "web container, or use STORAGE_BACKEND=s3.",
        )

    # ---- observability ----------------------------------------------------------------------------------------
    if not g("SENTRY_DSN", ""):
        add(WARNING, "P080", "SENTRY_DSN is empty: exceptions are only in the log stream (no alerting on new errors).")
    if not g("LOG_JSON", True):
        add(WARNING, "P081", "LOG_JSON=false: logs are not machine-parseable.")
    return out


def exit_code(findings: list[Finding], *, strict: bool = False) -> int:
    if any(f.severity == ERROR for f in findings):
        return 1
    if strict and any(f.severity == WARNING for f in findings):
        return 1
    return 0
