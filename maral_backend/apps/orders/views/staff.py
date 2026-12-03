"""Staff order management. Every change goes through the state machine / refund services and is audited."""

from contextlib import nullcontext

from django.db import transaction
from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin
from apps.administration.services import order_money
from apps.audit import services as audit
from apps.common.api.pagination import StandardPagination
from apps.common.exceptions import BusinessRuleViolation, InvalidFilter
from apps.inventory.models import InventoryItem
from apps.inventory.services import stock
from apps.payments.models import PaymentRefund

from ..models import Order, Refund, RefundStatus
from ..services import refunds, staff_actions, staff_queries
from ..state import OrderStatus

TAG = ["staff"]


class StaffBase(NoStoreMixin, APIView):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    parser_classes = [JSONParser]
    required_permissions = {
        "GET": "accounts.orders_view",
        "POST": "accounts.orders_manage",
    }


class RefundStaffBase(StaffBase):
    required_permissions = {"GET": "accounts.orders_view", "POST": "accounts.refunds_manage"}


def _order(ref) -> Order:
    order = Order.objects.select_related("user", "checkout").filter(public_id=ref).first()
    if order is None:
        raise NotFound()
    return order


class StaffOrdersView(StaffBase):
    @extend_schema(
        tags=TAG,
        summary=(
            "List orders (search: code, customer name/phone/email, tracking number, payment reference, SKU, source "
            "order ref; filter: status, order_type, payment_status=captured|pending|failed|none, "
            "shipping_status, currency, customer, date_from/date_to, paid_from/paid_to; "
            "ordering=placed_at|total_irr|code|status)"
        ),
        responses={200: dict},
    )
    def get(self, request):
        paginator = StandardPagination()
        page = paginator.paginate_queryset(staff_queries.order_queryset(request.query_params, request.user), request)
        return paginator.get_paginated_response([staff_queries.list_row(o) for o in page])


class StaffOrderView(StaffBase):
    @extend_schema(
        tags=TAG,
        summary="Order detail: items with price snapshots, money classification, shipping, history (staff)",
        responses={200: dict},
    )
    def get(self, request, order_id):
        order = Order.objects.select_related("user", "checkout").filter(public_id=order_id).first()
        if order is None:
            raise NotFound()
        return Response(staff_queries.detail(order, request.user))


class TransitionIn(serializers.Serializer):
    to_status = serializers.ChoiceField(choices=OrderStatus.choices)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    source_order_ref = serializers.CharField(max_length=120, required=False, allow_blank=True)
    tracking_carrier = serializers.CharField(max_length=60, required=False, allow_blank=True)
    tracking_number = serializers.CharField(max_length=80, required=False, allow_blank=True)
    confirm = serializers.BooleanField(required=False, default=False)


class StaffTransitionView(StaffBase):
    @extend_schema(
        tags=TAG,
        summary=(
            "Move an order along the state machine. Cancellation needs a reason; cancel/purchase/ship/deliver need "
            "confirm=true. Invalid moves are refused."
        ),
        request=TransitionIn,
        responses={200: dict},
    )
    @audit.atomic_action
    def post(self, request, order_id):
        data = TransitionIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        meta = {k: v[k] for k in ("source_order_ref", "tracking_carrier", "tracking_number") if k in v}
        order = staff_actions.staff_transition(
            _order(order_id),
            v["to_status"],
            actor=request.user,
            request=request,
            reason=v["reason"],
            confirm=v["confirm"],
            metadata=meta,
        )
        return Response(staff_queries.detail(Order.objects.select_related("user", "checkout").get(pk=order.pk), request.user))


class RefundIn(serializers.Serializer):
    amount_irr = serializers.DecimalField(max_digits=18, decimal_places=0, min_value=1)
    reason = serializers.CharField(max_length=500)


class StaffOrderRefundView(RefundStaffBase):
    @extend_schema(tags=TAG, summary="Open a refund for an order (cancelled / delivered / partly refunded)", request=RefundIn, responses={201: dict})
    @audit.atomic_action
    def post(self, request, order_id):
        data = RefundIn(data=request.data)
        data.is_valid(raise_exception=True)
        refund = refunds.staff_refund(_order(order_id), request.user, data.validated_data["amount_irr"], data.validated_data["reason"])
        audit.record("refund.opened", request=request, target=refund.order, amount_irr=str(refund.amount_irr))
        return Response(_refund_out(refund), status=201)


def _refund_out(r: Refund) -> dict:
    return {
        "id": str(r.public_id),
        "order": r.order.code,
        "kind": r.kind,
        "status": r.status,
        "amount_irr": str(r.amount_irr),
        "currency": "IRR",
        "reason": r.reason,
        "resume_status": r.resume_status,
        "counts_as_refunded": r.status == RefundStatus.COMPLETED,
        "created_at": r.created_at,
        "completed_at": r.completed_at,
    }


