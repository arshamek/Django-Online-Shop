"""
Staff account management API (`/api/v1/staff/users...`, `/api/v1/staff/roles`). Phase 10, Stage 6.

* Reading (list, detail, role matrix) needs `accounts.staff_users_view` (Super Admin by default; grantable read-only).
* Changing anything (deactivate, reactivate, unlock, revoke sessions, set roles) is Super Admin only and cannot be
  delegated: the services re-check it, so the view class is not the only gate.
Customers are not served here: they stay on `/staff/customers`.
"""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit import services as audit

from .. import serializers as s
from ..models import User
from ..permissions import HasStaffPermission, IsStaff, IsSuperAdmin
from ..services import staff_accounts as service
from .base import NoStoreMixin

TAG = ["staff-users"]
READ_PERMS = [IsAuthenticated, IsStaff, HasStaffPermission]
WRITE_PERMS = [IsAuthenticated, IsStaff, IsSuperAdmin]
FILTERS = [
    OpenApiParameter("q", str, description="Email, phone, first or last name."),
    OpenApiParameter("status", str, enum=["active", "suspended", "deactivated"]),
    OpenApiParameter("role", str, description="A role name; `Super Admin` matches superusers."),
    OpenApiParameter("account_type", str, enum=["staff", "super_admin"]),
    OpenApiParameter("locked", bool, description="Only accounts locked out by failed logins right now."),
]


class StaffUserMixin:
    def get_staff_user(self, public_id) -> User:
        user = service.staff_queryset().filter(public_id=public_id).first()
        if user is None:
            raise NotFound()  # customers and unknown ids look the same
        return user


class StaffUserListView(NoStoreMixin, generics.ListAPIView):
    permission_classes = READ_PERMS
    required_permissions = {"GET": "accounts.staff_users_view"}
    serializer_class = s.StaffUserSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return User.objects.none()
        return service.filter_staff(service.staff_queryset(), self.request.query_params).distinct()

    @extend_schema(tags=TAG, operation_id="staff_users_list", parameters=FILTERS)
    def get(self, request, *args, **kwargs):
        """Staff accounts only (never customers). Needs `accounts.staff_users_view`."""
        return super().get(request, *args, **kwargs)


class StaffUserDetailView(StaffUserMixin, NoStoreMixin, APIView):
    permission_classes = READ_PERMS
    required_permissions = {"GET": "accounts.staff_users_view"}

    @extend_schema(tags=TAG, operation_id="staff_users_retrieve", responses=s.StaffUserDetailSerializer)
    def get(self, request, id):
        """One staff account. Viewing is audited."""
        user = self.get_staff_user(id)
        audit.record("staff.user.viewed", request=request._request, target=user)
        return Response(s.StaffUserDetailSerializer(user).data)


class _StaffUserAction(StaffUserMixin, NoStoreMixin, APIView):
    permission_classes = WRITE_PERMS

    def respond(self, user: User) -> Response:
        return Response(s.StaffUserDetailSerializer(self.get_staff_user(user.public_id)).data)


class StaffUserDeactivateView(_StaffUserAction):
    @extend_schema(
        tags=TAG,
        operation_id="staff_users_deactivate",
        request=s.StaffDeactivateSerializer,
        responses=s.StaffUserDetailSerializer,
    )
    def post(self, request, id):
        """Deactivate (or suspend) a staff account and end its sessions. Not allowed on yourself or the last Super Admin."""
        data = s.StaffDeactivateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = service.deactivate(
            request._request,
            request.user,
            self.get_staff_user(id),
            data.validated_data["reason"],
            status=data.validated_data["status"],
        )
        return self.respond(user)


class StaffUserReactivateView(_StaffUserAction):
    @extend_schema(tags=TAG, operation_id="staff_users_reactivate", request=None, responses=s.StaffUserDetailSerializer)
    def post(self, request, id):
        user = service.reactivate(request._request, request.user, self.get_staff_user(id))
        return self.respond(user)


class StaffUserUnlockView(_StaffUserAction):
    @extend_schema(tags=TAG, operation_id="staff_users_unlock", request=None, responses=s.StaffUserDetailSerializer)
    def post(self, request, id):
        """Clear the failed-login lockout of a staff account."""
        user = service.unlock(request._request, request.user, self.get_staff_user(id))
        return self.respond(user)


class StaffUserRevokeSessionsView(_StaffUserAction):
    @extend_schema(
        tags=TAG,
        operation_id="staff_users_revoke_sessions",
        request=None,
        responses={204: OpenApiResponse(description="All sessions revoked.")},
    )
    def post(self, request, id):
        service.revoke_sessions(request._request, request.user, self.get_staff_user(id))
        return Response(status=status.HTTP_204_NO_CONTENT)


class StaffUserRolesView(_StaffUserAction):
    @extend_schema(
        tags=TAG,
        operation_id="staff_users_set_roles",
        request=s.StaffRolesSerializer,
        responses=s.StaffUserDetailSerializer,
    )
    def put(self, request, id):
        """
        Replace the account's defined roles. Only Product Manager, Import Manager, Finance Manager, Order Manager and
        Customer Support are assignable; `Super Admin`, unknown names and ad-hoc groups are refused. Only staff accounts
        can receive roles, never customers. Audited with before / after.
        """
        data = s.StaffRolesSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = service.set_roles(request._request, request.user, self.get_staff_user(id), data.validated_data["roles"])
        return self.respond(user)


class StaffRoleMatrixView(NoStoreMixin, APIView):
    permission_classes = READ_PERMS
    required_permissions = {"GET": "accounts.staff_users_view"}

    @extend_schema(tags=TAG, operation_id="staff_roles_matrix", responses=OpenApiResponse(description="Role matrix."))
    def get(self, request):
        """Roles x permissions as defined in code, with active member counts and a database drift check."""
        return Response(service.role_matrix())
