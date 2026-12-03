"""
Staff monitoring API (`/api/v1/staff/monitoring...`). Needs `accounts.monitoring_view`, which no role holds by default
(Super Admin only until someone is explicitly granted it). Read-only; no provider is contacted
(see `services/monitoring.py` for exactly what is probed and what is not).
"""

from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin

from .services import monitoring

TAG = ["staff-monitoring"]
PROBE = OpenApiParameter(
    "probe_workers",
    OpenApiTypes.BOOL,
    description="Also ping Celery workers (1 second timeout). Off by default: it is the only check that waits on workers.",
)


def _flag(request, name: str) -> bool:
    return str(request.query_params.get(name, "")).lower() in {"1", "true", "yes"}


class _MonitoringView(NoStoreMixin):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    required_permissions = {"GET": "accounts.monitoring_view"}
    http_method_names = ["get", "head", "options"]


class MonitoringOverviewView(_MonitoringView, APIView):
    @extend_schema(
        tags=TAG, operation_id="staff_monitoring_overview", parameters=[PROBE], responses=OpenApiTypes.OBJECT
    )
    def get(self, request):
        """
        Health and readiness, Celery, failed / pending jobs, import and translation processing, provider status and
        recent errors. Every entry states its `status` and the `evidence` behind it; nothing is reported healthy that
        was not actually checked.
        """
        return Response(monitoring.overview(probe_workers=_flag(request, "probe_workers")))


class MonitoringSectionView(_MonitoringView, APIView):
    @extend_schema(
        tags=TAG,
        operation_id="staff_monitoring_section",
        parameters=[
            OpenApiParameter("section", str, OpenApiParameter.PATH, enum=list(monitoring.SECTIONS)),
            PROBE,
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request, section):
        """One section of the overview: health | celery | jobs | pipelines | providers | events."""
        if section not in monitoring.SECTIONS:
            raise Http404
        return Response(monitoring.section(section, probe_workers=_flag(request, "probe_workers")))
