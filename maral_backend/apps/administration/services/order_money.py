"""
How staff screens classify an order's money. One definition, used by the order API, the payment API and Django Admin.

Rules (they come from the Stage 5 brief and the existing payment model):

* An ORDER TOTAL is what the customer was billed. It is never "collected revenue".
* A PAYMENT RECORD is a local row. It counts as provider-confirmed only when its status is `captured` AND it carries
  `verified_at` (set only by a signature-verified callback or a server-side verification, see `payments.services.capture`).
  Anything else is "local record only".
* VERIFICATION IS NOT REAL MONEY. Verification only says the provider (or its sandbox) reported the transaction. Whether the
  money is real depends on the provider mode: ONLY `live` is real money. `sandbox`, a mock provider, or any blank / unknown
  mode is a test transaction: it may be "provider-confirmed as a test", but it is never counted as collected money, never as
  revenue, and never makes an order's profit available. This is fail-safe: an unrecognised mode is treated as not real.
* A checkout can create several orders and is paid by ONE payment. Payments therefore belong to the checkout, not to an
  order: they are shown at checkout level and are never added to a per-order figure.
* Several attempts for one checkout are NOT summed. Cash collected = sum of captured amounts (normally exactly one);
  more than one captured payment is flagged `duplicate_capture_suspected` for staff to investigate, not hidden.
* Refunds are subtracted only when `completed` (order refunds) / `succeeded` or `manual` (provider refunds).
* Outstanding = the order total while it is still waiting for payment; otherwise 0 (never guessed for cancelled orders).
* Missing actual costs are `unavailable`, never 0 (see `finance.order_profit`).

Everything is IRR `Decimal`, serialised as strings. Nothing here calls a payment provider.
"""

from django.db.models import Exists, OuterRef, Q

from apps.orders.models import OPEN_REFUND, Order, Refund, RefundStatus
from apps.orders.state import OrderStatus
from apps.payments.models import Payment, PaymentRefund, PaymentRefundStatus, PaymentStatus, ProviderMode

from ..money import CONFIRMED, ESTIMATED, PROVISIONAL, UNAVAILABLE, ZERO, dec, metric, text

REAL_MODE = ProviderMode.LIVE  # the only mode in which money actually moves

# THE rule (Phase 10 Stage 7). A payment is REAL COLLECTED MONEY only when ALL THREE hold:
#   1. status == captured
#   2. verified_at is not null  (signature-verified callback or server-side verification)
#   3. provider_mode is exactly "live"  (sandbox, mock, fixture, blank and unknown modes never count)
# Every revenue / profit / collected / outstanding figure in the application goes through the three helpers below:
# `is_real_money_payment` (one Payment), `real_payment_q` (a Payment queryset filter) and `real_money_exists`
# (an order queryset filter through the order's checkout). Do not restate the rule anywhere else.


def is_real_money_mode(payment: Payment) -> bool:
    """Condition 3 only: the payment was made through a provider in live mode (exact, case-sensitive match)."""
    return payment.provider_mode == REAL_MODE


def is_real_money_payment(payment: Payment) -> bool:
    """All three conditions. A live capture without verification evidence is provisional, never confirmed money."""
    return (
        payment.status == PaymentStatus.CAPTURED
        and payment.verified_at is not None
        and payment.provider_mode == REAL_MODE
    )


def real_payment_q(prefix: str = "") -> Q:
    """The rule as a queryset filter. `prefix` reaches the payment through a relation (e.g. `payments__`)."""
    return Q(**{f"{prefix}status": PaymentStatus.CAPTURED, f"{prefix}verified_at__isnull": False, f"{prefix}provider_mode": REAL_MODE})


def real_money_exists(checkout_ref: str = "checkout_id") -> Exists:
    """
    Filter/annotate expression: the checkout referenced by `checkout_ref` holds at least one real-money payment.
    Use `checkout_ref="order__checkout_id"` from an OrderItem and `"refund__order__checkout_id"` from a RefundItem.
    """
    return Exists(Payment.objects.filter(checkout_id=OuterRef(checkout_ref)).filter(real_payment_q()))


def real_money_orders(queryset):
    """Orders of a queryset whose checkout holds real collected money."""
    return queryset.filter(real_money_exists("checkout_id"))


