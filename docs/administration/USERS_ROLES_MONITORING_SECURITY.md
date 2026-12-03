# Stage 6 - Users, roles, monitoring and security

Scope: staff account management, role / permission management, system monitoring, audit and security hardening.
Code: `apps/accounts/services/staff_accounts.py`, `apps/accounts/views/staff_users.py`, `apps/administration/services/monitoring.py`,
`apps/administration/monitoring_views.py`, `apps/common/redaction.py`.

## 1. Staff management workflows

Staff accounts (`is_staff` or `is_superuser`) and customer accounts are separate. Every account in an API response carries
`account_type`: `super_admin`, `staff` or `customer`. Customers stay on `/staff/customers`; staff accounts are on `/staff/users`.
A superuser without `is_staff` is treated as staff everywhere (it is never listed or editable as a customer).

| Action | Endpoint | Who |
|---|---|---|
| List / filter / search staff | `GET /staff/users?q&status&role&account_type&locked` | `staff_users_view` (Super Admin by default) |
| Staff detail (audited as `staff.user.viewed`) | `GET /staff/users/<id>` | `staff_users_view` |
| Role / permission matrix | `GET /staff/roles` | `staff_users_view` |
| Deactivate or suspend (reason required, ends sessions) | `POST /staff/users/<id>/deactivate` | Super Admin only |
| Reactivate | `POST /staff/users/<id>/reactivate` | Super Admin only |
| Clear login lockout | `POST /staff/users/<id>/unlock` | Super Admin only |
| End all sessions | `POST /staff/users/<id>/revoke-sessions` | Super Admin only |
| Replace defined roles | `PUT /staff/users/<id>/roles` body `{"roles": [...]}` | Super Admin only |

Rules, enforced in the service (not only in the view):

* Changing staff is **not a grantable permission**. `staff_users_view` is read-only; mutations need an active Super Admin.
* Nobody acts on themselves (no self-promotion, no self-lockout). Django Admin makes your own `status` read-only for the same reason.
* Only the five defined roles are assignable through the API. `Super Admin`, unknown names and ad-hoc groups are refused
  (`role_not_assignable`). Ad-hoc groups a user already has are left untouched and listed as `other_groups`.
* Roles go only to staff accounts. A customer cannot be given a role; turning a customer into staff is done in Django Admin by a Super Admin (audited).
* A Super Admin account's roles are not edited through the API (they bypass every check anyway).
* The last active Super Admin cannot be deactivated (rows are locked so two concurrent requests cannot remove both).
* Each change and its audit row commit in one database transaction; if the audit write fails the change is rolled back.
  No network call happens in these paths.
* Responses never contain password hashes, tokens, OTP data or session keys. `direct_permissions` lists permissions granted to
  a user outside any group (normally empty; anything there is worth reviewing).

Django Admin parity: the same rules apply in `UserAdmin` (Super Admin-only access fields, last-Super-Admin protection, own status read-only).
Setting a password in Django Admin is audited (`staff.user.password_set_by_admin`) and ends the target's sessions.
Django's stock **Group** editor is replaced: the whole module is Super Admin only, the six role groups are read-only there, and
create / rename / delete / permission changes are attributed to the acting Super Admin and audited.

## 2. Role and permission matrix

Source of truth: `apps/accounts/roles.py`. Role groups are re-synchronised from code after every migrate; editing them by hand is refused,
even for a Super Admin. `GET /staff/roles` also reports `in_sync` per role so drift is visible. Super Admin is the `is_superuser` flag.

