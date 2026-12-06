# Environment variables

The application reads configuration **only** from the environment (12-factor). This reference has two parts:

1. **Application variables** (119 of them) — *generated from the settings source* (`config/settings/base.py` and
   `production.py`, by parsing every `env(...)` call), so it cannot silently drift from the code. A test
   (`tests/test_env_example.py`) additionally enforces that every one of them is documented in `maral_backend/.env.example`.
2. **Deployment variables** — read by Docker Compose, nginx, gunicorn and the scripts in `maral_backend/deploy/`.

**Required in production:** `SECRET_KEY` (≥ 50 random characters, not `django-insecure…`) and `ALLOWED_HOSTS` (explicit host
names, never `*`) — the application refuses to start without them. Everything else has a default, **but** several defaults are
development-safe rather than production-safe: run `python manage.py preflight` — it turns the dangerous combinations into a
failed deploy (see SECURITY.md §4).

**Secrets** (marked below, plus everything in `deploy/.env.prod`): never commit, never log, never put in an image. `deploy.sh`
requires mode 600 on `.env.prod`. Rotate on suspicion of exposure; `SECRET_KEY` rotation logs every user out.

## 1. Application variables

| Variable | Type | Default | Secret | Defined in | Notes (from `.env.example`) |
|---|---|---|---|---|---|
| `AI_API_KEY` | str | `''` | yes | base | |
| `AI_BASE_URL` | str | `'https://api.anthropic.com'` | no | base | Phase 9 assistant: https endpoint of the Anthropic Messages API (key = AI_API_KEY, model = AI_MODEL or the staff config). Server-side only. |
| `AI_MODEL` | str | `''` | no | base | |
| `AI_PROVIDER` | str | `'fake'` | no | base | AI + translation providers ("fake" = mocked adapter). |
| `ALLOWED_HOSTS` | list | **required** | no | production | Comma-separated hostnames. Production: REQUIRED, explicit, no "*". |
| `API_DOCS_ENABLED` | bool | `True` | no | base | |
| `APP_VERSION` | str | `'0.1.0'` | no | base | |
| `BEAT_HEARTBEAT_SECONDS` | int | `300` | no | base | |
| `CACHE_REDIS_URL` | str | `REDIS_URL` | no | base | |
| `CART_GUEST_TTL_DAYS` | int | `30` | no | base | |
| `CART_MAX_LINES` | int | `50` | no | base | All values are configurable defaults, NOT confirmed business rules (see docs/orders/PHASE7_DECISIONS.md). |
| `CART_MAX_QUANTITY_PER_LINE` | int | `99` | no | base | |
| `CATALOG_IMAGE_MAX_BYTES` | int | `5 * 1024 * 1024` | no | base | |
| `CATALOG_SHOW_MACHINE_TRANSLATIONS` | bool | `True` | no | base | |
| `CELERY_BROKER_URL` | str | `REDIS_URL` | no | base | Optional overrides (default: REDIS_URL). Docker compose uses DB 1 for the broker. |
| `COOKIE_SAMESITE` | str | `'Lax'` | no | base | Cookie scope. Same-site frontend/API: keep Lax. Different registrable domains: None (HTTPS only). |
| `CORS_ALLOWED_ORIGINS` | list | `[]` | no | base | |
| `CSRF_COOKIE_DOMAIN` | str | `None` | no | base | |
| `CSRF_TRUSTED_ORIGINS` | list | `[]` | no | base | |
| `CURRENCY_ALLOW_FIXTURE_PROVIDER` | bool | `False` | no | base | Exchange-rate sources are configured in the admin panel. Their secrets live here as CURRENCY_CRED_<CREDENTIAL_REF>=... The fixture provider replays synthetic numbers (never a market source): keep false in production. |
| `CURRENCY_HTTP_ALLOWED_HOSTS` | list | `[]` | no | base | Hosts an http_json rate source may call (comma separated). Empty = no outbound rate requests. |
| `CURRENCY_RATE_API_KEY` | str | `''` | yes | base | |
| `CURRENCY_RATE_PROVIDER` | str | `'manual'` | no | base | |
| `DB_CONN_MAX_AGE` | int | `60` | no | base | |
| `DB_DRIVER` | str | `'ODBC Driver 18 for SQL Server'` | no | base | |
| `DB_ENCRYPT` | str | `'yes'` | no | base | |
| `DB_HOST` | str | `'localhost'` | no | base | |
| `DB_NAME` | str | `'maral'` | no | base | |
| `DB_PASSWORD` | str | `''` | yes | base | |
| `DB_PORT` | str | `'1433'` | no | base | |
| `DB_TRUST_SERVER_CERTIFICATE` | str | `'no'` | no | base | "yes" only for local containers with self-signed certificates. Keep "no" with a real certificate. |
| `DB_USER` | str | `''` | no | base | |
| `DEBUG` | bool | `False` | no | production | Development default true. Production refuses to start with DEBUG=true. |
| `DEFAULT_FROM_EMAIL` | str | `'MaralOnlineShop <no-reply@example.com>'` | no | base | |
| `DEFAULT_PHONE_REGION` | str | `'IR'` | no | base | |
| `DJANGO_ADMIN_URL` | str | `'admin/'` | no | base | Obscure the admin URL in production (must end with a slash). |
| `DJANGO_READ_DOT_ENV_FILE` | bool | `False` | no | base | Lets settings read this file when running outside Docker (compose loads it itself). |
| `EMAIL_BACKEND` | str | `'django.core.mail.backends.smtp.EmailBackend'` | no | base | Development default prints emails to the console. |
| `EMAIL_HOST` | str | `'localhost'` | no | base | |
| `EMAIL_HOST_PASSWORD` | str | `''` | yes | base | |
| `EMAIL_HOST_USER` | str | `''` | no | base | |
| `EMAIL_PORT` | int | `587` | no | base | |
| `EMAIL_USE_TLS` | bool | `True` | no | base | |
| `FRONTEND_BASE_URL` | str | `'http://localhost:5173'` | no | base | Base URL of the React app; used in email links (password reset, email verification). |
| `GIT_COMMIT` | str | `'unknown'` | no | base | |
| `IMPORTS_ALLOW_FIXTURE_PUBLISH` | bool | `False` | no | base | |
| `IMPORTS_AUTO_PUBLISH` | bool | `False` | no | base | |
| `IMPORTS_AUTO_PUBLISH_ACTOR_EMAIL` | str | `''` | no | base | Required when IMPORTS_AUTO_PUBLISH=true: the staff account (holding products_publish) that auto-publishing acts as. |
| `IMPORTS_PROVIDER_MODE` | str | `'fixture'` | no | base | fixture = bundled synthetic data, no network. live = authorised source only (see docs/imports). |
| `LANGUAGE_CODE` | str | `'fa'` | no | base | |
| `LOG_JSON` | bool | `True` | no | base | |
| `LOG_LEVEL` | str | `'INFO'` | no | base | |
| `NAMSHI_API_KEY` | str | `''` | yes | base | |
| `NAMSHI_FEED_PATH` | str | `''` | no | base | Path of a licensed Namshi catalogue feed file, once Namshi grants one. |
| `ORDER_NON_RETURNABLE_CATEGORY_SLUGS` | list | `[]` | no | base | Comma-separated category slugs whose items cannot be returned (empty = none). |
| `ORDER_PAYMENT_WINDOW_MINUTES` | int | `30` | no | base | Minutes a customer has to pay; the same time stock stays reserved for a direct-inventory order. |
| `ORDER_RETURN_WINDOW_DAYS` | int | `14` | no | base | Days after delivery in which a return refund may be requested (0 = customer returns disabled). |
| `PAYMENTS_ALLOW_FAKE_PROVIDER` | bool | `False` | no | base | The fake payment provider is for development/tests only. NEVER enable it in production. |
| `PAYMENTS_CALLBACK_BASE_URL` | str | `'http://localhost:8000'` | no | base | Public URL of this backend for provider callbacks / customer returns (https in production) |
| `PAYMENTS_DEFAULT_PROVIDER` | str | `''` | no | base | |
| `PAYMENTS_FAKE_WEBHOOK_SECRET` | str | `''` | yes | base | |
| `PAYMENTS_RECONCILE_INTERVAL_MINUTES` | int | `15` | no | base | |
| `PAYMENTS_RESULT_PATH` | str | `'/checkout/payment-result'` | no | base | |
| `PAYMENT_API_KEY` | str | `''` | yes | base | |
| `PAYMENT_GATEWAY` | str | `'fake'` | no | base | Payments ("fake" = mocked gateway). |
| `PAYMENT_MERCHANT_ID` | str | `''` | yes | base | |
| `PAYMENT_PROVIDER_ADAPTERS` | list | `[]` | no | base | --- Phase 8: providers / shipping (see docs/payments/PROVIDER_INTEGRATION_GUIDE.md) Dotted paths of REAL adapter classes (none ships). Listing one does not enable it: an administrator must also create its provider config and record verified… |
| `PAYMENT_PROVIDER_CREDENTIALS` | json | `{}` | yes | base | JSON keyed by adapter key. Server-side only. Example: {"my_gateway": {"merchant_id": "...", "api_key": "...", "webhook_secret": "..."}} |
| `PAYMENT_WEBHOOK_SECRET` | str | `''` | yes | base | |
| `REDIS_URL` | str | `'redis://localhost:6379/0'` | no | base | |
| `S3_ACCESS_KEY_ID` | str | `''` | no | base | |
| `S3_BUCKET_NAME` | str | `''` | no | base | |
| `S3_CUSTOM_DOMAIN` | str | `''` | no | base | |
| `S3_ENDPOINT_URL` | str | `''` | no | base | |
| `S3_REGION_NAME` | str | `''` | no | base | |
| `S3_SECRET_ACCESS_KEY` | str | `''` | yes | base | |
| `SECRET_KEY` | str | **required** | yes | production | Production: REQUIRED, >= 50 random chars: python -c "import secrets; print(secrets.token_urlsafe(64))" Development falls back to an insecure built-in key when empty. |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | bool | `True` | no | production | |
| `SECURE_HSTS_PRELOAD` | bool | `False` | no | production | |
| `SECURE_HSTS_SECONDS` | int | `31536000` | no | production | |
| `SECURE_SSL_REDIRECT` | bool | `True` | no | production | |
| `SENTRY_DSN` | str | `''` | yes | production | Error monitoring (optional). https DSN only; needs `sentry-sdk`. No request bodies, cookies, headers or local variables are ever sent. |
| `SENTRY_ENVIRONMENT` | str | `'production'` | no | production | |
| `SENTRY_TRACES_SAMPLE_RATE` | float | `0.0` | no | production | |
| `SESSION_COOKIE_DOMAIN` | str | `None` | no | base | |
| `SHIPPING_ALLOW_MOCK_CARRIER` | bool | `False` | no | base | |
| `SHIPPING_PROVIDER_ADAPTERS` | list | `[]` | no | base | |
| `SHIPPING_TRACKING_SYNC_MINUTES` | int | `30` | no | base | |
| `SMS_API_KEY` | str | `''` | yes | base | |
| `SMS_BACKEND` | str | `'apps.accounts.delivery.DisabledSMSBackend'` | no | base | Dotted path of the SMS backend. Production default is "disabled": phone verification returns 503 until a real provider backend is configured. Development uses the console backend. |
| `STORAGE_BACKEND` | str | `'filesystem'` | no | base | Object storage (S3-compatible). |
| `THROTTLE_RATE_AI_CHAT` | str | `'20/min'` | no | base | Phase 9 shopping assistant (per user): chat/recommend/compare, read endpoints, purchase inquiries |
| `THROTTLE_RATE_AI_INQUIRY` | str | `'10/hour'` | no | base | |
| `THROTTLE_RATE_AI_READ` | str | `'120/min'` | no | base | |
| `THROTTLE_RATE_ANON` | str | `'120/min'` | no | base | |
| `THROTTLE_RATE_AUTH_LOGIN` | str | `'60/hour'` | no | base | |
| `THROTTLE_RATE_AUTH_PASSWORD_RESET` | str | `'10/hour'` | yes | base | |
| `THROTTLE_RATE_AUTH_REGISTER` | str | `'10/hour'` | no | base | |
| `THROTTLE_RATE_AUTH_VERIFY` | str | `'20/hour'` | no | base | |
| `THROTTLE_RATE_CART` | str | `'120/min'` | no | base | |
| `THROTTLE_RATE_CART_CREATE` | str | `'30/hour'` | no | base | |
| `THROTTLE_RATE_CATALOG_SEARCH` | str | `'60/min'` | no | base | |
| `THROTTLE_RATE_CHECKOUT` | str | `'30/min'` | no | base | |
| `THROTTLE_RATE_ORDER_CREATE` | str | `'20/hour'` | no | base | |
| `THROTTLE_RATE_PAYMENT_WEBHOOK` | str | `'600/min'` | no | base | |
| `THROTTLE_RATE_PRICE_CALCULATE` | str | `'120/min'` | no | base | |
| `THROTTLE_RATE_PRICE_QUOTE` | str | `'60/hour'` | no | base | |
| `THROTTLE_RATE_USER` | str | `'300/min'` | no | base | |
| `TRANSLATION_ALLOW_FAKE_PROVIDER` | bool | `False` | no | base | fake = synthetic output for development only; llm = real AI provider (needs AI_MODEL + TRANSLATION_API_KEY, server-side only) |
| `TRANSLATION_API_KEY` | str | `''` | yes | base | |
| `TRANSLATION_LLM_BASE_URL` | str | `'https://api.anthropic.com'` | no | base | |
| `TRANSLATION_PROVIDER` | str | `'fake'` | no | base | |
| `TRENDYOL_API_KEY` | str | `''` | yes | base | External APIs: only official APIs / licensed feeds. Leave empty until access is authorised. |
| `TRENDYOL_API_SECRET` | str | `''` | yes | base | |
| `TRENDYOL_INTEGRATOR_NAME` | str | `''` | no | base | |
| `TRENDYOL_SELLER_ID` | str | `''` | no | base | Trendyol Partner (seller) API credentials. Only if Maral holds them or is authorised by a seller. |
| `TRENDYOL_STAGE` | bool | `True` | no | base | |
| `TRUSTED_PROXY_COUNT` | int | `0` | no | base | Number of reverse proxies in front of Django (0 = ignore X-Forwarded-For). Wrong values make rate limiting spoofable or throttle everyone behind the proxy as one client. |
| `WISHLIST_MAX_ITEMS` | int | `200` | no | base | |

