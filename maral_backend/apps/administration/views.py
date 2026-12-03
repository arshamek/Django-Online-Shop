"""
Staff API: dashboard and financial reports (`/api/v1/staff/dashboard...`, `/api/v1/staff/reports/...`).

Permissions are separate on purpose:
  dashboard_view          operational dashboard (counts, no money)
  dashboard_finance_view  financial block of the dashboard
  reports_view            every report (they all contain money)
Every handler is read-only and only reads the database.
"""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin
from apps.common.api.pagination import StandardPagination

from .money import CURRENCY
from .periods import parse_range
from .services import dashboard, finance, reports

TAG = ["staff-administration"]
RANGE_PARAMS = [
    OpenApiParameter(
        "date_from", OpenApiTypes.DATE, description="Inclusive, YYYY-MM-DD. Default: 29 days before date_to."
    ),
    OpenApiParameter(
        "date_to", OpenApiTypes.DATE, description="Inclusive, YYYY-MM-DD. Default: today. Maximum range 366 days."
    ),
]


class AdminReadView(NoStoreMixin, APIView):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    http_method_names = ["get", "head", "options"]


def _envelope(report: str, rng, body: dict) -> dict:
    return {"report": report, "currency": CURRENCY, "range": rng.as_dict(), "generated_at": timezone.now(), **body}


class DashboardView(AdminReadView):
    required_permissions = {"GET": "accounts.dashboard_view"}

    @extend_schema(tags=TAG, parameters=RANGE_PARAMS, responses=OpenApiTypes.OBJECT, operation_id="staff_dashboard")
    def get(self, request):
        """Operational dashboard: order counts, imports, translations, currency freshness, payment / shipping states,
        failed background jobs, purchase inquiries, AI usage. Counts only; no monetary values."""
        return Response(dashboard.operational(parse_range(request.query_params)))


class FinancialDashboardView(AdminReadView):
    required_permissions = {"GET": "accounts.dashboard_finance_view"}

    @extend_schema(
        tags=TAG, parameters=RANGE_PARAMS, responses=OpenApiTypes.OBJECT, operation_id="staff_dashboard_financial"
    )
    def get(self, request):
        """Revenue, refunds, estimated profit, realized profit (provisional / unavailable), outstanding payments. IRR."""
        return Response(dashboard.financial(parse_range(request.query_params)))


class ReportView(AdminReadView):
    required_permissions = {"GET": "accounts.reports_view"}


class RevenueReportView(ReportView):
    @extend_schema(
        tags=TAG,
        parameters=[
            *RANGE_PARAMS,
            OpenApiParameter("granularity", str, enum=["day", "month"]),
            OpenApiParameter("order_type", str),
        ],
        responses=OpenApiTypes.OBJECT,
        operation_id="staff_report_revenue",
    )
    def get(self, request):
        """Gross revenue, completed refunds and net revenue per day or month, plus outstanding (uncollected) money."""
        rng = parse_range(request.query_params)
        return Response(
            _envelope("revenue", rng, reports.revenue_report(rng, request.query_params) | {"report": "revenue"})
        )


class PaginatedReport(ReportView):
    def paginate(self, request, queryset, rows, rng, name, summary):
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request)
        response = paginator.get_paginated_response(rows(page))
        response.data = {**_envelope(name, rng, {"summary": summary}), **response.data}
        return response


class OrdersReportView(PaginatedReport):
    @extend_schema(
        tags=TAG,
        parameters=[
            *RANGE_PARAMS,
            OpenApiParameter("status", str),
            OpenApiParameter("order_type", str),
            OpenApiParameter("paid", bool),
            OpenApiParameter("q", str, description="Order code contains."),
            OpenApiParameter("page", int),
            OpenApiParameter("page_size", int),
        ],
        responses=OpenApiTypes.OBJECT,
        operation_id="staff_report_orders",
    )
    def get(self, request):
        """Orders placed in the range (paginated) with refunds and net collected per order; summary over the whole filter."""
        rng = parse_range(request.query_params)
        qs = reports.orders_queryset(rng, request.query_params)
        return self.paginate(
            request,
            reports.orders_page_queryset(qs),
            lambda page: [reports.order_row(o) for o in page],
            rng,
            "orders",
            reports.orders_summary(qs),
        )


class ProfitabilityReportView(PaginatedReport):
    @extend_schema(
        tags=TAG,
        parameters=[
            *RANGE_PARAMS,
            OpenApiParameter("order_type", str),
            OpenApiParameter("source", str),
            OpenApiParameter(
                "ordering", str, description="revenue | profit | units, prefix - for descending (default -profit)."
            ),
            OpenApiParameter("page", int),
            OpenApiParameter("page_size", int),
        ],
        responses=OpenApiTypes.OBJECT,
        operation_id="staff_report_profitability",
    )
    def get(self, request):
        """Per product: units, revenue, quoted cost and ESTIMATED profit for orders paid in the range. Realized: unavailable."""
        rng = parse_range(request.query_params)
        qs = reports.profitability_queryset(rng, request.query_params)
        summary = {
            "basis": "Orders paid in the range. Cost is the quote-time internal cost snapshot (estimated), not actual cost.",
            "profit": finance.profit_summary(rng, request.query_params.get("order_type") or None),
        }
        return self.paginate(
            request, qs, lambda page: reports.profitability_rows(list(page), rng), rng, "product_profitability", summary
        )


class CurrencyExposureReportView(ReportView):
    @extend_schema(
        tags=TAG, parameters=RANGE_PARAMS, responses=OpenApiTypes.OBJECT, operation_id="staff_report_currency_exposure"
    )
    def get(self, request):
        """Per-currency open supplier obligations, recorded purchases and captured payments. Currencies are never summed."""
        rng = parse_range(request.query_params)
        return Response(_envelope("currency_exposure", rng, reports.currency_exposure_report(rng)))


class PaymentsReportView(ReportView):
    @extend_schema(
        tags=TAG, parameters=RANGE_PARAMS, responses=OpenApiTypes.OBJECT, operation_id="staff_report_payments"
    )
    def get(self, request):
        """Payments created in the range grouped by provider, mode, status and charge currency (sandbox/mock flagged)."""
        rng = parse_range(request.query_params)
        return Response(_envelope("payments", rng, reports.payments_report(rng)))


class RefundsReportView(PaginatedReport):
    @extend_schema(
        tags=TAG,
        parameters=[
            *RANGE_PARAMS,
            OpenApiParameter("status", str),
            OpenApiParameter("kind", str),
            OpenApiParameter("page", int),
            OpenApiParameter("page_size", int),
        ],
        responses=OpenApiTypes.OBJECT,
        operation_id="staff_report_refunds",
    )
    def get(self, request):
        """Refunds requested in the range (paginated) with a summary of completed and outstanding refunds."""
        rng = parse_range(request.query_params)
        qs = reports.refunds_queryset(rng, request.query_params)
        return self.paginate(
            request,
            qs,
            lambda page: [reports.refund_row(r) for r in page],
            rng,
            "refunds",
            reports.refunds_summary(rng, qs),
        )


class ShippingCostsReportView(ReportView):
    @extend_schema(
        tags=TAG, parameters=RANGE_PARAMS, responses=OpenApiTypes.OBJECT, operation_id="staff_report_shipping_costs"
    )
    def get(self, request):
        """Shipping charged to customers by method; actual carrier / customs cost is reported as unavailable."""
        rng = parse_range(request.query_params)
        return Response(_envelope("shipping_costs", rng, reports.shipping_report(rng)))
