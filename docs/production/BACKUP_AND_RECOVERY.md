# Backup and recovery

> **Status.** Scripts and procedures were written in Phase 12. The scripts' *decision logic* (what is pruned, when, what
> happens on a failed verification) was executed against a stubbed `sqlcmd`. **No backup has been taken from, and no restore
> has been performed on, a real SQL Server.** Until `restore_verify.sh` has passed on staging, treat the backups as
> unproven. "Backup restoration is tested" is an acceptance criterion that is **not yet met**.

## 1. What is protected, and how

| Data | Mechanism | Objective (design target, unproven) |
|---|---|---|
| SQL Server database (orders, payments, customers, catalogue, audit) | Full backup daily (02:00 UTC), transaction-log backup every 15 min, `COMPRESSION, CHECKSUM`; recovery model `FULL` | **RPO ≈ 15 min**, **RTO** = time to restore full + logs (unmeasured; depends on size) |
| Uploaded media (avatars, product images) | Docker volume `media` — **not covered by `backup.sh`** | Back up the volume with host tooling (`tar`/restic/snapshot), at least daily. **OPEN** |
| Configuration and secrets | `deploy/.env.prod`, TLS material | Store in a password manager / secret store **outside** the host. Losing `SECRET_KEY` invalidates all sessions; losing DB passwords is recoverable by `init-prod.sql`. |
| Redis (cache) | none — disposable by design | Loss costs speed only. |
| Redis (broker) | AOF `everysec` on a volume | Queued-but-unrun tasks can be lost on a hard crash (≤ 1 s). Periodic jobs recreate themselves; payment reconciliation catches missed payment work. |
| Catalogue search projection | Rebuildable: `manage.py rebuild_catalog_projection` | After any restore, run it. |

Backups live in the `sqlserver-backups` volume **on the same host as the database**. That protects against corruption and
mistakes, **not** against loss of the host or disk. **Off-host, encrypted copies are required and are not implemented here**
(provider-specific): copy the `.bak`/`.trn` files to object storage with client-side encryption and a retention policy,
and restrict who can delete them.

## 2. How the scripts behave (verified with a stub)

* `backup.sh full` — writes the backup, then `RESTORE VERIFYONLY … WITH CHECKSUM`. If verification fails the file is renamed
  `*.bak.FAILED` (so `restore_verify.sh` and pruning ignore it), the run exits non-zero. **Pruning runs only after a
  verified full backup**, so a failed night never deletes the last good chain.
* `backup.sh log` — skipped (logged) until the first full backup exists.
* `backup_loop.sh` — full once per day at `BACKUP_HOUR`, log every 15 min; the container exits after 3 consecutive failures
  and its health check goes unhealthy if no run succeeded in 30 min, so a silently dead backup service is visible.
* The password is passed through `SQLCMDPASSWORD`, never on a command line.
* **Log growth warning:** with the `FULL` recovery model the transaction log only shrinks after a log backup. If the backup
  service stops, the log file grows until the disk is full and the database stops accepting writes. Monitor the backup
  service (MONITORING.md) and disk space.

## 3. Prove the backups: restore verification

Run at least weekly and after every change to the backup setup:

```
docker compose --env-file deploy/.env.prod -f deploy/docker-compose.prod.yml --profile with-db \
  exec backup /scripts/restore_verify.sh          # newest full backup; or pass a path
```
It restores into a scratch database `<db>_restore_verify` (never the live one), runs `DBCC CHECKDB`, checks that
`django_migrations` has rows, prints user counts, then drops the scratch database. Exit 0 = the backup is usable.
Record the date, file name and duration in the log below — the duration is your measured RTO baseline.

| Date | Backup file | Duration | Result | Performed by |
|---|---|---|---|---|
| _(none yet)_ | | | | |

## 4. Routine tasks

