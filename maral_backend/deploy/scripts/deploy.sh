#!/usr/bin/env bash
# Guarded production deploy. It never runs without an explicit, typed approval.
#
#   deploy/scripts/deploy.sh                      # interactive: you must type  deploy <image>
#   MARAL_DEPLOY_CONFIRM="deploy <image>" deploy/scripts/deploy.sh      # non-interactive: the approver sets this
#   WITH_DB=1 deploy/scripts/deploy.sh            # also manage the bundled SQL Server + backup service
#
# Order: validate -> mandatory pre-deploy backup -> pull -> infra -> preflight+migrate -> app -> nginx reload -> smoke test.
# If the migrate step (which runs the preflight gate first) fails, NOTHING of the new version is started.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=".env.prod"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f docker-compose.prod.yml)
[ "${WITH_DB:-0}" = 1 ] && COMPOSE+=(--profile with-db)

die() { echo "ERROR: $*" >&2; exit 1; }

[ -f "$ENV_FILE" ] || die "$ENV_FILE not found (copy .env.prod.example, fill it in, chmod 600)"
perm="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || stat -f '%Lp' "$ENV_FILE")"
[ "$perm" = 600 ] || die "$ENV_FILE must have mode 600 (is $perm): it holds every production secret"

set -a; . "./$ENV_FILE"; set +a
required=(MARAL_IMAGE API_HOST TLS_CERT_DIR SECRET_KEY ALLOWED_HOSTS DJANGO_ADMIN_URL DJANGO_ADMIN_URL_PATH CORS_ALLOWED_ORIGINS
          CSRF_TRUSTED_ORIGINS APP_DB_PASSWORD MIGRATE_DB_PASSWORD REDIS_CACHE_PASSWORD REDIS_BROKER_PASSWORD)
[ "${WITH_DB:-0}" = 1 ] && required+=(MSSQL_PID MSSQL_SA_PASSWORD)
for v in "${required[@]}"; do [ -n "${!v:-}" ] || die "$v is empty in $ENV_FILE"; done
case "$SECRET_KEY$APP_DB_PASSWORD$MIGRATE_DB_PASSWORD" in *CHANGE-ME*|*changeme*) die "placeholder secret left in $ENV_FILE";; esac
[ -f "$TLS_CERT_DIR/fullchain.pem" ] && [ -f "$TLS_CERT_DIR/privkey.pem" ] || die "TLS certificate not found in $TLS_CERT_DIR"
"${COMPOSE[@]}" config -q || die "compose file does not validate"

# ---- explicit approval ----------------------------------------------------------------------------------------
expected="deploy $MARAL_IMAGE"
echo "About to deploy $MARAL_IMAGE to $API_HOST."
echo "Required before this point: docs/production/DEPLOYMENT.md go-live checklist signed off."
if [ -n "${MARAL_DEPLOY_CONFIRM:-}" ]; then given="$MARAL_DEPLOY_CONFIRM"; else read -r -p "Type exactly '$expected' to continue: " given; fi
[ "$given" = "$expected" ] || die "approval text does not match - nothing was changed"

# ---- 1. backup confirmation (external DB) BEFORE anything is touched -------------------------------------------
if [ "${WITH_DB:-0}" != 1 ]; then
  # An external database cannot be backed up from here, so a human must vouch for a VERIFIED backup. Never skipped.
  echo "External database: a verified backup must exist BEFORE migrations run (docs/production/BACKUP_AND_RECOVERY.md)."
  if [ -n "${MARAL_DEPLOY_CONFIRM:-}" ]; then
    [ "${MARAL_BACKUP_VERIFIED:-}" = yes ] || die "non-interactive deploy with an external database also needs MARAL_BACKUP_VERIFIED=yes"
  else
    read -r -p "Type 'backup verified' to continue: " backup_ok
    [ "$backup_ok" = "backup verified" ] || die "no backup confirmation - nothing was changed"
  fi
fi

# ---- 2. infrastructure + mandatory backup (bundled DB) ----------------------------------------------------------
"${COMPOSE[@]}" pull
"${COMPOSE[@]}" up -d redis-cache redis-broker
if [ "${WITH_DB:-0}" = 1 ]; then
  "${COMPOSE[@]}" up -d sqlserver
  "${COMPOSE[@]}" run --rm db-init
  echo "Taking the mandatory pre-deploy backup ..."
  "${COMPOSE[@]}" up -d backup
  "${COMPOSE[@]}" exec -T backup /scripts/backup.sh full || die "pre-deploy backup FAILED - not deploying"
fi

# ---- 3. preflight gate + migrations (one-shot; aborts the deploy on any ERROR) --------------------------------
"${COMPOSE[@]}" run --rm migrate || die "preflight/migrate failed - the previous version is still running; see docs/production/DEPLOYMENT.md#rollback"

# ---- 4. application ---------------------------------------------------------------------------------------------
"${COMPOSE[@]}" up -d --remove-orphans web worker beat watchdog
"${COMPOSE[@]}" up -d nginx
# nginx resolves the `web` upstream only at start: after web was recreated it must re-resolve it.
"${COMPOSE[@]}" exec -T nginx nginx -s reload

# ---- 5. verification --------------------------------------------------------------------------------------------
"$(dirname "$0")/smoke_prod.sh"
echo "Deploy of $MARAL_IMAGE finished and smoke-tested."
