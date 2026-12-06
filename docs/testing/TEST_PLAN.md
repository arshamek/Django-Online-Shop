# Test plan — MaralOnlineShop backend

Scope: `maral_backend` (Django/DRF), its contract with the React storefront, and the production runtime (SQL Server, Redis,
Celery, nginx, Docker). This plan says what must be tested, with which tool, in which environment, and what "pass" means.
The **results** are in `TEST_REPORT.md` — read it before trusting any line here: at the end of Phase 12 most of the tests
listed as "Phase 12" were **written but not yet executed**.

## 1. Test levels and tooling

| Level | Tool | Database | Marker / command |
|---|---|---|---|
| Unit + API + service (the bulk) | pytest + pytest-django, DRF `APIClient`, in-repo factories (`tests/catalog_factories.py`, `phase7_helpers.py`, `phase8_helpers.py`) | SQLite (fast, default `config.settings.testing`) | `pytest` |
| Integration needing real infrastructure | pytest, skipped when the service is absent | **SQL Server** (`-m sqlserver`), **Redis** (`TEST_REDIS_URL`, `-m redis`) | `pytest -m "sqlserver or redis" tests/integration` |
| Contract | pytest + frontend vitest | none | `pytest -m contract`; `npm test` (storefront → `docs/api/openapi.json`) |
| End-to-end customer journey | pytest, HTTP API only | SQLite; repeat on SQL Server | `pytest tests/test_p12_e2e_journey.py` |
| Live end-to-end against a running stack | vitest live config | running backend | `npm run test:live` (Phase 11) |
| Security regression | pytest sweeps generated from the URLconf | SQLite | `pytest tests/test_p12_security.py` |
| Performance guards | pytest query-growth budgets; `scripts/perf/bench_api.py` for timings | SQLite (guards); disposable SQL Server (benchmark) | |
| Deployment smoke | `deploy/scripts/smoke_prod.sh` | running stack | after every deploy |
| Configuration gate | `manage.py preflight` | none | CI and the `migrate` service |

**Why two databases.** SQLite catches logic errors quickly, but it cannot reproduce SQL Server's row locking, collation, filtered
unique indexes, string-truncation errors or `READ_COMMITTED_SNAPSHOT` behaviour. Anything about concurrency, uniqueness or text
storage must also pass on SQL Server before go-live (`tests/integration/test_sqlserver.py`).

## 2. Coverage map for the requested areas

"Existing" = Phases 1–11 (71 test files, 1,211 test functions at the start of Phase 12, **not re-run in Phase 12**).
"P12" = written in Phase 12. Coverage percentage was **not measured** (no `coverage` run was possible).

### 2.1 Unit tests

| Area | Existing | P12 | Gap |
|---|---|---|---|
| Models | `accounts_model`, `user_model`, `catalog_models`, `inventory`, `price_history`, order/payment models via `payments`, `order_lifecycle` | — | none identified |
| Business services | `inventory`, `checkout_orders`, `payment_refunds`, `shipments`, `verification`, `imports_*` | — | none identified |
| Pricing | `pricing_engine`, `pricing_api`, `price_quotes`, `price_history`, `stage5_currency_pricing` | — | none identified |
| Currency conversion | `currency_rates`, `stage5_currency_pricing`, `international_checkout` | cache-isolation: IRT vs IRR never bleed between cache entries | — |
| Product matching | `imports_pipeline` (soft-match veto, unmatched policy), `imports_providers` | — | tier-by-tier matching coverage not verified |
| Order state transitions | `order_lifecycle` (both fulfilment paths, guards, history), `payment_refunds` | E2E journey drives every transition through the staff API | — |
| Permissions | `permissions`, `stage6_staff_users`, `stage6_audit_security` | sweep: **every** `/api/v1/staff/*` route rejects anonymous (401/403) and ordinary customers (403) | — |

### 2.2 API tests

| Area | Existing | P12 |
|---|---|---|
| Authentication | `auth_flows`, `sessions_and_audit`, `lockout_throttle`, `password`, `verification` | CSRF sweep over all mutating routes |
| Products, search, filters | `catalog_listing_api`, `catalog_detail_api`, `catalog_search`, `filters_and_pagination` | SQL-metacharacter payloads; Vary/ETag/304 contract |
| Cart / wishlist | `cart`, `wishlist` | cross-account cart-line probe; N+1 budget |
| Checkout / orders | `checkout_orders`, `international_checkout`, `order_lifecycle` | full journey E2E; idempotent retry; N+1 budgets |
| Payments | `payments`, `payment_providers`, `payment_admin`, `payment_refunds` | webhook signature/tamper/secret/unknown-provider/overlong-slug; real-sender IP; CSRF independence |
| Shipping | `shipments`, `shipping_zones` | tracking in the E2E journey |
| AI | `ai_*` (7 files) | (private-data caching sweep covers its routes) |
| Administration | `stage2…7_*` | route-generated permission sweeps |

### 2.3 Integration tests

