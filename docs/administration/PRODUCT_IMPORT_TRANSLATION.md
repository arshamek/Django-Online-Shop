# Product management, Import Center and Translation Center (Phase 10, Stage 4)

All of this is backend: staff REST endpoints under `/api/v1/staff/` and Django Admin. No frontend screens were built or
changed (the React app has no administration UI). Business rules live in the existing services; the endpoints and admin
actions call them and add permission checks, audit rows and validation messages.

## Permissions

| Permission | Used for | Default roles |
|---|---|---|
| `catalog_manage` | create / edit products, variants, images, brands, categories, translations; read the Translation Center | Product Manager |
| `products_publish` | making a product `active` (single, bulk, Django Admin, import publish) | Product Manager, Super Admin. **Not** Import Manager |
| `translations_approve` | approve / reject translations, replace or delete an **approved** translation, mark text as approved | Product Manager, Super Admin |
| `imports_manage` | run, retry, cancel jobs; read the Import Center | Import Manager |
| `imports_review_matches` | approve / reject listings (single and bulk reject) | Import Manager |

`translations_approve` is new in this stage (migration `accounts/0006`). Nothing was granted to Import Manager.

## Product management

| Endpoint | Notes |
|---|---|
| `GET /staff/products` | Paginated. Filters `status`, `q` (slug, SKU, name), `brand`, `category`, `source`, `missing_translation` = true or false; `ordering` = `created_at`, `updated_at`, `slug`, `status`, `price` (prefix `-`). Each row adds name, active variants, price range (IRR), stock totals, per-language translation status |
| `GET /staff/products/<id>` | Detail now also returns per-variant stock (`on_hand`, `reserved`, `safety_stock`, `sellable`) and `translation_overview` |
| `POST/PATCH /staff/products...` | Existing create / edit (unchanged contract) |
| `POST /staff/products/<id>/status` | Existing status machine incl. `archived` and restore; `active` needs `products_publish` |
| `POST /staff/products/bulk-status` | Up to 100 ids, one target status. Same `publishing.change_status` rules per product, audited per product (`bulk=true`); failures are reported per product. Targeting `active` needs `products_publish` for the whole request |
| `GET /staff/products/<id>/history` | Paginated audit events whose target is that product (`catalog.`, `translations.`, `imports.` actions only) |
| `GET/POST /staff/brands`, `GET/PATCH /staff/brands/<id>` | Create, edit, translate, deactivate. Deactivation is refused while active products use the brand |
| `GET/POST /staff/categories`, `GET/PATCH /staff/categories/<id>` | Same, plus parent changes with cycle protection. Deactivation is refused while active products or active sub-categories use it |

Nothing is deleted through the API: brands, categories and products are deactivated / archived. Variant price changes keep
the old and new price in the audit event (`price_before`, `price_after`). Images and media keep their existing endpoints.

Validation errors use the existing error format (`code`, `fields`).

### Translation approval cannot be bypassed through product forms

Product create / edit and the product translation endpoint save translations through one guard: origin `source` (which
means *approved*) and replacing an already approved translation need `translations_approve`. In Django Admin the product's
translation inline shows origin and status read-only, refuses edits of approved text without that permission, and an
approver's edit returns the text to `human`.

### Django Admin (products)

Product list shows translation status per language; status and `published_at` are read-only (changed by actions only);
the bulk "delete selected" action is removed; a product can be deleted only if it is a draft that no order refers to.

## Import Center

Reuses the Phase 5 engine and its endpoints (`/staff/imports/...`): sources with authorisation status, job list / detail /
logs / items, retry, cancel, listing review, approve, reject, publish. Added in Stage 4:

* `GET /staff/imports/jobs`: filters `status`, `source`, `job_type`, `trigger`, `provider_mode`, `has_failures`,
  `created_from`, `created_to`. This is the import history.
* `GET /staff/imports/products`: new filters `data_origin` (`fixture` = demo data, `live`), `needs_review=true`,
  `updated_from`, `updated_to`.
* `GET /staff/imports/sources`: adds `pending_review` and `last_job` per source.
* `POST /staff/imports/products/bulk-reject`: up to 50 listings, same service as the single reject; published listings are
  refused per item. **There is deliberately no bulk approve or bulk publish**: approving needs a match decision per listing,
  and publishing needs `products_publish` and per-product blockers.
* Django Admin: read-only job, item, log and listing pages with *retry*, *cancel* (jobs; `imports_manage`) and *reject*
  (listings; `imports_review_matches`) actions that call the same services and write audit rows.

### Automatic publishing (security change)

Before: with `IMPORTS_AUTO_PUBLISH=true`, any approval or the periodic readiness task published products with **no user**.
Now:

* `publication.publish(listing, actor)` requires an actor; the catalogue then checks `products_publish`.
* Auto-publishing runs only when `IMPORTS_AUTO_PUBLISH=true` **and** `IMPORTS_AUTO_PUBLISH_ACTOR_EMAIL` names an active
  staff account that holds `products_publish`. It publishes in that account's name and writes
  `imports.product.auto_published` (`via=policy`). If the account is missing, inactive, not staff or lacks the permission,
  nothing is published and a warning is logged.
* A Django system check (`imports.E001`, tag `security`) fails when auto-publish is on and no account is named.
* Default stays off. Import Manager never gains `products_publish`; no import path publishes without it.

## Translation Center

Existing endpoints are reused: jobs, retry, per-product status, correction (`PUT .../products/<id>/<language>`) and
approve. Added:

| Endpoint | Notes |
|---|---|
| `GET /staff/translations/items` | Paginated product translations. Filters `language`, `product` (slug or id), `status`, `origin`, `q`, `updated_from`, `updated_to` |
| `GET /staff/translations/gaps?language=&kind=` | `missing` (no row), `incomplete` (row lacks a description the source has), `needs_attention` (`machine`, `needs_review`, `stale`) |
| `GET /staff/translations/items/<id>/<language>` | Original and translation side by side, status, origin, provider, model, reviewer, timestamps, `source_hash_matches`, machine / human-reviewed flags, latest job (status, error code, attempts), `can_approve` |
| `POST .../items/<id>/<language>/reject` | Reason required. Sets `needs_review`; the text is kept; audited with before / after |
| `POST /staff/translations/bulk-approve` | Up to 50 items; each uses `translate.approve`; per-item result and audit |
| `GET /staff/translations/languages` | Read-only: supported languages with counts by status and missing products |
| `GET .../items/<id>/<language>/history` | Audit events of that language |

Rules enforced in `services/translate.py` (so every path shares them): approving or rejecting needs
`translations_approve`; a **stale** translation (source changed) cannot be approved; replacing an approved translation needs
`translations_approve`. Machine-generated and human-reviewed text are distinguishable by `origin` / `status`.

Django Admin: a read-only Translation Center page (filters, search, date hierarchy) with an *approve* action gated by
`translations_approve`; the generic translation-record admin is now read-only.

### Limits

* "Rejected" is represented as `needs_review` plus an audit event (there is no separate rejected status in the model).
* The set of supported languages (`fa`, `en`, `ar`, `tr`) is defined in code; the API lists it but cannot enable another one.
* Bulk actions exist only for translations (approve), products (status) and listings (reject).
* History endpoints read the audit log, so they show only events recorded since auditing of that action was added.
