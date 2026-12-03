# Stage 5 - Currency, pricing and order administration

Status: implemented, awaiting review. Scope: currencies, exchange rates, prices, orders, payments and refunds (visibility),
shipments (visibility). Everything below reuses the Phase 6, 7 and 8 services; nothing here is a second implementation.
All paths are under `/api/v1`. Every response is staff-only and every permission is enforced on the backend (API **and**
Django Admin).

## 1. Who can do what

| Capability | Permission | Roles that hold it today |
|---|---|---|
| View / change currency flags, view rates, view prices, set a manual price, reprice | `pricing_manage` | Finance Manager, Super Admin |
| Enter a manual exchange rate | `rates_manual_set` | Super Admin only (not Finance Manager; grant it explicitly) |
| List and view orders | `orders_view` | Order Manager, Finance Manager, Customer Support, Super Admin |
| Move an order | `orders_manage` | Order Manager, Super Admin |
| Payments list/detail, payment attempts, provider refund attempts | `payments_view` (read), `payments_manage` (verify) | Finance Manager, Super Admin |
| View refunds | `orders_view` | Order Manager, Finance Manager, Customer Support, Super Admin |
| Open / approve / reject / execute refunds | `refunds_manage` | Finance Manager, Super Admin |
| Profit figures inside the order detail | `dashboard_finance_view` | Finance Manager, Super Admin |
| Order notes (content) | `support_notes_view` | Customer Support, Super Admin |
| Customer phone, email and delivery address on orders (and searching by them) | `customers_view` | Order Manager, Customer Support, Super Admin (not Finance Manager) |
| Payment and refund provider references (and searching by them) | `payments_view` | Finance Manager, Super Admin |
| Shipments | `orders_view` (view), `shipments_manage` (act) | see above |

Stage 5 adds **no** permission and changes **no** role. No migration is needed.

## 2. Currency management

* `GET /staff/currencies` - paginated. Filters: `search` (code/name), `is_active`, `is_source`, `is_display`, `kind=unit|real`,
  `ordering=code|name|sort_order`. Each row: flags, precision (`decimal_places`), formatting, `unit_of` (IRT = 10 IRR),
  `is_accounting_currency`, and the latest accepted `-> IRR` observation (an observation, not necessarily the rate pricing uses).
* `GET /staff/currencies/<code>` - settings, routes that use the currency, recent rates.
* `PATCH /staff/currencies/<code>` - only `name`, `symbol`, `is_source`, `is_display`, `is_active`, `sort_order`.
  Precision, `base_currency` and `base_factor` are **not editable**; IRR (the accounting currency) cannot be disabled.
  Disabling a currency that enabled routes still use returns a `warnings` entry. Each change is audited with the
  previous and new value (`currencies.currency_updated`, plus `currencies.currency_activated` / `_deactivated`).
* Django Admin uses the same service: no add, no delete, precision read-only.

## 3. Exchange-rate management

* `GET /staff/currencies/rates` - history, newest first, paginated. Filters: `pair=USD/IRR`, `base`, `quote`, `source`,
  `provider`, `kind`, `status`, `is_manual`, `from`, `to`, `search`; `ordering=rate_at|fetched_at|rate`.
  Unknown currencies, statuses, dates or orderings return **400** with a message (they are never silently ignored).
  Each row shows source, provider, timestamps, age, expiry, status and who entered a manual rate.
* `GET /staff/currencies/rates/current` - the **effective** rate per configured route (what pricing really uses, or the
  reason there is none) and the newest accepted observation per pair and source.
* `POST /staff/currencies/rates` - manual rate (`rates_manual_set`). Rate must be positive, finite, at most 10 decimals
  (more would be rounded, so it is refused), pair must be two different active currencies, a reason is mandatory,
  timestamp is the entry time. A correction is a **new row**; earlier rows are never changed or deleted. The audit entry holds
  the pair, rate, reason and the **previous** rate and its source.
* Django Admin: the add form applies the same validator; history rows are read-only and cannot be deleted.
* No rate provider is claimed to be live. Fixture and manual sources are not live feeds; the `current` response says so.

## 4. Pricing management

