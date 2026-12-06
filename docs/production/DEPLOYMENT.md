# Deployment guide — MaralOnlineShop backend

> **Status of this guide.** The configuration it describes (`maral_backend/deploy/`) was written and statically checked in
> Phase 12 (YAML parses, shell syntax, scripted behaviour of the backup/deploy/TLS scripts against stubs). It has **never
> been started on a real host** — no Docker, SQL Server or nginx was available while writing it. The first run belongs on a
> **staging** host that mirrors production. Nothing here may be deployed to production without explicit approval.

## 1. Architecture

```
Internet ──443/80──▶ nginx ──▶ web (gunicorn, N sync workers) ──▶ SQL Server
 (TLS, rate limits,    │            │  └──────────▶ redis-cache  (LRU, no persistence)
  admin/ready rules,   │            ▼
  media from volume)   │        worker (Celery, all queues) ──▶ redis-broker (noeviction, AOF)
                       │        beat   (Celery scheduler: exactly ONE)
                       │        watchdog (external alert loop: ops_status every 60 s)
                       └─ media volume (shared by web/worker, read-only in nginx)
backup (optional, with bundled SQL Server): full daily + log every 15 min → sqlserver-backups volume
```

Networks: `public` (nginx ↔ web), `data` (**internal**: database + Redis, no internet), `egress` (worker/beat/watchdog/migrate
for providers, SMTP, exchange rates). Only nginx publishes ports. Django's development server is never used
(`gunicorn -c config/gunicorn.conf.py`).

Not covered: high availability. This is a single-host topology: one web container, one database. A host or disk failure
means downtime until restore (see BACKUP_AND_RECOVERY.md for the recovery objectives that are actually achievable).

## 2. Prerequisites

* A Linux host with Docker Engine + Compose ≥ 2.24, outbound HTTPS, inbound 80/443. Sizing is **not benchmarked**: start with
  4 vCPU / 8 GB (SQL Server alone is limited to 4 GB by default) and measure with `scripts/perf/bench_api.py` plus a load tool.
* DNS for `API_HOST` (e.g. `api.shop.example`) pointing at the host. The storefront must be **same-site** with the API
  (e.g. `shop.example` and `api.shop.example`): the session cookie is `SameSite=Lax`. For a different registrable domain use
  `COOKIE_SAMESITE=None` (HTTPS only) and re-review CSRF.
* **A SQL Server licence/edition decision.** `MSSQL_PID` has no default on purpose. Express has hard limits (database size,
  memory); choose the edition you are licensed for. Alternatively use an external/managed SQL Server (omit `WITH_DB`).
* An image of the backend in a registry: `docker build -t registry.example/maral-backend:1.0.0 maral_backend && docker push …`
  (the last Dockerfile stage is production; `collectstatic` runs at build time).

## 3. First-time setup

1. **Secrets.** `cp deploy/.env.prod.example deploy/.env.prod && chmod 600 deploy/.env.prod`. Generate each secret fresh
   (`openssl rand -hex 32`; Django key `python -c "import secrets; print(secrets.token_urlsafe(64))"`). Passwords are hex so they
   are safe inside Redis URLs and T-SQL. Every variable is described in `ENVIRONMENT_VARIABLES.md`. `deploy.sh` refuses a
   file that is not mode 600 or that still holds placeholders.
2. **TLS.** Obtain the first certificate *before* starting nginx (it will not start without one):
   ```
   certbot certonly --standalone -d "$API_HOST" \
     --pre-hook  "docker compose --env-file deploy/.env.prod -f deploy/docker-compose.prod.yml stop nginx" \
     --deploy-hook "$PWD/deploy/scripts/certbot-deploy-hook.sh" \
     --post-hook "docker compose --env-file deploy/.env.prod -f deploy/docker-compose.prod.yml start nginx"
   ```
   The hook copies the certificate as real files into `TLS_CERT_DIR` (certbot's own files are symlinks that break inside a
   container). Renewal runs the same hooks (seconds of downtime roughly every 60 days).
3. **Database.** Bundled: `WITH_DB=1` (creates the database `Latin1_General_100_CI_AS_SC`, enables
   `READ_COMMITTED_SNAPSHOT`, full recovery model, and the logins `maral_app` read/write and `maral_migrate` `db_owner`).
   External: create the same database/logins with `deploy/sqlserver/init-prod.sql` and set `DB_HOST`.
