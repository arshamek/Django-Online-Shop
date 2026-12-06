# Test report — Phase 12

## 0. Read this first

**The automated test suite was NOT executed in Phase 12.** Not the 1,211 pre-existing test functions, and not the 70 test
functions written in this phase. The authoring environment had Python 3.12 and a shell, but **no Django, pytest or any other
Python dependency, no network to install them, and no Docker, SQL Server, Redis or nginx**.

Consequently:

* There is **no pass/fail count** for the suite, and none is claimed.
* "0 failed" must not be read from this report: nothing was run that could fail.
* Tests written in Phase 12 were checked only for syntax, imports and undefined names. They were written against real
  helper signatures (each helper, fixture, URL, status code and error code they use was looked up in the source), but a test
  nobody has run is a **hypothesis**. Expect some to need adjustment on first run.
* Section 2 lists the checks that **were** run. They are real, but they cover small, mostly pure-logic parts of the work.

To obtain a real report, follow §6.

## 1. Environment actually available

| Capability | Available |
|---|---|
| Python 3.12, bash, git | yes |
| Django, DRF, pytest, pytest-django, Celery, redis-py, mssql-django | **no** (no package index reachable) |
| Docker / Compose | no |
| SQL Server, Redis, nginx | no |
| Node + vitest dependencies | Node yes, `node_modules` **no** |
| Linters (ruff, flake8, pyflakes, bandit) | **no** |

## 2. Checks that were executed, with their results

| # | What was run | Result |
|---|---|---|
| E1 | Repository secret scan: private keys, AWS keys, `sk-` keys, long assigned secrets; 634 files outside `tests/`; `.env` files | **0 findings**; only the two `.env.example` templates exist |
| E2 | Pattern scan of `apps/` + `config/`: `csrf_exempt`, `mark_safe`, `.raw(`, `.extra(`, `RawSQL`, `eval(`, `exec(`, `pickle`, `shell=True`, `verify=False`, `yaml.load(` | **0 hits** (one false positive: `…\|safety\|…` inside a regex); the only `cursor.execute` calls are 4 fixed statements in health/check commands |
| E3 | `git check-ignore` on `.env`, `.env.local`, `deploy/.env.prod`, `deploy/.env.prod.example`, `.env.example` after fixing both `.gitignore` files | secrets ignored; `*.example` tracked |
| E4 | **33 assertions on pure logic** with Django imports stubbed: `preflight` (silent on a good config; each of 16 ERROR and 9 WARNING codes fires alone with the right severity and exit code, `--strict` behaviour), alert derivation (nested/list statuses, mock ignored, strict adds unknown, exit codes), error-event scrubbing (no token/password/e-mail/phone/IP/cookie survives; fail-closed; init refuses empty/http DSN and missing SDK) | **33 / 33 passed** |
| E5 | Frontend → committed `docs/api/openapi.json`: all 40 declared storefront calls, method + path + query parameters + request-body fields | **40 / 40 match**; 0 mismatches (213 documented paths) |
| E6 | Celery wiring from source: every one of 16 beat tasks has a task definition; all queues used by beat/routes are declared; the dev worker consumes all 5 queues | **0 problems**; the same invariant is asserted for the production compose file in a written test, and parses correctly |
| E7 | `.env.example` drift test logic replicated: every `env(...)` name in `config/settings/*.py` documented | **0 missing** (after adding the new variables) |
| E8 | `backup.sh` against a stub `sqlcmd`: log backup writes a file; failed verification ⇒ exit 1, old backups survive, bad file quarantined as `.FAILED`; verified full ⇒ old files pruned, new kept; log backup skipped without a full; no password in any command line | passed (a defect found here — failed backups stayed in the restore chain — was fixed and re-tested) |
| E9 | `deploy.sh` with a fake `docker`: refuses mode-644 `.env.prod`; wrong approval text ⇒ **0** state-changing docker calls; external DB without backup attestation ⇒ **0** docker calls (after reordering); correct approval ⇒ order migrate → app → nginx reload → smoke | passed |
| E10 | `certbot-deploy-hook.sh` with certbot-style symlinks | real files in the target, key mode 640, 0 symlinks |
| E11 | `docker-compose.prod.yml` parsed as YAML: only nginx publishes ports; database/Redis only on the `internal` network; worker `-Q` list equals the declared queues; `beat` has `--schedule` | structure as designed. **`docker compose config` was not run** |
| E12 | `bench_api.py --compare` on synthetic result files | improvement accepted; +30 % p95 flagged; an extra query flagged even when faster |
| E13 | `py_compile` of all 17 new/changed Python files; `bash -n` of 6 shell scripts; AST scan for unused imports and **undefined names** over 15 new files; every fixture used by the new tests exists in `conftest.py` with the assumed signature | 0 errors; 0 undefined names |