def payment_confirmation(payment: Payment) -> dict:
    """
    Locally recorded status, what the provider confirmed, and (separately) whether real money moved.
    `provider_confirmed` = the transaction was verified; `counts_as_real_money` = verified AND live mode.
    """
    confirmed = payment.status == PaymentStatus.CAPTURED and payment.verified_at is not None
    if confirmed:
        basis = "server_verified_or_signed_callback"
    elif payment.status == PaymentStatus.CAPTURED:
        basis = "local_record_only"  # captured row without verification evidence: do not treat as confirmed
    else:
        basis = "not_captured"
    is_test = not is_real_money_mode(payment)
    real = is_real_money_payment(payment)
    unverified_live = payment.status == PaymentStatus.CAPTURED and not confirmed and not is_test
    return {
        "recorded_status": payment.status,
        "provider_confirmed": confirmed,
        "basis": basis,
        "verified_at": payment.verified_at,
        "provider_mode": payment.provider_mode,
        "is_test_payment": is_test,
        "counts_as_real_money": real,
        # real = captured + verified + live; provisional = live capture still lacking verification;
        # test = verified but not live; none = anything else (sandbox/mock/unknown or not captured)
        "money_class": "real" if real else ("provisional" if unverified_live else ("test" if confirmed else "none")),
        "note": (
            "Captured in live mode but NOT verified: shown as a provisional transaction, not counted as collected money."
            if unverified_live
            else "Verified as a TEST transaction only: no real money moved and it is not counted as collected money."
            if is_test and confirmed
            else "Not a live provider payment: no real money moved."
            if is_test
            else None
        ),
    }


def provider_refund_confirmation(refund: PaymentRefund) -> dict:
    return {
        "recorded_status": refund.status,
        "provider_confirmed": refund.status == PaymentRefundStatus.SUCCEEDED,
        "recorded_outside_system": refund.status == PaymentRefundStatus.MANUAL,
        "note": "Marked as paid back by staff; the provider did not confirm it." if refund.status == PaymentRefundStatus.MANUAL else None,
    }


def payment_out(payment: Payment, *, detail: bool = False) -> dict:
    """A payment as staff see it. No provider reference secrets: only the provider's own transaction reference."""
    out = {
        "id": str(payment.public_id),
        "provider": payment.provider,
        "status": payment.status,
        "confirmation": payment_confirmation(payment),
        "amount_irr": text(payment.amount_irr),
        "charge": {"amount": text(payment.charge_amount), "currency": payment.charge_currency},
        "captured_amount_irr": text(payment.captured_amount_irr) if payment.status == PaymentStatus.CAPTURED else None,
        "refunded_irr": text(payment.refunded_irr),
        "created_at": payment.created_at,
        "captured_at": payment.captured_at,
        "needs_review": payment.needs_review,
    }
    if detail:
        out |= {
            "provider_ref": payment.provider_ref,
            "exchange_rate_snapshot": None
            if payment.fx_rate is None
            else {"rate": str(payment.fx_rate), "source": payment.fx_rate_source},
            "failure": None
            if not (payment.failure_code or payment.failure_reason)
            else {"code": payment.failure_code, "reason": payment.failure_reason},
            "review_reason": payment.review_reason,
        }
    return out


def checkout_payments(order: Order, *, detail: bool = False) -> dict:
    """Payment summary for the order's checkout (all attempts), with no double counting."""
    payments = list(Payment.objects.filter(checkout_id=order.checkout_id).order_by("created_at", "id"))
    captured = [p for p in payments if p.status == PaymentStatus.CAPTURED]
    real = [p for p in captured if is_real_money_payment(p)]  # captured + verified + live
    provisional = [p for p in captured if is_real_money_mode(p) and p.verified_at is None]  # live, not yet verified
    test = [p for p in captured if not is_real_money_mode(p)]
    siblings = Order.objects.filter(checkout_id=order.checkout_id).count()
    collected = sum((dec(p.captured_amount_irr) for p in real), ZERO)
    provisional_collected = sum((dec(p.captured_amount_irr) for p in provisional), ZERO)
    test_collected = sum((dec(p.captured_amount_irr) for p in test), ZERO)
    return {
        "scope": "checkout",
        "shared_checkout": siblings > 1,
        "orders_in_checkout": siblings,
        "note": "One payment covers every order of the checkout; it is not split per order." if siblings > 1 else None,
        "attempts": len(payments),
        "failed_attempts": sum(1 for p in payments if p.status in (PaymentStatus.FAILED, PaymentStatus.EXPIRED, PaymentStatus.CANCELLED)),
        "captured_count": len(captured),
        "duplicate_capture_suspected": len(captured) > 1,
        # REAL money only (live mode). Test/sandbox/mock captures are reported separately and never added here.
        "collected_irr": metric(
            collected,
            CONFIRMED,
            "Sum of captured, verified, LIVE payments for the whole checkout (attempts are never added together)."
            if real
            else "No confirmed real money is recorded as collected for this checkout.",
        ),
        # Live captures that carry no verification evidence yet: visible, but NOT collected money.
        "provisional_live_irr": metric(
            provisional_collected,
            PROVISIONAL,
            "Captured in live mode but not verified. Not counted as collected money until verified.",
        ),
        "has_unverified_live_payments": bool(provisional),
        "test_collected_irr": metric(
            test_collected,
            ESTIMATED,
            "Captured in a test / sandbox / mock mode. Not real money; excluded from collected money and revenue.",
        ),
        "has_test_payments": bool(test),
        "payments": [payment_out(p, detail=detail) for p in payments],
    }


