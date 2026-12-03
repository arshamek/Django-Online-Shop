from django.urls import path

from . import monitoring_views, views

urlpatterns = [
    path("staff/dashboard", views.DashboardView.as_view(), name="staff-dashboard"),
    path("staff/dashboard/financial", views.FinancialDashboardView.as_view(), name="staff-dashboard-financial"),
    path("staff/reports/revenue", views.RevenueReportView.as_view(), name="staff-report-revenue"),
    path("staff/reports/orders", views.OrdersReportView.as_view(), name="staff-report-orders"),
    path(
        "staff/reports/product-profitability",
        views.ProfitabilityReportView.as_view(),
        name="staff-report-profitability",
    ),
    path("staff/reports/currency-exposure", views.CurrencyExposureReportView.as_view(), name="staff-report-currency"),
    path("staff/reports/payments", views.PaymentsReportView.as_view(), name="staff-report-payments"),
    path("staff/reports/refunds", views.RefundsReportView.as_view(), name="staff-report-refunds"),
    path("staff/reports/shipping-costs", views.ShippingCostsReportView.as_view(), name="staff-report-shipping"),
    # Phase 10, Stage 6: system monitoring (needs accounts.monitoring_view)
    path("staff/monitoring", monitoring_views.MonitoringOverviewView.as_view(), name="staff-monitoring"),
    path(
        "staff/monitoring/<str:section>",
        monitoring_views.MonitoringSectionView.as_view(),
        name="staff-monitoring-section",
    ),
]