*Type* is the `django-environ` accessor (`str`, `bool`, `int`, `list`, `json`, `float`…). *Secret* is a name-based heuristic
(`SECRET`, `PASSWORD`, `API_KEY`, `TOKEN`, `DSN`, `CREDENTIALS`, `MERCHANT`, `WEBHOOK_URL`) — when in doubt, treat a value as secret.
`PAYMENT_GATEWAY` is a reserved legacy setting consumed by no code; leave it unset (preflight P036 warns if it is `fake`).

## 2. Variables read outside Django settings

| Variable | Read by | Default | Secret | Meaning |
|---|---|---|---|---|
| `OPS_ALERT_WEBHOOK_URL` | `manage.py ops_status --notify` (watchdog) | empty = no webhook | **yes** (URL often contains a token) | https endpoint receiving alert summaries (component names + statuses only) |
| `WEB_CONCURRENCY` | `config/gunicorn.conf.py` | `min(2·cores+1, 9)` | no | gunicorn sync workers. Budget: workers × open DB connections (`DB_CONN_MAX_AGE`) must fit SQL Server's limit |
| `GUNICORN_LOG_LEVEL` | gunicorn | `info` | no | |
| `FORWARDED_ALLOW_IPS` | gunicorn | `*` | no | safe only because gunicorn is reachable solely from nginx on the Docker network |
| `TEST_REDIS_URL` | `tests/integration/test_redis.py` | unset → tests skipped | no | a **scratch** Redis database (it is flushed) |

