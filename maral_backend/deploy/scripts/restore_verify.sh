#!/usr/bin/env bash
# Prove that a backup can actually be restored (a backup that was never restored is a hope, not a backup).
# Usage: restore_verify.sh [path-to-.bak]   (default: the newest full backup)
# Restores into a SCRATCH database (never the live one), runs DBCC CHECKDB and a content sanity check, then drops it.
# Exit 0 only if every step passed. Run it from the backup container:  docker compose ... exec backup /scripts/restore_verify.sh
set -euo pipefail
DB_NAME="${DB_NAME:-maral}"
DB_HOST="${DB_HOST:-sqlserver}"
BACKUP_DIR="${BACKUP_DIR:-/var/opt/mssql/backup}"
DATA_DIR="${DATA_DIR:-/var/opt/mssql/data}"
SCRATCH="${DB_NAME}_restore_verify"
: "${SQLCMDPASSWORD:?SQLCMDPASSWORD must be set}"
Q=("${SQLCMD_BIN:-/opt/mssql-tools18/bin/sqlcmd}" -C -S "$DB_HOST" -U sa -b -h -1 -W -s "|")

FILE="${1:-$(ls -1t "$BACKUP_DIR"/${DB_NAME}_full_*.bak | head -n1)}"
[ -f "$FILE" ] || { echo "backup file not found: $FILE" >&2; exit 1; }
echo "verifying restore of $(basename "$FILE") into scratch database $SCRATCH"

cleanup() { "${Q[@]}" -Q "IF DB_ID(N'$SCRATCH') IS NOT NULL BEGIN ALTER DATABASE [$SCRATCH] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [$SCRATCH]; END" >/dev/null 2>&1 || true; }
trap cleanup EXIT

LISTING="$("${Q[@]}" -Q "SET NOCOUNT ON; RESTORE FILELISTONLY FROM DISK = N'$FILE' WITH CHECKSUM;")"
DATA_LOGICAL="$(echo "$LISTING" | awk -F'|' '$3=="D"{print $1; exit}')"
LOG_LOGICAL="$(echo "$LISTING" | awk -F'|' '$3=="L"{print $1; exit}')"
[ -n "$DATA_LOGICAL" ] && [ -n "$LOG_LOGICAL" ] || { echo "could not read the backup's file list" >&2; exit 1; }

"${Q[@]}" -Q "RESTORE DATABASE [$SCRATCH] FROM DISK = N'$FILE' WITH CHECKSUM, REPLACE, STATS = 25,
  MOVE N'$DATA_LOGICAL' TO N'$DATA_DIR/${SCRATCH}.mdf', MOVE N'$LOG_LOGICAL' TO N'$DATA_DIR/${SCRATCH}.ldf';"
echo "restore completed; running DBCC CHECKDB"
"${Q[@]}" -Q "DBCC CHECKDB ([$SCRATCH]) WITH NO_INFOMSGS, ALL_ERRORMSGS;"

MIGRATIONS="$("${Q[@]}" -Q "SET NOCOUNT ON; SELECT COUNT(*) FROM [$SCRATCH].dbo.django_migrations;" | tr -d '[:space:]')"
USERS="$("${Q[@]}" -Q "SET NOCOUNT ON; SELECT COUNT(*) FROM [$SCRATCH].dbo.accounts_user;" | tr -d '[:space:]' || echo "?")"
[ "${MIGRATIONS:-0}" -gt 0 ] || { echo "restored database has no migration history - backup is not usable" >&2; exit 1; }
echo "OK: restored $(basename "$FILE"): $MIGRATIONS migrations applied, $USERS user rows, CHECKDB clean"
