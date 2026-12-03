# Financial definitions

All amounts are **IRR (rials)**, `Decimal`, serialised as strings. Nothing is converted to Toman, nothing is a float, and
currencies are never added together. An amount that cannot be computed from recorded data is `null` with status
`unavailable`; it is never `0`.

## Statuses

| Status | Meaning |
|---|---|
| `confirmed` | A cash fact derived from recorded orders, payments and refunds |
| `estimated` | Computed from quote-time snapshots (pricing engine), not from actual costs |
| `provisional` | Computed, but some input is itself an estimate or the data is incomplete |
| `unavailable` | The data needed is not recorded |

## The real-money rule (Phase 10, Stage 7)

A payment is **real collected money** only if **all three** hold:

1. `status` is `captured`;
2. `verified_at` is not null (signature-verified callback or server-side verification);
3. `provider_mode` is **exactly** `live`.

Sandbox, mock, fixture, blank and unknown modes never count, whatever their status or verification. A `live` capture
without `verified_at` is **provisional**: it stays visible as a transaction (`money_class: provisional`,
`provisional_live_irr`) but is never counted as collected money. A verified non-live payment is a **test** transaction
(`money_class: test`, `test_collected_irr`).

The rule is implemented once, in `apps/administration/services/order_money.py` (`is_real_money_payment`,
`real_payment_q`, `real_money_exists`, `real_money_orders`) and every consumer uses those helpers: checkout payment
summaries, `collected_irr`, `real_money_collected()`, outstanding, estimated and realized profit availability, the order
list `real_money` flag, Django Admin order/payment pages, dashboard revenue and profit, and the revenue, orders,
product-profitability, currency-exposure and payments reports.

**`paid_at` is not revenue.** An order that carries `paid_at` but is not backed by real money (sandbox / mock / unknown
payment, unverified live capture, or no payment record) is *billed value*. It is excluded from revenue, profit, supplier
obligations and refund netting, and is reported apart as `paid_not_counted` (status `provisional`).

## Basis and dates

* Cash facts are dated when they happened: `Order.paid_at` (payment captured; the order must also pass the real-money rule) and `Refund.completed_at` (money returned).
* Order *counts* on the dashboard use a cohort basis: orders **placed** in the range, by their **current** status.
* A date range is inclusive on both ends, in the server time zone (UTC), default last 30 days, maximum 366 days.

## Definitions

| Term | Formula | Source |
|---|---|---|
| **Gross revenue** | `sum(Order.total_irr)` of orders with `paid_at` in the range **and** a real-money payment on their checkout | `orders.Order`, `payments.Payment` |
| **Paid, not counted** | orders with `paid_at` in the range **without** real money behind them (count and billed total, `provisional`). Never part of revenue or profit | `orders.Order`, `payments.Payment` |
| **Refunds (completed)** | `sum(Refund.amount_irr)`, status `completed`, `completed_at` in range, on orders that count as revenue (real money collected) | `orders.Refund` |
| **Refunds on paid, not counted** | completed refunds of orders marked paid without real money. Reported apart; they do **not** reduce net revenue | `orders.Refund` |
| **Net revenue** | gross revenue − completed refunds | derived |
| **Late-payment refunds** | completed refunds on orders that were never paid (payment arrived after cancellation). Reported apart; they do **not** reduce net revenue because that payment was never counted as revenue | `orders.Refund` |
| **Outstanding: awaiting payment** | `sum(total_irr)` of orders in `PENDING_PAYMENT`, split into still payable and past due. Expected money, **never** revenue (status `estimated`) | `orders.Order` |
| **Outstanding: refunds pending** | `sum(amount_irr)` of `requested` / `approved` refunds on orders with real money collected (money that can really be owed back) | `orders.Refund` |
| **Estimated profit** | per paid order: `(items revenue − quoted internal cost) × kept share`, summed. Items revenue = `sum(OrderItem.line_price_irr)`; quoted internal cost = `sum(quote_item.unit_internal_cost_irr × quantity)` (snapshot from the pricing engine). *Kept share* = `(order total − completed refunds) / order total`, clipped to 0..1 (refunds are order-level, so profit is scaled pro-rata). Rounded once, at the end, to whole IRR (half up) | `orders.OrderItem`, `pricing.PriceQuoteItem` |
| **Estimated gross margin %** | estimated profit ÷ estimated items revenue (net of refunds pro-rata) × 100, two decimals. `null` if the denominator is 0 | derived |
| **Realized profit** | see below | `orders.ProcurementRecord` |
| **Shipping charged** | `sum(Order.shipping_irr)` of paid orders: what customers were charged, **not** what carriers cost | `orders.Order` |
| **Actual shipping / customs cost** | `unavailable`: no model records carrier invoices or customs payments | — |
| **Open supplier obligations** | per currency: `sum(original_amount × quantity)` for proxy items paid with real money and not yet purchased. Source-price snapshot, so an estimate until bought | `orders.OrderItem` |
| **Purchases recorded** | per currency: `sum(actual_cost_amount)` of purchased procurement records in the range. Records marked purchased without an amount are counted as missing data, not zero | `orders.ProcurementRecord` |