* Check free disk on the `sqlserver-backups` and `sqlserver-data` volumes weekly (alert at 80 %).
* Quarterly: restore into a clean staging environment end-to-end and run the application against it (`smoke_prod.sh`).
* After a restore to a *different* host: set `DB_HOST`, run `init-prod.sql` (re-creates logins/users; the restored database
  contains the users but their server-level logins may be orphaned), then `ALTER USER maral_app WITH LOGIN = maral_app` if needed.

## 5. Recovery procedures

**General rules.** Stop writers first (`docker compose … stop web worker beat watchdog nginx`) so nothing writes while you
restore. Keep the damaged database/volume until the restored system is verified. Write down every step and time.

### 5.1 Restore to the latest full backup (loses everything after it)

```
sqlcmd -C -S sqlserver -U sa            # password via SQLCMDPASSWORD
> ALTER DATABASE [maral] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
> RESTORE DATABASE [maral] FROM DISK = N'/var/opt/mssql/backup/maral_full_<STAMP>.bak' WITH CHECKSUM, REPLACE, RECOVERY;
> ALTER DATABASE [maral] SET MULTI_USER;
```

### 5.2 Point-in-time restore (RPO ≈ 15 min)

```
> RESTORE DATABASE [maral] FROM DISK = N'…/maral_full_<STAMP>.bak' WITH CHECKSUM, NORECOVERY, REPLACE;
> RESTORE LOG [maral] FROM DISK = N'…/maral_log_<STAMP1>.trn' WITH CHECKSUM, NORECOVERY;
  … every log file in order …
> RESTORE LOG [maral] FROM DISK = N'…/maral_log_<STAMPn>.trn' WITH CHECKSUM, STOPAT = '2026-12-06T10:42:00', RECOVERY;
```
Use `STOPAT` just before the damaging event (bad migration, mass deletion). Log files must be contiguous; a missing file
ends the chain at the previous one.

### 5.3 After ANY restore — mandatory reconciliation

1. `manage.py migrate --check` (schema must match the running image).
2. `manage.py rebuild_catalog_projection`.
3. **Payments:** the restored database may not know about payments the provider captured after the backup. Run
   `manage.py reconcile_payments`, review every payment flagged `needs_review`, and compare provider settlement reports with
   orders for the lost window. Money that was captured but has no order must be refunded or the order recreated by a human.
4. Orders created after the backup are gone: customers who paid receive no order confirmation — contact them using the
   provider's records.
5. Invalidate sessions if the incident was a compromise (`SECRET_KEY` rotation logs everyone out).
6. `smoke_prod.sh`, then start `nginx` last.

### 5.4 Other failures

| Failure | Response |
|---|---|
| Redis cache lost | Restart; nothing to restore. Throttling and caching resume empty. |
| Redis broker lost | Restart; run `manage.py check_celery`; then `reconcile_payments` and `ops_status` to find work that was in flight. |
| `media` volume lost | Restore from the volume backup. Without one, product images must be re-imported and avatars are lost. |
| Host lost | New host → §4 restore on another host → DNS → TLS (certbot) → `deploy.sh`. |
| Backup service unhealthy / log disk filling | Fix the service first, run `backup.sh full` manually; as a last resort switch the database to `SIMPLE` recovery to stop log growth (this **ends point-in-time capability** until a new full backup + `FULL` is set). |

## 6. Payment reconciliation (operational procedure)

Implemented in Phase 8 and scheduled by Celery beat every `PAYMENTS_RECONCILE_INTERVAL_MINUTES` (default 15): it asks each
provider for the status of payments still pending, applies the answer through the same idempotent path as a webhook, and
records a `ReconciliationRun`. Phase 12 adds an **external** alert (watchdog) if no run happened in three intervals while
payments exist, if payments are stuck > 2 h, or if any await finance review. Finance should work the review queue daily.
Reconciliation against **provider settlement reports** (bank-side money) is not automated — **OPEN**, needs the real provider.
