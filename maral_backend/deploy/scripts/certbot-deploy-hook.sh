#!/usr/bin/env bash
# certbot --deploy-hook: publish a (re)issued certificate to the directory nginx mounts, then reload nginx.
#
# Why a copy and not a bind mount of /etc/letsencrypt/live/<host>: certbot's files there are RELATIVE SYMLINKS into
# ../../archive. Mounted into a container those links point nowhere and nginx fails to start. `install` copies the
# link TARGET's content, so the mounted directory holds real files.
#
#   certbot certonly --standalone -d "$API_HOST" \
#     --pre-hook  "docker compose --env-file .env.prod -f docker-compose.prod.yml stop nginx" \
#     --deploy-hook "/opt/maral/deploy/scripts/certbot-deploy-hook.sh" \
#     --post-hook "docker compose --env-file .env.prod -f docker-compose.prod.yml start nginx"
#
# (standalone needs port 80 free, hence the stop/start: a few seconds of downtime every ~60 days.)
# certbot sets RENEWED_LINEAGE to /etc/letsencrypt/live/<host>.
set -euo pipefail
: "${RENEWED_LINEAGE:?must be run by certbot (--deploy-hook)}"
DEST="${TLS_CERT_DIR:-/etc/maral/tls}"
install -d -m 750 "$DEST"
install -m 644 "$RENEWED_LINEAGE/fullchain.pem" "$DEST/fullchain.pem"
install -m 640 "$RENEWED_LINEAGE/privkey.pem"   "$DEST/privkey.pem"
echo "certificate for $(basename "$RENEWED_LINEAGE") installed in $DEST"
