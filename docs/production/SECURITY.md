# Security review — MaralOnlineShop backend (Phase 12)

> **This document does not claim the system is secure.** It records what was reviewed, how, what was found, what was
> changed, and — equally important — what was **not** checked. A security claim needs the checks in section 6 to be
> completed by people with access to a running environment.

## 1. Method and evidence levels

Every statement below carries one of these tags. They are not interchangeable.

| Tag | Meaning |
|---|---|
| **EXECUTED** | A command/script was actually run in the review environment and its result observed. |
| **READ** | Source code was read and reasoned about. Not run, not exploited. Reasoning can be wrong. |
| **TEST WRITTEN** | An automated test was written for it (Phase 12) but **has not been run** — the review environment had no Django, SQL Server, Redis or Docker. It proves nothing until it is run. |
| **OPEN** | Not done, or a defect/risk remains. |

Scope: `maral_backend` (Django 5.2 / DRF), its Docker/nginx configuration, and the repository hygiene around it. The React
storefront was read only where it touches the API contract and cookies. Third-party services and the host are out of scope.

## 2. Findings

| ID | Severity | Finding | Status |
|---|---|---|---|
| S-01 | **High** | **No second factor for staff/admin accounts.** No TOTP/WebAuthn/MFA exists anywhere in the code (searched). Staff can change prices, approve refunds, import catalogue data and read customer data, protected by password + session only; `/api/v1/staff/*` is reachable from the internet. Per-account lockout (5 failures → 60 s doubling to 1 h) and Argon2 hashing limit guessing but do not stop phished or reused passwords. | **OPEN — recommend closing before go-live** (implement MFA, or restrict `/api/v1/staff/` to a VPN/IP allow-list at nginx as an interim control) |
| S-02 | Medium | `PaymentWebhookView` recorded `REMOTE_ADDR` (the proxy) instead of the real sender in the append-only callback ledger, destroying its forensic value behind nginx. | **FIXED** (`apps/payments/views.py`, validated IP, falls back to none). **TEST WRITTEN** |
| S-03 | **High** (operational) | `TRUSTED_PROXY_COUNT` defaults to 0. Behind a reverse proxy every client then shares one address: a single throttle bucket for the whole shop (one noisy client throttles everybody) and wrong audit IPs. | **MITIGATED**: compose sets `1`; `manage.py preflight` fails the deploy (P010) if it is 0. Preflight logic **EXECUTED** (33 checks, stubbed Django); CLI path **TEST WRITTEN** |
| S-04 | Low | Repository-root `.gitignore` had no `.env` rule (only the backend folder protected itself). | **FIXED and EXECUTED** (`git check-ignore`: `.env`, `.env.local`, `deploy/.env.prod` ignored; `*.example` tracked) |
| S-05 | Low | The rule `.env.*` would also have excluded the new `deploy/.env.prod.example`. | **FIXED and EXECUTED** (same check) |
| S-06 | Medium | **Throttling fails open when Redis is down** (`IGNORE_EXCEPTIONS`, a deliberate choice documented in `base.py`). Per-IP limits stop working; nginx `limit_req` still applies; per-account login lockout lives in the **database** and keeps working. | **ACCEPTED RISK — needs a named owner.** Readiness reports Redis down; the watchdog alerts. |
| S-07 | Medium (operational) | Per-IP limits are shared by everyone behind the same address. Mobile operators commonly put thousands of customers behind one NAT address. Defaults of `auth_register 10/hour`, `auth_login 60/hour`, nginx `api 20 r/s` may block legitimate users. | **OPEN — tune from real 429 rates after launch**; limits are env-configurable (`THROTTLE_RATE_*`) |
| S-08 | Info | `/ready/` is unauthenticated and reveals dependency state. | **MITIGATED** at nginx (internal networks only). Error text is reduced to an exception class name. **TEST WRITTEN** |
| S-09 | Low | Anonymous callers can append rows to `payments_callback` (append-only, no retention job) by posting rejected callbacks. Bounded by nginx `limit_req` (30 r/s/IP) and the app throttle; unbounded in the long run. | **OPEN — decide a retention/archival policy** (table is append-only by design) |
| S-10 | Info | `sentry-sdk>=2.20,<3` is a **range**, not the exact pin every other dependency has. | **OPEN — pin when resolving dependencies** |
| S-11 | Info | Real payment-provider adapters do not exist yet. Only the fake provider's signature scheme (HMAC-SHA256, constant-time compare, replay window, idempotent event ledger) could be reviewed. | **OPEN — each real adapter needs its own review** |
| S-12 | Info | `TrustServerCertificate=yes` is the documented default for the bundled SQL Server container (self-signed). Traffic stays on an internal Docker network. | **ACCEPTED RISK with warning** (preflight P050). Use a real certificate and `no` when the database is remote. |
| S-13 | **High** | **Secrets would have been baked into the Docker image.** The Phase 12 layout puts `deploy/.env.prod` inside the build context and the Dockerfile does `COPY . /app`; the existing `.dockerignore` rule `.env.*` only matches at the context root, so the file would have been copied into every image (and pushed to the registry). Found during final review of this phase's own layout. | **FIXED**: `**/.env`, `**/.env.*` and `deploy` excluded. **TEST WRITTEN** (`test_docker_build_context_excludes_every_env_file_at_any_depth`); the pattern semantics were reasoned from Docker's documented matching rules, **not** verified by a real `docker build` — **verify with `docker build` + `docker run … ls /app/deploy`** |