## 3. Deployment variables (`deploy/.env.prod`, template `deploy/.env.prod.example`)

| Variable | Required | Secret | Meaning |
|---|---|---|---|
| `MARAL_IMAGE` | yes | no | image reference to deploy; also the text the operator must type to approve |
| `API_HOST` | yes | no | public host name; nginx `server_name`; must also be in `ALLOWED_HOSTS` |
| `TLS_CERT_DIR` | yes | no (contents **are**) | directory with real files `fullchain.pem`, `privkey.pem` (see DEPLOYMENT.md §3.2) |
| `ADMIN_ALLOW_CIDR` | no (`127.0.0.1/32`) | no | networks allowed to open the Django admin |
| `DJANGO_ADMIN_URL` / `DJANGO_ADMIN_URL_PATH` | yes | weakly | unguessable admin path, with / without trailing slash (nginx needs the second form) |
| `APP_DB_PASSWORD` | yes | **yes** | password of login `maral_app` (runtime, read/write) |
| `MIGRATE_DB_PASSWORD` | yes | **yes** | password of login `maral_migrate` (`db_owner`; used only by the one-shot migrate service) |
| `REDIS_CACHE_PASSWORD`, `REDIS_BROKER_PASSWORD` | yes | **yes** | two **different** Redis instances with different eviction policies |
| `REDIS_CACHE_MAXMEMORY`, `REDIS_BROKER_MAXMEMORY` | no (256mb) | no | the broker **refuses** new tasks when full (`noeviction`) |
| `MSSQL_PID` | with `WITH_DB` | no | SQL Server edition you are **licensed** for; deliberately has no default |
| `MSSQL_SA_PASSWORD` | with `WITH_DB` | **yes** | `sa` — bootstrap and backups only; the application never uses it |
| `SQLSERVER_MEM_LIMIT`, `WEB_MEM_LIMIT`, `WORKER_MEM_LIMIT` | no | no | container memory limits |
| `CELERY_CONCURRENCY` | no (4) | no | worker processes per worker container |
| `BACKUP_HOUR` (UTC), `BACKUP_RETENTION_DAYS` | no (02, 14) | no | backup schedule and retention |
| `MARAL_DEPLOY_CONFIRM`, `MARAL_BACKUP_VERIFIED`, `WITH_DB` | `deploy.sh` only | no | non-interactive approval text (`deploy <image>`), external-DB backup attestation (`yes`), manage bundled SQL Server (`1`) |

