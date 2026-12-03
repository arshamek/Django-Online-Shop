# Phase 10 - Final report (Stage 7)

This document is the single place that says what Phase 10 delivers, what is real, what was verified, and what is not.
It claims nothing that was not run.

## 1. Real money: the one rule

A payment is **real collected money** only if all three are true: `status == captured`, `verified_at` is not null,
`provider_mode == "live"` (exact match). Implemented once in `apps/administration/services/order_money.py`
(`is_real_money_payment`, `real_payment_q`, `real_money_exists`, `real_money_orders`) and reused by every consumer.
Full definitions: [FINANCIAL_DEFINITIONS.md](FINANCIAL_DEFINITIONS.md).

### What changed in Stage 7

| Area | Before (Stage 6) | Now |
|---|---|---|
| `real_money_collected()`, checkout `collected_irr` | live mode only; a live capture **without** verification counted | captured + verified + live. Unverified live captures appear as `provisional_live_irr` (status `provisional`) and `money_class: provisional`; they are not collected money |
| Outstanding (per order) | provisional only for test payments | provisional for test payments, unverified live captures and "paid" with no captured record |
| Order list `real_money` | already correct (verified + live) | unchanged (now shares the same helpers) |
| Dashboard / revenue report: gross, net, series | every order with `paid_at` | only orders backed by real money; the rest is reported as `paid_not_counted` |
| Refunds in revenue | any order with `paid_at` | only real-money orders; refunds of non-real orders are `refunds_on_paid_not_counted` (do not reduce net revenue) |
| Refunds pending (outstanding) | any paid order | real-money orders only |
| Estimated profit, profitability report, shipping-charged report | every `paid_at` order | real-money orders only |
| `finance.order_profit()` | `paid_at` set | real money required (same as the list/detail views) |
| Orders report | `net_collected_irr` for any `paid_at` order | real money only; new `real_money` and `collection_status`; summary adds `paid_not_counted` |
| Currency exposure | counted captured payments and paid proxy items of any mode | real money only; excluded captures are counted in `captures_excluded_as_not_real_money` |
| Payments report | real flag by mode only | groups split by `verified`; `real_money` needs captured + verified + live; summary adds `live_captured_unverified` and `test_captured` |

Unchanged on purpose: realized profit stays `unavailable` or `provisional` (no shipping or customs actuals are recorded;
none are invented); historical order, pricing and exchange-rate snapshots are never recalculated; each order is counted
once per checkout even with several payment rows (`duplicate_capture_suspected` flags the oddity).

API values that changed: `confirmation.money_class` can now be `provisional`; `checkout_payments` gained
`provisional_live_irr` and `has_unverified_live_payments`; report payloads gained the fields named above.

## 2. Verification performed

All runs below are **SQLite smoke mode** (`TEST_DATABASE=sqlite`, in-memory) on Python 3.12.3 / Django 5.2.19.
**SQL Server was not tested.** The `mssql-django` / ODBC stack is not installed in the verification environment.

| Check | Result |
|---|---|
| Full backend suite (71 files, 1,524 tests, run in four chunks) | 1,516 passed, 8 failed |
| The 8 failures | exactly the known baseline: 4 in `tests/test_user_model.py`, 4 in `tests/test_settings.py`; the same 8 fail the same way on an untouched copy of the Stage 6 ZIP. The `test_settings` cases need the MSSQL backend module; the `test_user_model` cases hit an email validation error in their fixtures. No new failures |
| Stage 2-6 test files | all pass (inside the full run) |
| New Stage 7 regression tests (`tests/test_stage7_financial_corrections.py`) | 25 pass; 23 of them fail against the Stage 6 code (negative control) |
| `manage.py check` | no issues (1 silenced check) |
| `makemigrations --check --dry-run` | no changes (Stage 7 adds no migration) |
| `ruff check` on changed files | clean. The whole `apps/` tree has 15 pre-existing findings (same count before and after); `ruff format` was not enforced and was not applied to old files |
| `python -m compileall apps config tests` | OK |
| Frontend: `npm test` (vitest) | 4 tests pass |
| Frontend: `npm run build` | succeeds |
| Not run | SQL Server, Redis-marked tests, Docker, real payment/exchange/import/shipping/AI providers, load or performance benchmarks, a browser walk-through of the Django Admin |

Existing tests that encoded the old rule were updated, not removed or weakened: the Stage 3 fixtures now put their paid
orders into `live` mode explicitly (the mock webhook helper runs in sandbox), and four assertions in Stage 3 / Stage 5 tests
were changed to the new behaviour (unverified live = provisional, not collected; the currency-exposure report lists only
real money).

## 3. Integration reality

| Integration | State in this delivery |
|---|---|
| Payment providers | Adapter framework only; **no live provider is configured or verified**. The fake provider is blocked in production settings. Tests use a signed-webhook helper in sandbox mode |
| Exchange-rate feeds | Default `manual`. Fixture and HTTP-JSON providers exist; none verified live. Manual rates need `rates_manual_set` |
| Product import sources | Default `fixture` (demo data). No live marketplace source verified |
| Shipping carriers | Mock carrier, blocked in production settings. Real carrier cost is not recorded |
| Translation and AI assistant | Default `fake`; an LLM provider is optional and not verified here |
| Celery / Redis | Eager mode in tests; no broker verified |
| Storefront | Demo storefront on hard-coded data; not connected to the backend API |

## 4. Metric status

