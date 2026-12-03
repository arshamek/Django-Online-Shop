# Dashboard and reports: API, permissions, Django Admin

Base path: `/api/v1/staff/`. All endpoints are `GET`, read-only, staff-only, `Cache-Control: no-store`, documented in the
OpenAPI schema under the tag `staff-administration`.

## Permissions

| Permission | Grants | Default roles |
|---|---|---|
| `accounts.dashboard_view` | operational dashboard (counts, no money) | Product, Import, Finance, Order Manager, Super Admin |
| `accounts.dashboard_finance_view` | financial dashboard block | Finance Manager, Super Admin |
| `accounts.reports_view` | every report (they contain money) | Finance Manager, Super Admin |

The permissions are independent and enforced on the server for every endpoint: general dashboard access does not reveal
any monetary figure, and holding `dashboard_finance_view` does not open the operational dashboard or the reports.
Customer Support and customers have none of them. Unauthenticated requests are refused. Super Admin passes every check.

## Common parameters

* `date_from`, `date_to`: `YYYY-MM-DD`, inclusive. Default: the last 30 days including today. Maximum 366 days.
  Invalid or reversed ranges return `400`.
* Paginated reports: `page`, `page_size` (existing `StandardPagination`).

## Endpoints

| Endpoint | Permission | Notes |
|---|---|---|
| `GET /staff/dashboard` | `dashboard_view` | Operational dashboard |
| `GET /staff/dashboard/financial` | `dashboard_finance_view` | `revenue`, `profit`, `outstanding` |
| `GET /staff/reports/revenue` | `reports_view` | `granularity` = day or month, `order_type`; `summary` + `series` |
| `GET /staff/reports/orders` | `reports_view` | Paginated. Filters `status`, `order_type`, `paid` = true or false, `q` (order code). `summary` covers the whole filter |
| `GET /staff/reports/product-profitability` | `reports_view` | Paginated by product. `order_type`, `source`, `ordering` = revenue, profit or units (prefix `-` for descending) |
| `GET /staff/reports/currency-exposure` | `reports_view` | Per currency, never summed |
| `GET /staff/reports/payments` | `reports_view` | Grouped by provider, mode, status, charge currency |
| `GET /staff/reports/refunds` | `reports_view` | Paginated. Filters `status`, `kind`. `summary` with completed and outstanding |
| `GET /staff/reports/shipping-costs` | `reports_view` | Shipping charged; actual cost `unavailable` |

## Response shape

```json
{
  "report": "orders",
  "currency": "IRR",
  "range": {"from": "2026-10-30", "to": "2026-11-28", "timezone": "UTC"},
  "generated_at": "2026-11-28T10:00:00Z",
  "summary": { "...": "..." },
  "count": 3, "page": 1, "page_size": 25, "next": null, "previous": null,
  "results": [ ... ]
}
```

Money metrics look like `{"amount_irr": "123000", "status": "estimated", "note": "..."}`. Unavailable metrics have
`"amount_irr": null` and `"status": "unavailable"`. Quantities (units, counts) are integers; every `*_irr` value is a string.

## Django Admin

Added to the existing admin site (nothing replaced):

* `/<ADMIN_URL>/administration/dashboard/`: the operational blocks for holders of `dashboard_view`, plus the financial
  blocks for holders of `dashboard_finance_view`.
* `/<ADMIN_URL>/administration/reports/<name>/` with `name` in `revenue, orders, product-profitability, currency-exposure,
  payments, refunds, shipping-costs` (needs `reports_view`). Date range and filters via the form, 50 rows per page.
* An "Administration" section on the admin index lists only the entries the user may open.

The pages call the same functions in `apps/administration/services/` as the API; amounts are rendered exactly as returned.

## Not in this stage

Audit logging of report views, CSV export, caching, background pre-computation and provider monitoring (Stage 6).
SQL Server has not been tested: date truncation (`TruncDate`, `TruncMonth`), conditional aggregates and scalar subqueries
are standard Django ORM but unverified on that backend.
