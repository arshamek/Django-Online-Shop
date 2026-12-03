# Administration (Phase 10)

Status: **Phase 10 is complete (Stage 7 delivered).** Stages 2-7 are documented here.

| Document | Content |
|---|---|
| [PHASE10_FINAL_REPORT.md](PHASE10_FINAL_REPORT.md) | Final report: integration reality, tested environments, financial corrections, security review, known limitations, completion checklist, run instructions |
| [DASHBOARD_METRICS.md](DASHBOARD_METRICS.md) | Every dashboard metric, its data source and exact rule |
| [FINANCIAL_DEFINITIONS.md](FINANCIAL_DEFINITIONS.md) | The real-money rule, revenue, refunds, gross margin, estimated and realized profit, outstanding, exposure: formulas and limits |
| [DASHBOARD_API_AND_PERMISSIONS.md](DASHBOARD_API_AND_PERMISSIONS.md) | Dashboard and report endpoints, parameters, response shape, permissions, Django Admin pages |
| [PRODUCT_IMPORT_TRANSLATION.md](PRODUCT_IMPORT_TRANSLATION.md) | Product management, Import Center, Translation Center, auto-publish policy |
| [CURRENCY_PRICING_ORDERS.md](CURRENCY_PRICING_ORDERS.md) | Currencies, exchange rates, pricing, orders, payments/refunds and shipments: APIs, permissions, financial rules, limits |
| [USERS_ROLES_MONITORING_SECURITY.md](USERS_ROLES_MONITORING_SECURITY.md) | Staff management, role / permission matrix, monitoring status meanings and limits, audit access and retention |

Code: `maral_backend/apps/administration/` (`services/` = all calculations, `views.py` = API, `admin_views.py` = Django Admin
pages). The API and the Django Admin pages call the same service functions; there is no second calculation.