**Not** executed: `nginx -t`, `docker compose config`, any container start, any HTTP request, any database query.

## 3. Tests written in Phase 12 but NOT executed

| File | Test functions | Covers |
|---|---|---|
| `tests/test_p12_e2e_journey.py` | 2 | complete customer journey, direct inventory and proxy purchasing |
| `tests/test_p12_security.py` | 29 | URLconf-generated sweeps (every `/api/v1` route; the route count was not determined here — a guard test asserts > 100 total, > 40 staff — × anonymous / customer / 4 CSRF methods), IDOR, privilege escalation, webhook hardening, SQLi/XSS payloads, headers, CORS, log redaction, uploads, repo secrets |
| `tests/test_p12_reliability.py` | 18 | health/readiness, scrubbing, preflight (CLI + 25 parametrised cases), alerts, `ops_status`, Celery wiring |
| `tests/test_p12_performance_and_cache.py` | 9 | N+1 budgets (cart, orders, order detail, staff orders), cache isolation, Vary/ETag/304, no-store, invalidation |
| `tests/test_p12_contract.py` | 2 | committed OpenAPI vs generated schema (operations and request fields) |
| `tests/integration/test_sqlserver.py` | 5 | RCSI, Persian text + collation, filtered unique index, **oversell race**, **duplicate-webhook race** |
| `tests/integration/test_redis.py` | 5 | real Redis behaviour, outage degradation, readiness |
| **Total** | **70 functions** (many parametrised; the sweeps expand with the number of routes) | |

Pytest marker added: `contract`. `sqlserver` and `redis` were already declared in `pytest.ini` but **no earlier test used
them** — the "integration tests" mentioned in earlier phase notes did not exist until now.

Specific risks in these tests that the first run is likely to expose (honest list):

* The sweeps assert a *property of every route*. A failure is more likely to reveal a real gap (e.g. an account endpoint
  without `Cache-Control: no-store`, a route whose 404/405 ordering differs) than a test bug — but could be either.
* `test_committed_contract_lists_exactly_the_operations_the_backend_serves` will fail if `docs/api/openapi.json` is stale;
  that is its purpose. Regenerate with `npm run api:schema` and review the diff.
* E2E assertions on exact stock (`sellable == 3`), the order of tracking steps and idempotent-retry status codes encode my
  reading of the code; adjust the test only after confirming the code is right.
* SQL Server race tests may see deadlock victims (the tests tolerate that, and assert that **no overselling** occurs).

## 4. Defects found by review (not by a failing test)

| ID | Where | Defect | Status |
|---|---|---|---|
| D-1 | `payments/views.py` | webhook receipts stored the proxy IP | fixed; test written |
| D-2 | root `.gitignore` | no `.env` rule | fixed; verified |
| D-3 | `.gitignore` | `.env.*` rule would hide the new `.env.prod.example` | fixed; verified |
| D-4 | my first `backup.sh` | failed backups stayed in the restore chain | fixed; verified |
| D-5 | my first `deploy.sh` | operator-precedence bug skipped the backup attestation non-interactively; credentials in argv; backup question after state changes | fixed; verified |
| D-6 | my first compose/TLS design | certbot symlinks unusable in a container; nginx upstream not re-resolved after `web` recreation; unneeded mount | fixed (hook, reload step, mount removed) |
| D-8 | `.dockerignore` | `.env.*` matches only the context root: `deploy/.env.prod` would have been baked into the image | fixed (`**/.env*`, `deploy`); test written; **not verified by a real build** |
| D-7 | my first `test_p12_reliability` | wrong expectation (`P052` with empty `DB_USER`) | fixed before any run |
| — | see SECURITY.md | S-01 (no staff MFA), S-06, S-07, S-09, S-10, S-11 | **open** |

## 5. Failed tests

None were observed because none were run. **Unknown ≠ passing.**

## 6. How to produce the real report

```
cd maral_backend
pip install -r requirements/dev.txt
python manage.py makemigrations --check --dry-run                 # no model drift
pytest -q --cov=apps --cov-report=term-missing                     # SQLite: whole suite incl. Phase 12
pytest -m contract -q
# on staging, with real services:
DB_HOST=… DB_USER=<login that can CREATE DATABASE> TEST_REDIS_URL=redis://…/15 \
  pytest -m "sqlserver or redis" tests/integration -q -rs          # -rs: fail the gate if anything was SKIPPED
python manage.py check --deploy --fail-level WARNING
python manage.py preflight --strict
cd .. && npm test && npm run test:live
deploy/scripts/smoke_prod.sh ; deploy/scripts/restore_verify.sh   # via the backup container
```
Record below. Do not overwrite §2–§5; append.

| Date | Environment | Command | Passed | Failed | Skipped | Notes / owner |
|---|---|---|---|---|---|---|
| _(none yet)_ | | | | | | |
