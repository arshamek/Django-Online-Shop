# Dashboard metrics

Two payloads, two permissions (see [DASHBOARD_API_AND_PERMISSIONS.md](DASHBOARD_API_AND_PERMISSIONS.md)).
The dashboard only reads the database. Opening it never queues a task, starts an import or translation, refreshes a rate
or calls any provider.

## Operational dashboard (`dashboard_view`): counts, no money

| Metric | Rule | Source |
|---|---|---|
| Total orders | orders **placed** in the range | `Order.placed_at` |
| Pending orders (`pending`) | status `PENDING_PAYMENT` (awaiting payment) | `Order.status` |
| In progress | `PAID, PROCESSING, PURCHASE_PENDING, PURCHASED, IN_TRANSIT, CUSTOMS_PROCESSING, READY_TO_SHIP, SHIPPED` | `Order.status` |
| Completed orders | status `DELIVERED` | `Order.status` |
| Cancelled orders | status `CANCELLED` **or** `cancelled_at` set (so orders cancelled and later refunded still count) | `Order` |
| Refund-related | `REFUND_PENDING, PARTIALLY_REFUNDED, REFUNDED` | `Order.status` |
| By status | count per current status | `Order.status` |
| Imported products | `ExternalProduct` created in range, split by `data_origin` (`fixture` = demo data, `live` = authorised source) | `product_sources.ExternalProduct` |
| Import pipeline now | current count per pipeline status (not range-based) | `ExternalProduct.pipeline_status` |
| Failed imports | jobs in range with status `failed` or `partially_failed`; failed items of jobs in range; listings in `FAILED` now | `imports.ImportJob`, `ImportJobItem` |
| Pending translations | translation jobs `queued + running + failed` (failed = will retry); `dead` reported separately (needs staff). Current queue state | `translations.TranslationJob` |
| Currency and exchange-rate status | per source: health (existing `source_health`), last success, failures; per enabled route: `ok`, `stale_fallback` or `unavailable` with rate age, from stored rates through the Phase 6 resolver | `currencies.*` |
| Payment status | payments created in range by provider mode (`live`, `sandbox`, `mock`, `unknown`) and status; open attempts now; payments needing review. Counts only; real money = captured + verified + `live` (see [FINANCIAL_DEFINITIONS.md](FINANCIAL_DEFINITIONS.md)) | `payments.Payment` |
| Shipping status | shipments created in range by status; orders `READY_TO_SHIP` and `SHIPPED` now | `shipping.Shipment`, `Order` |
| Failed background jobs | Celery task results with status `FAILURE` and `date_done` in range: count and top task names. Arguments, results and tracebacks are **not** exposed. Dead translation jobs now | `django_celery_results.TaskResult` |
| Pending purchase inquiries | status `new` or `under_review` now; created in range | `ai_assistant.PurchaseInquiry` |
| AI usage | requests, by status and provider, input / output tokens, average latency, demo-mode requests, flagged-content requests (range) | `ai_assistant.UsageRecord` |

## Financial dashboard (`dashboard_finance_view`): IRR

| Metric | Definition |
|---|---|
| Revenue | gross revenue, completed refunds, net revenue, late-payment refunds, components (items, separate charges, shipping charged); **real money only** (captured + verified + live), plus `paid_not_counted` and `refunds_on_paid_not_counted` for orders marked paid without real money |
| Total revenue | the `gross_revenue` / `net_revenue` figures above (cash basis, orders paid in the range with real money collected) |
| Estimated profit | quote-time estimate net of refunds; `estimated` or `provisional` |
| Realized profit | `unavailable` or `provisional`; coverage counts and missing cost types are returned |
| Outstanding | awaiting payment (payable and overdue), pending refunds; expected / promised money, never revenue |

Exact formulas: [FINANCIAL_DEFINITIONS.md](FINANCIAL_DEFINITIONS.md).

## Cost of rendering

The currency block resolves each enabled exchange-rate route (stored rates only), so the operational dashboard issues a
few queries per configured route. That cost grows with the number of routes (configuration), not with orders. Every other
block uses a constant number of aggregate queries (tested).
