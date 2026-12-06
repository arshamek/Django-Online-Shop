#!/usr/bin/env bash
# SQL Server backup (Phase 12). Usage: backup.sh full | log
#   full : compressed, checksummed full backup, then RESTORE VERIFYONLY on the new file
#   log  : transaction-log backup (every 15 minutes => RPO ~15 min). Requires a prior full backup.
# Files are written by the SQL Server process into $BACKUP_DIR (a volume shared with the database container).
# Pruning only happens after a fresh, VERIFIED full backup exists, so a failed night never deletes the last good chain.
# Credentials come from SQLCMDPASSWORD (never on the command line, so they do not show in `ps`).
set -euo pipefail

MODE="${1:?usage: backup.sh full|log}"
DB_NAME="${DB_NAME:-maral}"
DB_HOST="${DB_HOST:-sqlserver}"
BACKUP_DIR="${BACKUP_DIR:-/var/opt/mssql/backup}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
: "${SQLCMDPASSWORD:?SQLCMDPASSWORD (the SA password) must be set}"
SQLCMD=("${SQLCMD_BIN:-/opt/mssql-tools18/bin/sqlcmd}" -C -S "$DB_HOST" -U sa -b -h -1 -W)

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
log() { printf '{"ts":"%s","component":"backup","mode":"%s","msg":"%s"}\n' "$(date -u +%FT%TZ)" "$MODE" "$1"; }

case "$MODE" in
  full)
    FILE="$BACKUP_DIR/${DB_NAME}_full_${STAMP}.bak"
    log "starting full backup -> $(basename "$FILE")"
    "${SQLCMD[@]}" -Q "BACKUP DATABASE [$DB_NAME] TO DISK = N'$FILE' WITH COMPRESSION, CHECKSUM, STATS = 25, NAME = N'${DB_NAME} full ${STAMP}';"
    if ! "${SQLCMD[@]}" -Q "RESTORE VERIFYONLY FROM DISK = N'$FILE' WITH CHECKSUM;"; then
      mv "$FILE" "$FILE.FAILED"   # out of the restore chain: restore_verify.sh / pruning only consider *.bak
      log "full backup FAILED verification and was quarantined as $(basename "$FILE").FAILED"
      exit 1
    fi
    log "full backup verified"
    # prune only now that a verified full exists
    find "$BACKUP_DIR" -maxdepth 1 -type f \( -name "${DB_NAME}_full_*.bak" -o -name "${DB_NAME}_log_*.trn" \) -mtime +"$RETENTION_DAYS" -print -delete \
      | while read -r f; do log "pruned $(basename "$f")"; done
    ;;
  log)
    if ! ls "$BACKUP_DIR"/${DB_NAME}_full_*.bak >/dev/null 2>&1; then
      log "no full backup yet - log backup skipped"; exit 0
    fi
    FILE="$BACKUP_DIR/${DB_NAME}_log_${STAMP}.trn"
    "${SQLCMD[@]}" -Q "BACKUP LOG [$DB_NAME] TO DISK = N'$FILE' WITH COMPRESSION, CHECKSUM;"
    log "log backup written $(basename "$FILE")"
    ;;
  *) echo "usage: backup.sh full|log" >&2; exit 2 ;;
esac
