"""Staff-only endpoints for internal support notes. There is deliberately no customer-facing route."""

from drf_spectacular.utils import OpenApiTypes, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin
from apps.audit import services as audit
from apps.common.api.pagination import StandardPagination
from apps.orders.models import Order

from . import services
from .models import SupportNote

TAG = ["staff-support"]


class NoteIn(serializers.Serializer):
    body = serializers.CharField(max_length=services.MAX_BODY_LENGTH, trim_whitespace=True)


def note_out(note: SupportNote) -> dict:
    author = note.author
    return {
        "id": str(note.public_id),
        "customer_id": str(note.customer.public_id),
        "order": note.order.code if note.order else None,
        "author_id": str(note.author_public_id) if note.author_public_id else None,
        "author_name": (f"{author.first_name} {author.last_name}".strip() if author else "") or None,
        "body": note.body,
        "created_at": note.created_at,
    }


class NotesBase(NoStoreMixin, APIView):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    parser_classes = [JSONParser]
    required_permissions = {"GET": services.VIEW_PERMISSION, "POST": services.MANAGE_PERMISSION}

    def resolve(self, ref) -> tuple[User, Order | None]:
        raise NotImplementedError

    @extend_schema(tags=TAG, responses=OpenApiTypes.OBJECT)
    def get(self, request, **kwargs):
        customer, order = self.resolve(next(iter(kwargs.values())))
        qs = services.notes_for(request.user, customer=customer, order=order)
        audit.record(  # reading internal notes is personal-data access: audited like viewing a customer
            "support.notes.viewed", request=request, target=order or customer, customer=str(customer.public_id)
        )
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response([note_out(n) for n in page])

    @extend_schema(tags=TAG, request=NoteIn, responses={201: OpenApiTypes.OBJECT})
    def post(self, request, **kwargs):
        data = NoteIn(data=request.data)
        data.is_valid(raise_exception=True)
        customer, order = self.resolve(next(iter(kwargs.values())))
        note = services.add_note(
            actor=request.user, customer=customer, order=order, body=data.validated_data["body"], request=request
        )
        return Response(note_out(note), status=201)


class CustomerNotesView(NotesBase):
    """Notes on a customer (all of them, including those attached to orders)."""

    def resolve(self, ref):
        customer = User.objects.filter(public_id=ref, is_staff=False, is_superuser=False).first()
        if customer is None:
            raise NotFound()
        return customer, None


class OrderNotesView(NotesBase):
    """Notes attached to one order (the order's customer is implied)."""

    def resolve(self, ref):
        order = Order.objects.select_related("user").filter(public_id=ref).first()
        if order is None or order.user.is_staff:
            raise NotFound()
        return order.user, order
