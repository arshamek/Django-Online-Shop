# Production-readiness report — Phase 12

**Verdict: NOT READY for production. Do not deploy.** No explicit approval to deploy has been given, and the acceptance
criteria below are mostly unmet or unverified. This is not a failure of the work done — it is the honest state: the
authoring environment could not run the application, so almost nothing could be *proven*.

Date of report: 6 December 2026. Companion documents: SECURITY.md, DEPLOYMENT.md, BACKUP_AND_RECOVERY.md, MONITORING.md,
ENVIRONMENT_VARIABLES.md, `../testing/TEST_PLAN.md`, `../testing/TEST_REPORT.md`.

## 1. Completed (and how far it was verified)

| Area | Delivered | Verification level |
|---|---|---|
| Review of existing system | read of settings, auth, payments, webhooks, caching, health, logging, state machine, existing 1,211 tests; gap analysis | done; findings in SECURITY.md |
| Tests | 70 new test functions: E2E journey (direct + proxy), URLconf-generated security sweeps, reliability, performance/cache guards, OpenAPI drift, SQL Server and Redis integration (env-gated) | **written, syntax/names checked, NOT run** |
| Defect fixes | webhook receipt IP behind proxy; root `.gitignore`; `.env.*` ignore rule; **`.dockerignore` would have baked `deploy/.env.prod` into the image** | fixed; `.gitignore` verified with git; webhook fix has a written test |
| Security review | 14 requested areas reviewed, 13 findings recorded | READ + scans executed; **no dynamic testing, no dependency scan** |
| Reliability | `ops_status` watchdog (provider/job/payment alerts, webhook, de-dup), optional Sentry with fail-closed scrubbing, `preflight` deploy gate | pure logic executed (33 checks); not run against a live system |
| Production configuration | gunicorn config; nginx (TLS, rate limits, admin/readiness/docs restrictions, media); compose with internal data network, split Redis, least-privilege DB logins, non-root hardened containers, watchdog, backup service; `.env.prod.example` | YAML parsed, topology checked; **never started** |
| Backup & recovery | backup/verify/restore scripts, 15-min log backups, quarantine of failed backups, recovery runbook, payment reconciliation procedure | decision logic executed with stubs; **no real backup or restore performed** |
| Deploy tooling | `deploy.sh` (typed approval, mandatory pre-deploy backup, preflight before migrate), `smoke_prod.sh`, certbot hook, benchmark tool | approval gate and ordering executed with fake docker |
| Documentation | all 7 requested files + this report | complete; claims tagged with evidence level |

## 2. Failed tests

**None observed — because none were run.** The full suite (existing and new) has no result. This is the single most important
fact in this report.

## 3. Acceptance criteria

| Criterion | Status |
|---|---|
| All critical tests pass | ❌ not run |
| Database migrations verified | ❌ not done |
| Payment callbacks validated | ❌ only the fake provider exists; real adapters absent |
| External integrations authorised | ❌ all in mock/fixture mode; authorisation is an owner action |
| Secrets not committed | ✅ scan: 634 files, 0 findings |
| Customer data protected | ⚠️ partial (S-01 staff MFA open; erasure/export not reviewed) |
| Logs expose nothing sensitive | ⚠️ design + redaction logic verified; tests not run |
| Backup restoration tested | ❌ not done |
| API contracts match frontend | ⚠️ frontend→spec 40/40 verified; spec→backend test not run |
| Complete shopping workflow tested | ⚠️ written, not run |

## 4. Known limitations

* **Performance was not measured.** No "before/after" numbers exist; none were fabricated. No optimisation was made, because
  optimising without measurement would be guessing. The existing code already shows sound practice (cached public catalogue
  with versioned keys and ETags, N+1 guards on the catalogue, atomic conditional stock updates). `scripts/perf/bench_api.py`
  and the query-growth tests exist to produce the evidence.
* Single-host topology: one web container, one database; no high availability, no zero-downtime deploys, no autoscaling.
* Media backups and **off-host, encrypted copies of database backups are not implemented** (host/provider specific).
* No Prometheus/Grafana metrics; monitoring relies on health endpoints, logs, Sentry and the watchdog.
* No real payment, shipping, FX, translation, AI or catalogue-import provider; no real-provider callback can be tested.
* No browser-level UI tests; no load test; no coverage measurement; `nginx -t` and `docker compose config` not run.
* `sentry-sdk` is a version range, not an exact pin.
* Payment reconciliation against **provider settlement reports** (bank-side) is not automated.

## 5. Outstanding risks (highest first)

1. **Unverified system** — the whole test suite and the whole deployment are unrun. Any of the new tests or configuration may fail on first contact.
2. **S-01: no MFA for staff/admin accounts** while staff can change prices, approve refunds and read customer data over the internet. Close before go-live (MFA, or network-restrict `/api/v1/staff/`).
3. **No real payment path** — taking real money is impossible until an authorised provider adapter is built, reviewed and reconciled.
4. **Unproven recovery** — backups exist only on the database host and have never been restored; losing the host loses the backups too until off-host copies exist.
5. **S-07: per-IP limits** may throttle legitimate customers behind shared mobile addresses; tune from real 429 rates.
6. **S-06: throttling fails open** if Redis is down (login lockout remains, being database-backed).
7. **Migration compatibility** — deploys run migrations before the new code; backward compatibility of each migration is a manual review item.
8. **S-09: unbounded growth** of the append-only provider-callback ledger under hostile traffic; needs a retention decision.
9. **Hardening not yet proven** — read-only root filesystems / dropped capabilities may require adjustments on first start.
10. **No dependency vulnerability scan** was possible (no network).

## 6. Recommended path to a go/no-go decision

1. Run the suites (TEST_REPORT.md §6) on staging with SQL Server + Redis; fix failures; commit the filled-in report.
2. Decide and implement S-01; decide S-09 (retention) and S-10 (pin).
3. Run `pip-audit`, `npm audit`, `bandit`/`semgrep`; do a penetration test of staging.
4. Start the production stack on staging; run `smoke_prod.sh`, the monitoring checks (MONITORING.md §4) and `restore_verify.sh`; set up off-host backups.
5. Measure performance with the benchmark and a load test; optimise only what the numbers justify.
6. Obtain the payment provider's authorisation, implement and review its adapter, validate callbacks end-to-end with real sandbox money flows.
7. Complete the go-live checklist in DEPLOYMENT.md §6 with named signatories. Only then request explicit approval to deploy.