Quote values containing spaces or `< > &` (`DEFAULT_FROM_EMAIL="Maral Shop <no-reply@shop.example>"`): the scripts source the file as shell.

## 4. Settings that must hold in production

| Setting | Required value | Enforced by |
|---|---|---|
| `DEBUG` | false | production settings + preflight P001 |
| `TRUSTED_PROXY_COUNT` | `1` (nginx only) | compose; preflight P010 |
| `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS` | https origins, no wildcards | preflight P011–P014 |
| `REDIS_URL` backend | Redis (not per-process cache) | preflight P020 |
| `PAYMENTS_ALLOW_FAKE_PROVIDER`, `SHIPPING_ALLOW_MOCK_CARRIER` | false | settings refuse to boot; preflight P030 |
| `CURRENCY_ALLOW_FIXTURE_PROVIDER`, `TRANSLATION_ALLOW_FAKE_PROVIDER`, `IMPORTS_ALLOW_FIXTURE_PUBLISH` | false | preflight P031 |
| `PAYMENTS_CALLBACK_BASE_URL` | https when adapters are configured | settings; preflight P033 |
| `EMAIL_BACKEND` | a real SMTP backend | preflight P040 |
| `DB_USER` | not `sa` | preflight P052 |
| `API_DOCS_ENABLED` | false (nginx also returns 404) | preflight P060 |