Markup and margin are different: markup = profit ÷ cost, margin = profit ÷ price. This system reports **margin**.

## Estimated vs. realized profit

*Estimated profit* uses the cost the pricing engine assumed when the quote was made. It is `provisional` when any
contributing line itself used estimated costs (for example estimated customs). It is **never** called realized.

*Realized profit* requires actual procurement, shipping **and** customs costs. Only procurement actuals exist
(`ProcurementRecord.actual_cost_amount/currency`). Therefore:

* `unavailable` (amount `null`) when no paid order in the range has every line purchased with an actual cost;
* `provisional` otherwise: for fully costed orders, `kept share × (items revenue − actual procurement cost in IRR)`. It
  **excludes** shipping and customs actuals, so it overstates profit; the response lists `includes` and `missing_cost_types`;
* never `confirmed` while any required cost type is not recorded (`REQUIRED_ACTUAL_COSTS` vs `RECORDED_ACTUAL_COSTS`
  in `services/finance.py`). When a model for shipping or customs actuals is added, listing it there is the only change needed.

Foreign actual costs are converted with the Phase 6 resolver (`resolve_rate(currency, "IRR", "purchase", purchased_at)`),
once per currency per purchase day. A stale or missing rate means the order is **not** counted
(`orders_missing_purchase_day_rate`); nothing is guessed.

## Product profitability

Orders paid with real money in the range grouped by product: units, revenue (`line_price_irr`), quoted cost, estimated profit, margin.
Refunds are removed **only when tied to items** (`RefundItem`, completed refunds on real-money orders paid in the range): refunded
units, their price and their quoted cost are subtracted. Refunds not tied to items (for example shipping, goodwill) are not
allocated to products. Realized profit per product is `unavailable`.

## Avoiding double counting

* Per-order figures are scalar subqueries, so joining items, refunds and payments never multiplies rows.
* Grouped queries only join one-to-one links (item → quote item, item → variant → product, item → procurement).
* Orders are counted once whatever their number of lines or refunds (tested with multi-line orders and multiple refunds).

## Limits

* Estimated and provisional profit are computed by streaming per-order rows in Python (`iterator`, constant memory). Work
  grows with the number of paid orders in the range (default 30 days), not with total history.
* Order-level refunds mean pro-rata profit is an approximation when a refund is not proportional to the goods.
* Payments are per checkout, orders per fulfilment type; revenue is taken from orders, payment reports from payments.
* Provider payment amounts in foreign currencies are shown per charge currency, never converted or summed.
* The `live` comparison happens in the database. On SQL Server's default case-insensitive collation `LIVE` would also match in SQL, while Python-side checks stay exact. The application only ever writes lowercase `live`; this has not been verified on SQL Server (see the Phase 10 final report).
* Nothing here is an accounting statement. Tax, supplier payables and carrier invoices are not recorded.