| Permission | Super Admin | Product Manager | Import Manager | Finance Manager | Order Manager | Customer Support |
|---|---|---|---|---|---|---|
| `ai_manage` | ✔ | ✔ | – | – | – | – |
| `auditlog_finance_view` | ✔ | – | – | ✔ | – | – |
| `auditlog_orders_view` | ✔ | – | – | – | ✔ | – |
| `auditlog_view` | ✔ | – | – | – | – | – |
| `catalog_manage` | ✔ | ✔ | – | – | – | – |
| `customers_suspend` | ✔ | – | – | – | – | ✔ |
| `customers_unlock` | ✔ | – | – | – | – | ✔ |
| `customers_view` | ✔ | – | – | – | ✔ | ✔ |
| `dashboard_finance_view` | ✔ | – | – | ✔ | – | – |
| `dashboard_view` | ✔ | ✔ | ✔ | ✔ | ✔ | – |
| `imports_manage` | ✔ | – | ✔ | – | – | – |
| `imports_review_matches` | ✔ | – | ✔ | – | – | – |
| `monitoring_view` | ✔ | – | – | – | – | – |
| `orders_manage` | ✔ | – | – | – | ✔ | – |
| `orders_view` | ✔ | – | – | ✔ | ✔ | ✔ |
| `payments_manage` | ✔ | – | – | ✔ | – | – |
| `payments_view` | ✔ | – | – | ✔ | – | – |
| `pricing_manage` | ✔ | – | – | ✔ | – | – |
| `products_publish` | ✔ | ✔ | – | – | – | – |
| `rates_manual_set` | ✔ | – | – | – | – | – |
| `refunds_manage` | ✔ | – | – | ✔ | – | – |
| `reports_view` | ✔ | – | – | ✔ | – | – |
| `shipments_manage` | ✔ | – | – | – | ✔ | – |
| `shipping_manage` | ✔ | – | – | – | ✔ | – |
| `staff_users_view` | ✔ | – | – | – | – | – |
| `support_notes_manage` | ✔ | – | – | – | – | ✔ |
| `support_notes_view` | ✔ | – | – | – | – | ✔ |
| `translations_approve` | ✔ | ✔ | – | – | – | – |

Decisions preserved: `products_publish` is separate from import permissions; `rates_manual_set` is Super Admin only by default;
`translations_approve` is its own permission; audit visibility is scoped (`auditlog_view` all, `auditlog_finance_view`, `auditlog_orders_view`).
**Stage 6 additions:** `staff_users_view` (new, read-only) and `monitoring_view` (existed, now used) are held by no role: Super Admin only
unless a Super Admin explicitly grants them to an ad-hoc group. This is a deliberate default; say if a role should hold them.

## 3. Monitoring

Endpoints (need `monitoring_view`): `GET /staff/monitoring` (everything) and `GET /staff/monitoring/<section>` for
`health`, `celery`, `jobs`, `pipelines`, `providers`, `events`. Django Admin: Administration > System monitoring.

**Loading these pages never contacts a payment, shipping, AI, translation, marketplace or exchange-rate provider.** The only probes are
local: `SELECT 1`, Redis `PING` (2 s timeout), broker queue length (`LLEN`), and a pending-migration check. A Celery worker ping runs only
with `?probe_workers=true` (1 s timeout).

Every entry has a `status` and the `evidence` behind it.

| status | Meaning |
|---|---|
| `ok` | Fresh positive evidence: a probe passed during this request, or stored results are within threshold |
| `configured` | Configuration complete (and admin-verified where required). **Not probed**: says nothing about reachability |
| `degraded` | Partial problem: stale heartbeat, some failed tasks, stuck tasks |
| `failing` | A probe or recent stored results show failure |
| `not_verified` | Enabled, but a required verification is missing (eligibility, sandbox check, staff provider test) |
| `mock` | Mock / demo / fixture implementation in use. Not a real integration |
| `disabled` | Deliberately off |
| `not_configured` | Required configuration missing |
| `unknown` | Not checked and no stored evidence (never shown as healthy) |
| `unavailable` | The check itself could not run (reported with the exception class name only) |

| evidence | Meaning |
|---|---|
| `active_probe` | Checked now |
| `stored_state` | From rows / timestamps the app stored earlier |
| `configuration` | Settings / admin configuration only |
| `none` | Nothing known |

What each section is based on:

* **health**: readiness = database, Redis (and the broker if separate) answered. Workers are not part of readiness. `database.vendor`
  is what Django is actually connected to (`sqlite`, `microsoft`, ...).
* **celery**: beat heartbeat (cache), stored task results (`django_celery_results`), broker queue lengths (Redis broker only), optional worker ping.
  With no heartbeat and no results the status is `unknown`. Heartbeat missing while tasks still complete is `degraded`.
  If the results table cannot be read, that part is `unavailable` and the rest still renders.
* **jobs**: import jobs (queued / running / waiting / failed and partially failed in 24 h / stalled), translation jobs (queued, running, retrying,
  dead, stalled), payments (open attempts, needing review, failed in 24 h), Celery failures by task name. Counts and ages only.
