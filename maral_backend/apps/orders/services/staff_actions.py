"""
Staff order actions. ONE entry point for moving an order, used by the staff API and by Django Admin, so the rules
cannot differ between them. It does not add a second state machine: which moves exist is decided only by
`apps.orders.state` (via `transitions.transition`). This module adds the *staff-process* rules on top:

* refund statuses are reached only through the refund workflow, PAID only through a verified payment;
* a written reason is mandatory for cancellation;
* irreversible moves need an explicit `confirm`;
* the audit entry records the previous status, the new status, the reason and whether it was confirmed.
"""

from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.common.exceptions import BusinessRuleViolation

from .. import labels, state
from ..models import ActorType, Order
from ..state import OrderStatus
from . import transitions

PERMISSION = "accounts.orders_manage"
REFUND_ONLY = frozenset({OrderStatus.REFUND_PENDING, OrderStatus.PARTIALLY_REFUNDED, OrderStatus.REFUNDED})
# No way back in the state machine (or real money / goods are committed): staff must confirm explicitly.
IRREVERSIBLE = frozenset({OrderStatus.CANCELLED, OrderStatus.PURCHASED, OrderStatus.SHIPPED, OrderStatus.DELIVERED})
REASON_REQUIRED = frozenset({OrderStatus.CANCELLED})
CONSEQUENCE = {
    OrderStatus.CANCELLED: "Cancelling cannot be undone. Stock is released and a paid order opens a refund.",
    OrderStatus.PURCHASED: "Marks the item as bought from the source marketplace; this cannot be undone.",
    OrderStatus.SHIPPED: "Marks the order as handed to the carrier; this cannot be undone.",
    OrderStatus.DELIVERED: "Marks the order as delivered; afterwards only a refund can follow.",
}


def options(order: Order) -> list[dict]:
    """Moves staff may make now, each with its rules, so a client never has to guess them."""
    return [
        {
            "to_status": target,
            "label": labels.label(target, "en"),
            "reason_required": target in REASON_REQUIRED,
            "confirmation_required": target in IRREVERSIBLE,
            "consequence": CONSEQUENCE.get(target),
            "via": "refund_workflow" if target in REFUND_ONLY else "payment_flow" if target == OrderStatus.PAID else "transition",
        }
        for target in transitions.next_options(order)
    ]


def staff_transition(
    order: Order,
    to_status: str,
    *,
    actor,
    request=None,
    reason: str = "",
    confirm: bool = False,
    metadata: dict | None = None,
) -> Order:
    """Move `order` to `to_status` as staff. Run inside a transaction. Raises with an actionable message when refused."""
    if actor is None or not actor.has_perm(PERMISSION):
        raise PermissionDenied("You do not have permission to change orders.", "permission_denied")
    if to_status in REFUND_ONLY:
        raise BusinessRuleViolation("Use the refund workflow for refund statuses.", code="use_refund_workflow")
    if to_status == OrderStatus.PAID:
        raise BusinessRuleViolation("An order becomes PAID only through a verified payment.", code="use_payment_flow")
    previous = order.status
    reason = (reason or "").strip()
    valid_move = state.can_transition(order.order_type, previous, to_status)
    if valid_move and to_status in REASON_REQUIRED and not reason:
        raise BusinessRuleViolation(f"A reason is required to move an order to {to_status}.", code="reason_required")
    # The move runs in a savepoint: the state machine's own requirements (e.g. the source order number for PURCHASED)
    # are reported first, and a missing confirmation rolls the whole move back instead of duplicating those rules here.
    with transaction.atomic():
        updated = transitions.transition(
            order, to_status, actor_type=ActorType.STAFF, actor=actor, reason=reason, metadata=metadata
        )
        if to_status in IRREVERSIBLE and not confirm:
            raise BusinessRuleViolation(
                f"Confirmation required: {CONSEQUENCE[to_status]} Repeat the request with confirm=true.",
                code="confirmation_required",
            )
    audit.record(
        "order.status_changed",
        request=request,
        actor=actor,
        target=updated,
        from_status=previous,
        to_status=to_status,
        reason=reason[:300],
        confirmed=bool(confirm),
        **{k: v for k, v in (metadata or {}).items() if k in ("source_order_ref", "tracking_carrier", "tracking_number")},
    )
    return updated
