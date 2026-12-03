# maral_backend

Django 5.2 LTS + Django REST Framework backend for MaralOnlineShop. Phase 10 (administration) is complete; see
[`../docs/administration/PHASE10_FINAL_REPORT.md`](../docs/administration/PHASE10_FINAL_REPORT.md) for status, integration
reality, test results and limitations.

* Setup, environment, database, workers and Docker: [`../docs/setup/`](../docs/setup/INSTALLATION.md)
* Architecture and API conventions: [`../docs/architecture/`](../docs/architecture/SYSTEM_ARCHITECTURE.md), [`../docs/api/API_CONVENTIONS.md`](../docs/api/API_CONVENTIONS.md)
* Administration (dashboard, financial reports, staff, roles, monitoring): [`../docs/administration/`](../docs/administration/README.md)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements/dev.txt
cp .env.example .env            # fill in DB_* / SECRET_KEY, then:
python manage.py check_database && python manage.py migrate
python manage.py runserver      # http://localhost:8000/api/docs/
```

## Tests

```bash
pytest                              # SQL Server (default; needs a login that can CREATE DATABASE)
TEST_DATABASE=sqlite pytest         # SQLite smoke mode: NOT a SQL Server verification
python manage.py check && python manage.py makemigrations --check --dry-run
ruff check apps config tests
```

Eight tests are known to fail outside a full SQL Server environment (4 in `tests/test_user_model.py`, 4 in
`tests/test_settings.py`); they fail identically on the Stage 6 baseline and are listed in the final report.

## Real money

A payment is real collected money only when it is `captured`, has `verified_at`, and `provider_mode == "live"`. The rule lives
in `apps/administration/services/order_money.py` and is reused by every financial figure. Do not restate it elsewhere.