4. **Deploy** (requires typed approval): `WITH_DB=1 deploy/scripts/deploy.sh`.
   Order: validate → **mandatory pre-deploy backup** → pull → Redis/SQL Server → `preflight` + `migrate` (one-shot; aborts on
   any preflight ERROR before touching the schema) → web/worker/beat/watchdog → nginx → reload nginx → `smoke_prod.sh`.
5. **First administrator and reference data** (never load the demo catalogue in production):
   ```
   docker compose --env-file deploy/.env.prod -f deploy/docker-compose.prod.yml run --rm web python manage.py createsuperuser
   … run --rm web python manage.py sync_roles
   … run --rm web python manage.py seed_pricing_defaults
   ```
   Then configure shipping, currencies/rates, payment methods and pricing rules through the staff API, and enable monitoring
   alerts (`OPS_ALERT_WEBHOOK_URL`, `SENTRY_DSN`).

## 4. Updating

Repeat `deploy.sh` with a new `MARAL_IMAGE`. Things to know:

* **Short interruption.** There is one `web` replica; recreating it drops in-flight requests for a few seconds. nginx must
  re-resolve the new container, which `deploy.sh` does with `nginx -s reload`. This is not zero-downtime.
* **Migrations run before the new code starts, while the old code may still serve.** Every migration must therefore be
  backward compatible with the previous release (add columns nullable, drop in a later release — "expand, then contract").
  Review each migration for that rule; the tooling cannot check it.
* Worker shutdown waits up to 60 s for running tasks. Beat is recreated, never scaled.

## 5. Rollback

| Situation | Action |
|---|---|
| New image is bad, **no** incompatible migration ran | Set `MARAL_IMAGE` to the previous tag and run `deploy.sh` again. |
| Migration failed half-way | `migrate` exits non-zero and nothing new is started; the old release keeps running. Fix forward or restore (below). |
| Bad migration already applied and data affected | Restore the **pre-deploy backup** (BACKUP_AND_RECOVERY.md §5). Orders placed since the backup are lost from the database — reconcile them against payment-provider records (`manage.py reconcile_payments`) before reopening. |

## 6. Go-live checklist (FINAL ACCEPTANCE)

Do not deploy until every line is **checked by a named person**. Status column = state at the end of Phase 12.

| # | Requirement | Phase 12 status |
|---|---|---|
| 1 | All critical tests pass on SQL Server + Redis (`pytest`, then `pytest -m "sqlserver or redis"`) | ❌ **not run** — environment lacked Django/DB |
| 2 | Migrations verified on a copy of production-like data; backward compatible | ❌ not done |
| 3 | Payment callbacks validated against the **real provider** (signature, amounts, replay, reconciliation) | ❌ no real provider adapter exists; fake provider only |
| 4 | External integrations authorised (payment, shipping, AI, FX, import sources) | ❌ owner action; all run in mock/fixture modes |
| 5 | Secrets not committed | ✅ scan of 634 files: 0 findings; `.gitignore` fixed and verified |
| 6 | Customer data protected | ⚠️ partial — see SECURITY.md (S-01 staff MFA open; no erasure/export workflow reviewed) |
| 7 | Logs do not expose sensitive information | ⚠️ redaction logic executed; access-log tests written, not run |
| 8 | Backup **restoration** tested | ❌ not done — `restore_verify.sh` exists, needs a real SQL Server |
| 9 | API contracts match the frontend | ⚠️ frontend → `openapi.json`: 40/40 calls match (executed); `openapi.json` → backend: test written, not run |
| 10 | Complete shopping workflow tested (direct + proxy) | ⚠️ E2E tests written, not run; live script `npm run test:live` exists from Phase 11 |
| 11 | `manage.py preflight --strict` reviewed; every WARNING accepted by a named owner | ❌ pending |
| 12 | `deploy/scripts/smoke_prod.sh` passes on staging | ❌ not run |
| 13 | Explicit approval to deploy | ❌ **not given** |

## 7. Operations quick reference

```
dc="docker compose --env-file deploy/.env.prod -f deploy/docker-compose.prod.yml"
$dc ps                                   # health of every service
$dc logs -f --tail=200 web worker        # JSON logs; request id in every line
$dc exec web python manage.py ops_status --probe-workers      # 0 ok / 1 warning / 2 critical
$dc exec web python manage.py check_celery                    # round-trip task through the broker
$dc exec web python manage.py reconcile_payments              # manual payment reconciliation
$dc up -d --scale worker=2 worker        # more workers are fine; NEVER scale beat
```
