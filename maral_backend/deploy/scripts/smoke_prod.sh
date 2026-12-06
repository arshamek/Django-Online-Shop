#!/usr/bin/env bash
# Post-deploy smoke test against the RUNNING stack. Exit 0 only if every check passes. Safe to run repeatedly:
# read-only requests, no orders, no accounts.   Usage: smoke_prod.sh   (reads deploy/.env.prod)
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env.prod; set +a
COMPOSE=(docker compose --env-file .env.prod -f docker-compose.prod.yml)
BASE="https://${API_HOST}"
fail=0
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS  $name"; else echo "FAIL  $name"; fail=1; fi; }
status_is() { [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "${@:2}")" = "$1" ]; }
header_has() { curl -sI --max-time 10 "$2" | tr -d '\r' | grep -qi "^$1"; }

check "liveness /health/ is 200"                    status_is 200 "$BASE/health/"
check "http redirects to https"                     status_is 301 "http://${API_HOST}/api/v1/"
check "API root answers"                            status_is 200 "$BASE/api/v1/"
check "HSTS header present"                         header_has "strict-transport-security" "$BASE/api/v1/"
check "nosniff header present"                      header_has "x-content-type-options: nosniff" "$BASE/api/v1/"
check "API docs are NOT public"                     status_is 404 "$BASE/api/docs/"
check "API schema is NOT public"                    status_is 404 "$BASE/api/schema/"
check "readiness is NOT public (/ready/)"           status_is 403 "$BASE/ready/"
check "django admin is NOT open to the internet"    status_is 403 "$BASE/${DJANGO_ADMIN_URL_PATH}/"
check "private endpoint refuses anonymous (/me)"    status_is 401 "$BASE/api/v1/me"
check "readiness inside the network"                "${COMPOSE[@]}" exec -T web python -c "import urllib.request,sys; r=urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/ready/', headers={'Host': '${ALLOWED_HOSTS%%,*}', 'X-Forwarded-Proto': 'https'}), timeout=10); sys.exit(0 if r.status==200 else 1)"
check "celery worker answers a ping"                "${COMPOSE[@]}" exec -T worker celery -A config inspect ping --timeout 5
check "migrations fully applied"                    "${COMPOSE[@]}" exec -T web python manage.py migrate --check
check "django deploy check clean"                   "${COMPOSE[@]}" exec -T web python manage.py check --deploy --fail-level WARNING
check "preflight has no ERROR"                      "${COMPOSE[@]}" exec -T web python manage.py preflight
# ops_status: 0 healthy, 1 warnings (e.g. providers not configured yet: acceptable), 2 critical (fail)
"${COMPOSE[@]}" exec -T web python manage.py ops_status --probe-workers >/dev/null 2>&1; rc=$?
if [ "$rc" -le 1 ]; then echo "PASS  ops_status has no critical alert (exit $rc)"; else echo "FAIL  ops_status reports a CRITICAL alert"; fail=1; fi

[ "$fail" -eq 0 ] && echo "SMOKE TEST PASSED" || echo "SMOKE TEST FAILED"
exit "$fail"