* **pipelines**: import listings by pipeline status, translation jobs by status, import provider mode.
* **providers**: payments, shipping, AI assistant, translation, exchange-rate sources, import sources. Built from configuration and stored
  results. `credentials` are reported only as yes/no.
* **events**: recent failed Celery tasks (name and time only) and 24 h counts of selected security / payment audit actions (no actors).

Limitations:

* `configured` is not `works`. Only a staff-run provider test (AI) or real traffic proves a provider works, and this page runs neither.
* Application logs go to stdout and are not stored by the app, so no log lines are shown.
* A cache that is per-process (local memory) cannot carry the beat heartbeat between processes; that shows as `unknown`.
* Celery `PENDING` tasks are not stored by the database result backend; queued work is visible only through broker queue length (Redis broker).
* Task arguments, results and tracebacks are never exposed. The payload is also passed through recursive redaction (secrets and personal data).
* SQL Server behaviour of the new code has **not** been tested (see section 5).

## 4. Audit access, redaction and retention

* **Access:** `GET /staff/audit-logs` and Django Admin. `auditlog_view` sees everything; `auditlog_finance_view` and `auditlog_orders_view` see only their
  action prefixes; staff, auth and role events are invisible to the scoped roles. `monitoring_view` and `staff_users_view` do **not** open the audit log.
  The API is read-only and paginated; `user_agent` is not exposed.
* **Append-only:** instance `save()` on an existing row, `delete()`, queryset `update()` / `delete()` / `bulk_update()` and `_raw_delete()` raise
  `AppendOnlyError`; Django Admin offers view only. Deleting a user clears only the `actor` foreign key; `actor_public_id` is kept.
* **Redaction:** metadata is redacted recursively (nested dicts and lists) for keys that look like passwords, tokens, secrets, API keys, cookies,
  sessions, OTP, card data, IBAN, credentials, signatures or hashes. The structured-log processor uses the same rules. Monitoring output additionally masks
  e-mail addresses, phone numbers and bearer credentials.
* **Retention:** audit rows are kept indefinitely. There is no purge job and none was added. (Import-log and AI-conversation retention are separate and unchanged.)
  Archiving or deleting old rows is an operational decision that would need a deliberate, separately approved procedure.

Audit coverage reviewed in Stage 6 (new actions in bold):

| Event | Audit action |
|---|---|
| Staff viewed / deactivated / suspended / reactivated / unlocked / sessions revoked | **`staff.user.viewed`**, **`.deactivated`**, **`.suspended`**, **`.reactivated`**, **`.unlocked`**, **`.sessions_revoked`** |
| Roles replaced via API (before / after) | **`staff.user.roles_changed`** plus `staff.groups.add` / `.remove` (actor attributed) |
| Group membership or role permissions changed | `staff.groups.*`, `staff.role.permissions_*` (flagged `via_sync` when from `sync_roles`) |
| Staff created / changed / deleted in Django Admin | `staff.user.created`, `staff.user.access_changed`, `staff.user.deleted` |
| Admin password set | **`staff.user.password_set_by_admin`** |
| Group created / renamed / deleted in Django Admin | **`staff.group.created`**, **`.renamed`**, **`.deleted`** |
| `is_staff` / `is_superuser` / staff status changed, or a privileged account created, by direct model save (shell, scripts, `createsuperuser`) | **`staff.user.access_changed`** (`source: model_save`), **`staff.user.privileged_account_created`** |
| Customer suspend / reactivate / unlock / session revoke / view | `staff.customer.*` (existing) |

## 5. Known operational limitations

* Queryset `.update()`, `bulk_update()` and raw SQL on the user table send no signals and are **not** audited; the model-save safety net covers `save()` only.
  Restrict direct database write access and consider database-level auditing / triggers (not added: not testable here, and no database configuration was changed).
* Direct database writes to `audit_auditlog` cannot be stopped by application code; use database permissions (insert-only role) in production.
* `shell`-level changes with no acting user are allowed by design (migrations, management commands); they are audited as above but not blocked.
* The last-Super-Admin rule cannot be reached through the normal UI/API (actor and target are always different Super Admins); it protects against concurrent changes.
* Verified on SQLite only (see the Stage 6 report). **SQL Server was not tested.**