## 3. Review by area

| Area | What was checked | Result |
|---|---|---|
| **Authentication** | Cookie sessions with a server-side session record (`ManagedSessionAuthentication`): revocation takes effect immediately, absolute 30-day cap, idle 14 days. Argon2 hashing, min length 10 + common/similarity validators, reset links valid 1 h. Lockout is persisted per account. Cookies: `__Secure-` prefix, `Secure`, `HttpOnly` session, `Lax` (default). | **READ**; behaviours are covered by Phase 2 tests (not re-run). No MFA — see S-01. |
| **Authorization** | Staff routes use permission classes; customer data is scoped by `request.user` in the query layer (ownership 404, never 403, so existence does not leak). | **READ**. Phase 12 sweeps **TEST WRITTEN**: every `/api/v1/staff/*` route (generated from the URLconf) must reject anonymous (401/403) and ordinary customers (403). |
| **Object-level authorization** | Addresses, checkouts, payments, orders, cart lines, wishlist. | **READ**. Cross-account probe **TEST WRITTEN** (404 on address/checkout/payment/cancel/order-payments/cart-line). Privilege escalation through the profile API **TEST WRITTEN**. |
| **SQL injection** | Searched `apps/` for `.raw(`, `.extra(`, `cursor()`, `execute(`, `RawSQL` outside migrations/tests. | **EXECUTED** (scan): the only raw cursor use is four fixed, parameter-free statements in `health.py` / `check_database.py` (`SELECT 1`, server version, collation/RCSI); no `.raw`, `.extra`, `RawSQL`, no string-built SQL. Payload tests on search/filters/paths **TEST WRITTEN**. |
| **XSS** | DRF renders JSON only (no browsable API in production); error pages are JSON; no `mark_safe` and no `|safe` template filter in application code (a plain-text scan for `|safe` has one hit, which is the regex alternation `…|safety|…` in the AI prompt-injection filter — a false positive). Security headers (`nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, COOP) from Django; media served with `nosniff` + sandbox CSP. The storefront's own escaping is **not** reviewed here. | **EXECUTED** (grep) / **READ**; tests **TEST WRITTEN** |
| **CSRF** | No `csrf_exempt` anywhere (**EXECUTED** grep). CSRF is checked in the auth class for authenticated sessions and by `CsrfRequired` for anonymous writes. Sweep **TEST WRITTEN**: *every* POST/PUT/PATCH/DELETE route of the URLconf, for a customer and for a superuser, without the token must be refused; only `/webhooks/` and `/payments/callback/` are exempt (signature-authenticated). |
| **CORS** | `django-cors-headers` with an explicit origin list and credentials; preflight and foreign-origin behaviour **TEST WRITTEN**; `preflight` rejects empty, `http://`, wildcard or allow-all configurations. | **TEST WRITTEN** |
| **Rate limiting** | Layer 1 nginx `limit_req` (api/auth/webhooks) + connection cap; layer 2 DRF scoped throttles; layer 3 DB lockout per account. See S-06, S-07. | **READ**; nginx config **not run** (no nginx available) |
| **API access controls** | See Authorization. Public surface = routes reachable anonymously; the sweep `test_customer_private_responses_are_never_cacheable` additionally requires `Cache-Control: private/no-store` on every session-protected 200 response. | **TEST WRITTEN** |
| **File uploads** | Avatars and catalogue images are decoded and **re-encoded** (EXIF stripped, WebP), size and pixel limits, SVG rejected (Phase 2/3 tests exist). Phase 12 adds polyglot (markup after an image signature) and traversal-filename checks. nginx caps bodies (8 MB on upload routes, 1 MB elsewhere) and serves media inert. | **READ** + **TEST WRITTEN** |
| **Secret storage** | No secrets in code or settings defaults that matter: production requires `SECRET_KEY` (≥ 50 chars, not `django-insecure`), refuses `*` hosts. Repository scan: **634 files, 0 findings** (private keys, AWS keys, `sk-` keys, long assigned secrets), no `.env` files tracked. | **EXECUTED**. Secrets live in `deploy/.env.prod` (mode 600, enforced by `deploy.sh`). A secret manager is the better home — **OPEN** improvement. |
| **Payment callbacks** | HMAC over the raw body, constant-time comparison, timestamp tolerance, idempotent event ledger, amount/reference consistency → flag for review, callbacks accepted even if a method was disabled mid-payment, browser return page never changes payment state. Phase 12 tests: missing/wrong/tampered signature, no configured secret, unknown provider, overlong provider slug (SQL Server truncation), no CSRF dependency, concurrent duplicate delivery on SQL Server. | **READ** + **TEST WRITTEN** (fake provider only — S-11) |
| **Webhook security** | As above, plus nginx: separate rate bucket, 256 KB body cap, optional source-address allow-list (commented template). | **READ** |
| **Sensitive data in logs** | One redaction module (`apps/common/redaction.py`) feeds the log processor, the audit log and the new error-event scrubber. Access log carries method, path, status, duration, user id — no query string, body or credentials. nginx logs `$uri`, not `$request_uri`. Error reporting: no bodies, cookies, headers, local variables; query string and PII stripped; scrubber **fails closed**. | Scrubber logic **EXECUTED** (stubbed Django, includes fail-closed); access-log and processor tests **TEST WRITTEN** |
| **Transport / headers** | TLS 1.2+ at nginx, HSTS (Django), `__Secure-` cookies, HTTP→HTTPS redirect. | **READ**; **not run** |
| **Customer data** | Stored: names, phone, e-mail, addresses, order history. Not stored: card data (payments go to providers). Avatars stripped of EXIF. Audit and error pipelines redact PII. No data-export/erasure workflow was found or reviewed (**OPEN** for GDPR-style obligations if applicable). |

## 4. What the Phase 12 tooling enforces

* `manage.py preflight` — deploy gate for unsafe configuration (DEBUG, proxy count, CORS/CSRF origins, non-Redis cache,
  fake/fixture providers, console mail backend, `sa` login, unencrypted DB). ERROR blocks the deploy; WARNING needs a
  named person to accept it. Run automatically by the one-shot `migrate` service before any schema change.
* `deploy.sh` — refuses without a typed approval, refuses a world-readable `.env.prod`, refuses placeholder secrets.
* Network layout — only nginx is published; database and Redis sit on an `internal: true` network.
* Containers — non-root, `no-new-privileges`, all capabilities dropped, read-only root filesystem (**not yet started on a real host — verify on staging**).
* Database logins — `maral_app` (read/write) for runtime, `maral_migrate` (`db_owner`) only for the one-shot migration.

## 5. Residual risk summary

Highest first: **S-01** (no MFA on staff accounts), **S-03** only if the deploy gate is bypassed, **S-07** (legitimate users
throttled behind shared addresses), **S-06** (throttling disappears if Redis is down), **S-11** (real provider adapters
unreviewed), **S-09** (unbounded ledger growth).

## 6. Not done — required before anyone may say "secure"

1. Run the Phase 12 test suite (`pytest`) on SQL Server + Redis; fix what fails.
2. Dependency vulnerability scan (`pip-audit`, `npm audit`) — **no network was available**; not done.
3. Static analysis (`bandit`, `semgrep`) — not installed; not done. The greps above are not a substitute.
4. Dynamic testing / penetration test of a staging deployment (authenticated + unauthenticated), including the nginx rules.
5. `nginx -t` on the shipped config and a TLS grade check (SSL Labs / testssl.sh).
6. Review of every real payment/shipping provider adapter when delivered (S-11).
7. Decision and implementation for S-01 (staff MFA or network restriction), S-09 (retention), S-10 (pin).
8. Storefront review: token/cookie handling, XSS in rendering, CSP for the web app.
9. Secret rotation procedure and a secret manager.