* `GET /staff/pricing/prices` - one row per variant. Filters: `search`, `sku`, `product` (id or slug), `currency`, `source`,
  `origin`, `status=priced|unpriced|blocked|manual`, `is_active`, `updated_from`, `updated_to`; `ordering=sku|final_irr|computed_at`.
  Shows the source price (amount + currency), the customer price in IRR and IRT (IRT = IRR / 10, exact), discount, origin
  (`pricing_engine` or `manual`), the exchange rate used by the last applied calculation, and the last calculation result.
  A blocked calculation is shown as an error with its blockers; the previous price stays in force.
* `GET /staff/pricing/prices/<variant id>` - the same plus the stored breakdown and the 20 latest history rows.
* `GET /staff/pricing/history` - now also filters by `sku`, `from`, `to`.
* `POST /staff/pricing/prices/<variant id>/manual` - manual price: whole-rial IRR, `final <= list`, active source currency,
  written reason. The discount is computed with Decimal (never taken from the client). It appends a `PriceHistory` row
  (cause `manual`) and one audit entry (`pricing.manual_price_set`) with previous and new values. Repeating the identical
  request changes nothing. Orders keep their own price snapshots; changing a price never touches an existing order.
* The catalogue editor's price change (Stage 4) now also appends the `PriceHistory` row (before, it overwrote silently).
* Bulk updates: the existing `POST /staff/pricing/reprice` (engine reprice, audited) is the only bulk operation.
  **Bulk manual prices are intentionally not offered**: there is no approved business rule for mass price edits.
* Django Admin: "Variant prices" lists prices read-only with a "Set manual price" page that calls the same service. The
  price inline in the product admin is read-only.

## 5. Order management

* `GET /staff/orders` - paginated. Search: order code, customer name / phone / email, tracking number, payment reference,
  SKU, source-order reference. Phone / email only match for `customers_view` holders, and payment references only for
  `payments_view` holders (a search hit would otherwise disclose the value). Filters: `status`, `order_type`, `payment_status=captured|pending|failed|none`,
  `shipping_status` (a shipment status or `none`), `currency`, `customer`, `date_from/date_to` (placed), `paid_from/paid_to`;
  `ordering=placed_at|total_irr|code|status`. Payment and shipment state are annotated, so the query count does not grow
  with the page size. `payment.state` is derived from **local** records; `payment.provider_confirmed` needs a verified capture.
* `GET /staff/orders/<id>` - customer, items with frozen price snapshots (list, unit, discount, fees, freight, customs and
  whether customs is an estimate, exchange-rate snapshot), `financial` block, shipping, failed operations, status history,
  `transition_options`. Taxes are **not recorded** by the system and are reported as such.
  `financial.payments` appears only with `payments_view`; profit only with `dashboard_finance_view` **and** only when real
  (live-mode) money was collected. Customer phone, email and the delivery address appear only with `customers_view`
  (otherwise `contact_visible` is false and the address is `null`); the customer's name stays visible. Refund provider
  references inside the detail appear only with `payments_view`.
  Support-note content is not embedded: use the existing audited `/staff/orders/<id>/notes`.
* `POST /staff/orders/<id>/transition` - the only way to move an order. The state machine in `apps/orders/state.py`
  decides what is possible; Stage 5 adds staff-process rules in one service shared by the API and Django Admin:
  refund statuses only via the refund workflow, `PAID` only via a verified payment, **a reason is required to cancel**, and
  **`confirm: true` is required for irreversible moves** (`CANCELLED`, `PURCHASED`, `SHIPPED`, `DELIVERED`).
  A refused move changes nothing. The audit entry holds previous status, new status, reason and `confirmed`.
* Django Admin: the order pages are read-only for everyone (status cannot be edited, even by a superuser) and gated by
  `orders_view`; a "Move order" page calls the same service. Search, filters and a money summary are available.

## 6. Payments and refunds

* `GET /staff/payments`, `GET /staff/payments/<id>` (`payments_view`). Every payment has a `confirmation` block:
  `recorded_status` (what our database says) versus `provider_confirmed` (status `captured` **and** verified by a signed
  callback or server-side verification). A captured row without verification is reported as `local_record_only`.
  Verification is **not** the same as real money: `counts_as_real_money` is true only for a verified payment made in
  `live` provider mode; `money_class` is `real` (captured + verified + live), `provisional` (live capture not verified yet), `test` (verified sandbox/mock/blank/unknown mode) or `none`. Filters: `status`, `provider`, `currency`, `confirmed`,
  `order`, `date_from/date_to`, `problem`, `needs_review`, `search` (provider reference, order code).
  Detail adds the ledger, all attempts for the same checkout, refunds, callbacks and reconciliation state.
  The hosted-payment redirect link, idempotency keys and provider payloads are never shown.
