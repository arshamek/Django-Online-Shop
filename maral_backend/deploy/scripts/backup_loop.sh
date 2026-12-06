#!/usr/bin/env bash
# Entry point of the `backup` compose service: log backup every 15 minutes, full backup once a day at BACKUP_HOUR (UTC).
# A failing run is logged and retried on the next tick; the container exits non-zero after 3 consecutive failures so the
# orchestrator / watchdog notices (a silent backup service is the usual way backups quietly stop existing).
set -uo pipefail
HOUR="${BACKUP_HOUR:-02}"
failures=0
last_full=""
while true; do
  today="$(date -u +%F)"
  mode=log
  if [ "$(date -u +%H)" = "$HOUR" ] && [ "$last_full" != "$today" ]; then mode=full; fi
  if /scripts/backup.sh "$mode"; then
    failures=0; [ "$mode" = full ] && last_full="$today"
    touch /tmp/backup-ok
  else
    failures=$((failures + 1)); echo "{\"component\":\"backup\",\"msg\":\"$mode backup FAILED ($failures in a row)\"}"
    [ "$failures" -ge 3 ] && exit 1
  fi
  sleep 900
done