def order_refunds(order: Order, *, include_provider_refs: bool = False) -> dict:
    refunds = list(Refund.objects.filter(order=order).order_by("created_at", "id"))
    completed = sum((dec(r.amount_irr) for r in refunds if r.status == RefundStatus.COMPLETED), ZERO)
    open_amount = sum((dec(r.amount_irr) for r in refunds if r.status in OPEN_REFUND), ZERO)
    return {
        "completed_irr": text(completed),
        "open_irr": text(open_amount),
        "refundable_irr": text(max(ZERO, dec(order.total_irr) - completed - open_amount)),
        "items": [
            {
                "id": str(r.public_id),
                "kind": r.kind,
                "status": r.status,
                "amount_irr": text(r.amount_irr),
                "reason": r.reason,
                **({"provider_ref": r.provider_ref} if include_provider_refs else {}),  # payments_view only
                "created_at": r.created_at,
                "completed_at": r.completed_at,
                "counts_as_refunded": r.status == RefundStatus.COMPLETED,
            }
            for r in refunds
        ],
    }


def real_money_collected(order: Order) -> bool:
    """True when the order's checkout holds a captured, verified, LIVE payment (the single real-money rule)."""
    return Payment.objects.filter(checkout_id=order.checkout_id).filter(real_payment_q()).exists()


def outstanding(order: Order) -> dict:
    if order.status == OrderStatus.PENDING_PAYMENT:
        return metric(order.total_irr, ESTIMATED, "Billed and not yet paid; payment is not confirmed.")
    if order.paid_at is not None:
        if real_money_collected(order):
            return metric(ZERO, CONFIRMED, "The order was paid with confirmed real money.")
        if Payment.objects.filter(checkout_id=order.checkout_id, status=PaymentStatus.CAPTURED).exists():
            return metric(
                order.total_irr,
                PROVISIONAL,
                "Marked paid, but no real money was collected (test / non-live payment, or a live capture "
                "that is not verified yet): the billed amount is still outstanding in real terms.",
            )
        return metric(
            order.total_irr,
            PROVISIONAL,
            "Marked paid, but the checkout has no captured payment record: nothing is confirmed as collected.",
        )
    return metric(None, UNAVAILABLE, "The order ended without being paid; nothing is outstanding.")


def order_financials(order: Order, *, include_payments: bool, include_profit: bool) -> dict:
    """
    The money picture of one order. `include_payments` (payments_view) adds attempt-level detail; `include_profit`
    (finance dashboard access) adds estimated/realized profit. Callers decide who may see what.
    """
    refunds = order_refunds(order, include_provider_refs=include_payments)
    out = {
        "currency": "IRR",
        "display_currency": order.display_currency,
        "order_total": metric(order.total_irr, ESTIMATED, "What the customer was billed. Not collected revenue."),
        "billed_breakdown": {
            "items_subtotal_irr": text(order.items_subtotal_irr),
            "separate_charges_irr": text(order.separate_charges_irr),
            "shipping_irr": text(order.shipping_irr),
            "discount_irr_informational": text(order.discount_irr),
            "tax": {"recorded": False, "note": "The system does not record taxes on orders."},
        },
        "outstanding": outstanding(order),
        "refunds": refunds,
    }
    if include_payments:
        out["payments"] = checkout_payments(order, detail=True)
    if include_profit:
        if real_money_collected(order):
            from . import finance

            out |= finance.order_profit(order)
        else:  # no real (live) money collected: there is no real revenue to measure profit against
            none = metric(None, UNAVAILABLE, "No confirmed real money (captured, verified, live) was collected for this order, so profit is not available.")
            out |= {"estimated_profit": none, "realized_profit": none}
    return out


def payment_refund_out(refund: PaymentRefund) -> dict:
    return {
        "id": str(refund.public_id),
        "status": refund.status,
        "confirmation": provider_refund_confirmation(refund),
        "amount_irr": text(refund.amount_irr),
        "charge": {"amount": text(refund.charge_amount), "currency": refund.charge_currency},
        "provider_ref": refund.provider_ref,
        "failure": None if not (refund.error_code or refund.error_message) else {"code": refund.error_code, "message": refund.error_message},
        "created_at": refund.created_at,
        "completed_at": refund.completed_at,
    }