| Area | Test | Status |
|---|---|---|
| SQL Server | RCSI on; Persian text/ZWNJ + CI collation round trip; filtered unique e-mail index; **no oversell under 10 concurrent buyers**; **duplicate webhook delivered concurrently captures once** | written (P12), needs SQL Server |
| Redis | ping; shared cache round trip; catalogue cache version shared; throttle counters shared across clients; cache outage degrades instead of failing; `/ready/` reports dead Redis | written (P12), needs Redis |
| Celery | task wiring (every beat entry → registered task on a consumed queue; production worker consumes every declared queue); eager-mode behaviour in `celery`; **live broker round trip** = `manage.py check_celery` in `smoke_prod.sh` | wiring test written; live round trip needs a stack |
| External providers | Only mock/fake adapters exist (payments, shipping, AI, FX, import sources). Contract tests for them exist from Phases 7–10. **No real provider can be tested** — none is installed or authorised. | **cannot be tested yet** |
| Payment callbacks | see 2.2; real-provider callbacks need the real adapter | partial |
| Frontend API contracts | storefront → `openapi.json` (vitest, existing); `openapi.json` → backend (P12 `test_p12_contract.py`: served vs documented operations, and request-body fields) | one half executed manually in P12 (40/40), one half written |

### 2.4 End-to-end

`tests/test_p12_e2e_journey.py`, parametrised for both fulfilment models, through the public HTTP API only:
homepage → search → product details → pick size + colour → add to cart as a guest → register (signs in) and merge cart →
delivery address → price quote (preview, then the checkout that fixes the same totals) → place order (idempotent retry creates
no second order) → simulated payment by signed provider webhook → order status → staff moves the order → delivery tracking.
*Direct inventory:* stock drops by the quantity bought; path `PAID → PROCESSING → READY_TO_SHIP → SHIPPED → DELIVERED`.
*Proxy purchasing:* the longer path with `PURCHASE_PENDING → PURCHASED → IN_TRANSIT`; `PURCHASED` is refused (422
`source_order_ref_required`) until the source store's order number is given.
**Not covered:** a real browser (the storefront UI is exercised only by the Phase 11 live API script), a real payment page, real carriers.

## 3. Security tests

Generated from the URLconf (`tests/p12_routes.py`) so new endpoints are covered automatically: staff routes vs anonymous and
customer; every route for crashes on garbage ids; CSRF on every mutating route (customer and superuser); private responses
never cacheable; cross-account object access; privilege escalation via the profile API; SQL-metacharacter payloads in search,
filters, paths; reflected markup in error pages; stored markup returned as inert JSON with `nosniff`; security headers; CORS
(allowed vs foreign origin incl. preflight); client-IP spoofing resistance; access-log and processor redaction; polyglot /
traversal uploads; repository secret scan. See SECURITY.md for what these do **not** prove.

## 4. Performance tests

* **Guards (pytest):** query-count growth for cart read, order list, order detail, staff order list ("N items cost the same as 1");
  existing `catalog_performance` covers the catalogue endpoints. These catch N+1 regressions; they do not measure speed.
* **Benchmark (`scripts/perf/bench_api.py`):** p50/p95/max and query count per endpoint, cold and warm cache, with `--compare`
  that fails on >20 % p95 regression or any extra query. Needs a populated disposable database (`--seed-products`).
* **Load test:** not part of this repository. Throughput/capacity needs k6/locust against staging through nginx.
* **Cache isolation:** shared catalogue cache keys include language, currency and host, never a user; anonymous and different
  signed-in users get byte-identical public responses; account endpoints send `Cache-Control: no-store` + `Vary: Cookie`.

## 5. Reliability tests

Health/readiness (0 queries for liveness; 503 + no connection details when Redis or the DB is down); error-event scrubbing
(fail-closed); preflight (every ERROR/WARNING code, CLI on a bare and on a correct environment); alert derivation and payment
alerts; `ops_status` exit codes and notification de-duplication; https-only webhook; Celery wiring. Backup scripts: behaviour
verified with a stub (prune-only-after-verify, quarantine of failed backups, skip without a full, no password in argv);
**restore verification against a real SQL Server is pending.**

## 6. Entry and exit criteria

**Entry (to start the acceptance run):** staging host mirroring production; SQL Server reachable with a login that may create
databases; Redis; dependencies installed from `requirements/dev.txt`; `makemigrations --check` clean.

**Exit — all must hold before go-live is even *proposed*:**

1. `pytest` (SQLite) — 0 failures, 0 errors; skips only for documented reasons.
2. `pytest -m "sqlserver or redis" tests/integration` against real services — 0 failures, **0 skips**.
3. `pytest -m contract` and `npm test` — pass; `npm run api:schema` produces no diff.
4. `pytest --cov=apps --cov-fail-under=<agreed>` — the agreed threshold is a decision for the owner; none was set here.
5. `manage.py makemigrations --check --dry-run` and `migrate` from empty **and** from a production-like copy — clean.
6. `manage.py check --deploy --fail-level WARNING` and `manage.py preflight --strict` — every finding fixed or accepted in writing.
7. `deploy/scripts/smoke_prod.sh` passes on staging; `restore_verify.sh` passes; monitoring checks in MONITORING.md §4 done.
8. `npm run test:live` passes against staging.
9. Security "not done" list (SECURITY.md §6) worked through; S-01 decided.
10. Explicit approval by the business owner.

## 7. Defect handling

Failing critical test = release blocker (critical: authentication, authorisation, money, stock, order state, payment callbacks,
data loss, secrets). A skipped critical test counts as failing. A test is never weakened to make it pass without a written reason.

## 8. Test data policy

Synthetic data only (factories, fictitious demo catalogue). No production data in test environments. The benchmark seed writes
thousands of rows and refuses to run without `--yes-this-database-is-disposable`.