* **Confirmed (cash facts):** gross / net revenue, completed refunds, collected money - real-money orders only.
* **Estimated:** order totals (billed), awaiting-payment amounts, estimated profit and margin, open supplier obligations, test-captured totals.
* **Provisional:** `paid_not_counted`, unverified live captures, outstanding on orders marked paid without real money, realized profit where only procurement actuals exist, anything built on estimated customs.
* **Unavailable:** actual shipping and customs cost, fully confirmed realized profit, taxes, supplier payables.

## 5. Security review

Scope reviewed in this stage was targeted, not a penetration test.

| Item | Method | Result |
|---|---|---|
| API authorization | Enumerated all 598 routes: every `/staff/` route requires `IsAuthenticated` + `IsStaff` + a role permission (or `IsSuperAdmin`); no API route outside `/staff/` is `AllowAny` or has an empty permission list | No gap found |
| Permission class default | Read `HasStaffPermission` | Fails closed: a view with no declared permission denies everyone |
| Publishing, manual rates, translation approval | Read the services and views | Enforced in the service layer (API and Django Admin cannot differ); `rates_manual_set` and `auditlog_view` are in no role |
| Import auto-publish | Read the code | Off by default; needs a named active staff actor who holds `products_publish`; startup check enforces it |
| Audit log | Read the model | Queryset `update`/`delete` and instance `save`/`delete` raise (append-only); no Django Admin write path |
| Django Admin | Checked add/change/delete rights of a superuser on all 61 registered models | Payments, refunds, orders, checkouts, procurement, shipments, audit and price records are read-only for everyone; writable models are configuration or content, for Super Admin |
| CSRF | grep | No `csrf_exempt`; session authentication enforces CSRF on authenticated writes |
| Secrets | Pattern scan of the repository | None found; only `.env.example` ships; the testing settings key is labelled test-only |
| Production settings | Read | Fail-fast on missing or weak `SECRET_KEY`, wildcard hosts, debug, fake payment provider, mock carrier |
| Redaction, monitoring exposure, staff-account protection, PII scoping | Not re-audited; covered by the Stage 6 and Stage 5 tests, which pass | - |

**Confirmed vulnerabilities fixed:** none found in the reviewed scope. The only code change in this stage is the financial
classification above.

**Security limitations not resolved here:**

* A Django Admin or API manual exchange rate may carry a past `rate_at` (future is refused). It requires `rates_manual_set`, a
  mandatory reason and is audited, and it cannot alter stored order or quote snapshots. Left as is: changing it is a policy decision.
* Superusers can edit configuration and content models in the Django Admin by design.
* Case sensitivity of `provider_mode == "live"` in SQL depends on the database collation. The application only writes lowercase
  `live`; behaviour on SQL Server's default collation was not verified.

## 6. Performance and reliability notes

* The new real-money filter is an `EXISTS` subquery on `Payment.checkout_id`; list and report queries stay constant-count
  (existing query-count tests pass). No benchmark was run on large data sets.
* Reports stream per-order rows in Python (`iterator`), unchanged from Stage 3, so work grows with orders paid in the range.
* No dependency was added to the application; `pytest-xdist` was installed only in the verification environment and is not in the requirements.
* Provider failures, job status handling and transaction boundaries were not changed.

## 7. Known limitations and outstanding risks

1. SQL Server, Redis, Docker and every external provider are unverified. SQLite results are not SQL Server results.
2. 8 known baseline test failures remain (see section 2); they were not touched.
3. 15 pre-existing `ruff` findings and unformatted legacy files remain.
4. Realized profit cannot be final until shipping and customs actuals are recorded.
5. The order transition service sets `paid_at` on any move to `PAID`. An order that reaches `PAID` without a captured, verified, live payment on its checkout (for example a test payment, or any path that skips payment recording) is treated as not real money and appears under `paid_not_counted`. Whether staff can drive that transition by hand was not exercised in this stage; confirm it matches operations before go-live.
6. The storefront is not integrated with the backend API.
7. Past-dated manual exchange rates are allowed (section 5).

## 8. Running the project

```sh
# backend
cd maral_backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements/dev.txt
cp .env.example .env                       # set SECRET_KEY and DB_*; never commit .env
python manage.py check_database && python manage.py migrate
python manage.py createsuperuser           # or the project's bootstrap command, see docs/setup/INSTALLATION.md
python manage.py runserver                 # http://localhost:8000/api/docs/  (Django Admin: /admin/)

# backend tests
pytest                                     # SQL Server (default)
TEST_DATABASE=sqlite pytest                # smoke mode only
pytest tests/test_stage7_financial_corrections.py

# storefront (repository root)
npm install --legacy-peer-deps && npm run dev     # http://localhost:5173
npm test && npm run build
```

Production: `config.settings.production`, `python manage.py check --deploy`, see `docs/setup/`.

## 9. Completion checklist

- [x] Real-money rule unified (captured + verified + live) across order, payment, dashboard and report code
- [x] Revenue and profit reports no longer count sandbox / mock / unverified payments
- [x] Regression tests added and shown to fail on the old code
- [x] Stage 2-6 tests green; full suite equals the known baseline of 8 failures
- [x] `check`, migration consistency, ruff on changed files, syntax checks
- [x] Frontend tests and build
- [x] README merge-conflict markers removed; READMEs and administration docs consolidated
- [x] Secrets scan; no `.env`, `.git`, `node_modules`, caches or databases in the ZIP
- [ ] SQL Server test run (not performed)
- [ ] Any live provider verification (not performed)