class StaffRefundsView(RefundStaffBase):
    @extend_schema(
        tags=TAG,
        summary="List refunds (filter: status, kind, order, date_from, date_to; search: order code, reference)",
        responses={200: dict},
    )
    def get(self, request):
        p = request.query_params
        qs = Refund.objects.select_related("order")
        if p.get("status"):
            if p["status"] not in RefundStatus.values:
                raise InvalidFilter(f"status must be one of {', '.join(RefundStatus.values)}.")
            qs = qs.filter(status=p["status"])
        if p.get("kind"):
            qs = qs.filter(kind=p["kind"])
        if p.get("order"):
            qs = qs.filter(order__code=p["order"])
        for field, lookup in (("date_from", "created_at__gte"), ("date_to", "created_at__lte")):
            if p.get(field):
                parsed = staff_queries.parse_datetime(p[field])
                if parsed is None:
                    raise InvalidFilter(f"Invalid {field} timestamp.")
                qs = qs.filter(**{lookup: parsed})
        if p.get("search"):
            term = p["search"].strip()
            match = Q(order__code__icontains=term)
            if request.user.has_perm("accounts.payments_view"):  # a hit on a provider reference would disclose it
                match |= Q(provider_ref=term)
            qs = qs.filter(match)
        paginator = StandardPagination()
        return paginator.get_paginated_response([_refund_out(r) for r in paginator.paginate_queryset(qs.order_by("-created_at", "-id"), request)])


class StaffRefundView(RefundStaffBase):
    @extend_schema(tags=TAG, summary="One refund; provider refund attempts need payments_view", responses={200: dict})
    def get(self, request, refund_id):
        refund = _refund(refund_id)
        out = _refund_out(refund) | {
            "decision_note": refund.decision_note,
            "decided_at": refund.decided_at,
            "locally_recorded_status": refund.status,
            "note": "`status` is the local workflow state. Provider confirmation is shown per provider refund below.",
        }
        if request.user.has_perm("accounts.payments_view"):  # provider references and attempts: payment viewers only
            out["provider_ref"] = refund.provider_ref
            out["provider_refunds"] = [
                order_money.payment_refund_out(pr)
                for pr in PaymentRefund.objects.filter(order_refund=refund).order_by("created_at", "id")
            ]
        return Response(out)


class NoteIn(serializers.Serializer):
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    provider_ref = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


def _refund(ref) -> Refund:
    r = Refund.objects.select_related("order").filter(public_id=ref).first()
    if r is None:
        raise NotFound()
    return r


class StaffRefundActionView(RefundStaffBase):
    action = ""

    @extend_schema(tags=TAG, summary="Approve / reject / complete / execute a refund", request=NoteIn, responses={200: dict})
    def post(self, request, refund_id):
        data = NoteIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        refund = _refund(refund_id)
        # `execute` talks to the payment provider: no external call inside a DB transaction. The other
        # actions change refund state and the audit row atomically.
        with nullcontext() if self.action == "execute" else transaction.atomic():
            if self.action == "approve":
                refund = refunds.approve(refund, request.user, v["note"])
            elif self.action == "reject":
                refund = refunds.reject(refund, request.user, v["note"])
            elif self.action == "complete":
                refund = refunds.complete(refund, request.user, v["provider_ref"])
            elif self.action == "execute":
                refund = refunds.execute_with_provider(refund, request.user)
            audit.record(f"refund.{self.action}", request=request, target=refund.order, refund=str(refund.public_id))
        return Response(_refund_out(refund))


# --------------------------------------------------------------------------------------------- inventory
class InventoryStaffBase(StaffBase):
    required_permissions = {"GET": "accounts.catalog_manage", "POST": "accounts.catalog_manage"}


class StockIn(serializers.Serializer):
    variant_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, required=False)
    new_on_hand = serializers.IntegerField(min_value=0, required=False)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


def _variant(public_id):
    from apps.catalog.models import ProductVariant

    v = ProductVariant.objects.filter(public_id=public_id).first()
    if v is None:
        raise NotFound()
    return v


class StaffStockReceiveView(InventoryStaffBase):
    @extend_schema(tags=TAG, summary="Receive stock for a variant", request=StockIn, responses={200: dict})
    @audit.atomic_action
    def post(self, request, version=None):
        data = StockIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        if "quantity" not in v:
            raise BusinessRuleViolation("quantity is required.", code="invalid_quantity")
        item = stock.receive(_variant(v["variant_id"]), v["quantity"], reason=v["reason"] or "receipt", actor=request.user)
        audit.record("inventory.received", request=request, target=("variant", v["variant_id"]), quantity=v["quantity"])
        return Response({"on_hand": item.on_hand, "reserved": item.reserved, "sellable": item.sellable})


class StaffStockAdjustView(InventoryStaffBase):
    @extend_schema(tags=TAG, summary="Set on-hand stock after a count (reason required)", request=StockIn, responses={200: dict})
    @audit.atomic_action
    def post(self, request, version=None):
        data = StockIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        if "new_on_hand" not in v:
            raise BusinessRuleViolation("new_on_hand is required.", code="invalid_quantity")
        variant = _variant(v["variant_id"])
        item = InventoryItem.objects.filter(variant=variant).order_by("id").first()
        if item is None:
            raise BusinessRuleViolation("This variant has no stock record yet; receive stock first.", code="no_inventory_item")
        item = stock.adjust(item, v["new_on_hand"], reason=v["reason"], actor=request.user)
        audit.record("inventory.adjusted", request=request, target=("variant", v["variant_id"]), new_on_hand=v["new_on_hand"])
        return Response({"on_hand": item.on_hand, "reserved": item.reserved, "sellable": item.sellable})