* A payment belongs to the **checkout**, which can hold several orders. Payments are shown at checkout level and are never split
  or added to a per-order figure.
* `GET /staff/refunds`, `GET /staff/refunds/<id>` (`orders_view`; acting needs `refunds_manage`): `status` is the local workflow state; provider refund
  attempts (with `payments_view`) carry their own confirmation (`succeeded` is provider-confirmed, `manual` is not).
  The refund's provider reference, and searching by it, need `payments_view`.
  Refund **execution** stays on the existing authorized endpoints; no GET view executes or verifies anything.

## 7. Shipments

* `GET /staff/shipments` (filters `status`, `open`, `problem`, `order`, `provider`, `carrier`, `has_tracking`,
  `date_from/date_to`; search tracking number, carrier reference, order code) and `GET /staff/shipments/<id>`.
  Viewing never contacts a carrier. `POST .../sync` is the only call that does, and is now audited (`shipment.synced`).
* No carrier cost and no delivery date is invented. The customer-facing shipping charge is shown with its
  estimated/confirmed status; the **actual carrier cost** is reported as `unavailable` because the system does not record it.

## 8. Financial rules applied everywhere

1. The order total is what was billed, never "collected revenue".
2. A payment is provider-confirmed only if captured and verified; everything else is a local record.
3. **Real money = captured + verified + `live` mode** (one rule, `order_money.real_payment_q`). A verified sandbox / mock / blank / unknown-mode payment is confirmed *as a test transaction*; it is reported in `test_collected_irr`, never in `collected_irr`, never as revenue, and an order paid only that way keeps its billed amount as outstanding (provisional) and has no profit.
4. Attempts are never added together; real money collected = sum of captured, verified, **live** payments (live captures without verification are reported as `provisional_live_irr`); more than one captured payment for a checkout is flagged (`duplicate_capture_suspected`).
5. Refunds are subtracted only when `completed` (order refund) / `succeeded` or `manual` (provider refund).
6. Outstanding = the total while the order awaits payment, otherwise 0; never guessed for cancelled orders.
7. Estimated profit is labelled estimated/provisional; realized profit is `unavailable` unless actual procurement cost is recorded (same helper as the Stage 3 reports).
8. Amounts are `Decimal`, serialised as strings, IRR; no currencies are mixed in a total.
9. Order-item snapshots are never recalculated with today's rates.

## 9. Audit actions added or enriched

`currencies.currency_updated|activated|deactivated`, `currencies.manual_rate_set` (adds previous rate),
`currencies.source.*` / `currencies.route.*` (admin edits), `pricing.manual_price_set`, `order.status_changed`
(adds `from_status`, `reason`, `confirmed`), `shipment.synced`. Audit metadata holds identifiers, statuses, amounts and
reasons only; no credentials, provider payloads or card data. Scoped visibility from Stage 2 is unchanged
(Finance: finance/payment/refund/pricing events; Order Manager: order/shipment events).

## 10. Known limitations

* *(Resolved in Stage 7.)* The Stage 3 revenue/profit reports now use the same real-money rule as the order and payment views;
  see FINANCIAL_DEFINITIONS.md.
* Delivery addresses (the order's `shipping_address`) are treated as customer PII together with phone and email.
* Actual carrier cost, taxes and a profit-per-shipment are not recorded by the system and are therefore shown as unavailable.
* Bulk manual price entry is not provided (no approved rule). The engine bulk reprice remains.
* Manual rates can only be stamped "now" through the API; the Django Admin form accepts a past timestamp.
* The order list's `payment_status` is derived from payment rows of the order's checkout; for a multi-order checkout all orders share it.
* Automatic rate synchronisation is only as live as the configured provider; none is claimed or tested live.
* Tests ran on SQLite. **SQL Server compatibility has not been tested.** The new queries use standard ORM constructs
  (`Exists`, `Subquery`, `select_related`); no raw SQL or database-specific functions were added.
* The catalogue editor still lets a `catalog_manage` holder (Product Manager) set a manual price through the catalogue API
  (as approved in Stage 4); it is now recorded in price history, but the permission model for it was not changed.
