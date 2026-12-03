"""Customer support notes: the only supported way to create or read them (permission checks + audit)."""

from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.common.exceptions import BusinessRuleViolation

from .models import SupportNote

VIEW_PERMISSION = "accounts.support_notes_view"
MANAGE_PERMISSION = "accounts.support_notes_manage"
MAX_BODY_LENGTH = 2000


def clean_body(body) -> str:
    text = (body or "").strip()
    if not text:
        raise BusinessRuleViolation("A note cannot be empty.", code="note_required")
    if len(text) > MAX_BODY_LENGTH:
        raise BusinessRuleViolation(f"A note can have at most {MAX_BODY_LENGTH} characters.", code="note_too_long")
    return text


def validate_target(customer, order) -> None:
    if customer.is_staff or customer.is_superuser:
        raise BusinessRuleViolation("Notes can only be attached to customer accounts.", code="not_a_customer")
    if order is not None and order.user_id != customer.pk:
        raise BusinessRuleViolation("That order does not belong to this customer.", code="order_customer_mismatch")


@transaction.atomic
def add_note(*, actor, customer, body, order=None, request=None, via: str = "api") -> SupportNote:
    """Create a note and its audit row in one transaction. The note text itself is never copied into the audit log."""
    if actor is None or not actor.has_perm(MANAGE_PERMISSION):
        raise PermissionDenied("You do not have permission to add support notes.", "permission_denied")
    text = clean_body(body)
    validate_target(customer, order)
    note = SupportNote.objects.create(
        customer=customer, order=order, body=text, author=actor, author_public_id=getattr(actor, "public_id", None)
    )
    audit.record(
        "support.note.created",
        request=request,
        actor=actor,
        target=note,
        customer=str(customer.public_id),
        order=order.code if order else "",
        length=len(text),
        via=via,
    )
    return note


def notes_for(actor, *, customer=None, order=None):
    """Notes `actor` may read (permission enforced here as well as in the views)."""
    if actor is None or not actor.has_perm(VIEW_PERMISSION):
        raise PermissionDenied("You do not have permission to read support notes.", "permission_denied")
    qs = SupportNote.objects.select_related("author", "customer", "order")
    if order is not None:
        return qs.filter(order=order)
    return qs.filter(customer=customer)
