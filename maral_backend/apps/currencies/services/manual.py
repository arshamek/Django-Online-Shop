from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.audit import services as audit
from apps.common.exceptions import BusinessRuleViolation

from ..models import Currency, ExchangeRate, ExchangeRateSource, ProviderKey, RateKind, RateStatus
from ..signals import rates_changed

MANUAL_SOURCE_CODE = "manual"
MANUAL_RATE_PERMISSION = "accounts.rates_manual_set"


def manual_source() -> ExchangeRateSource:
    source, _ = ExchangeRateSource.objects.get_or_create(
        code=MANUAL_SOURCE_CODE,
        defaults={
            "name": "Manual rates",
            "provider_key": ProviderKey.MANUAL,
            "kind": RateKind.MANUAL,
            "description": "Rates entered by authorised staff.",
        },
    )
    return source


RATE_DECIMAL_PLACES = 10  # ExchangeRate.rate = DecimalField(max_digits=24, decimal_places=10)
RATE_MAX_INTEGER_DIGITS = 14


def validate_manual_rate(*, base: str, quote: str, rate, note: str, rate_at=None, valid_until=None, now=None):
    """
    Every rule for a manual rate, with no side effects. Returns (value, rate_at, valid_until, now).
    Shared by the API, the Django Admin form and `set_manual_rate`, so the three cannot disagree.
    """
    if not note or not str(note).strip():
        raise BusinessRuleViolation("A reason is required for a manual rate.", code="note_required")
    try:
        value = Decimal(str(rate).strip())
    except InvalidOperation:
        raise BusinessRuleViolation("The rate is not a number.", code="invalid_rate") from None
    if not value.is_finite() or value <= 0:
        raise BusinessRuleViolation("The rate must be greater than zero.", code="invalid_rate")
    if value >= Decimal(10) ** RATE_MAX_INTEGER_DIGITS:
        raise BusinessRuleViolation("The rate is implausibly large.", code="invalid_rate")
    step = Decimal(1).scaleb(-RATE_DECIMAL_PLACES)
    if value < step:
        raise BusinessRuleViolation("The rate is too small to store.", code="invalid_rate")
    if value != value.quantize(step):
        raise BusinessRuleViolation(
            f"The rate has more than {RATE_DECIMAL_PLACES} decimal places; it would be rounded, so it is refused.",
            code="invalid_rate",
        )
    currencies = {c.code: c for c in Currency.objects.filter(code__in=[base, quote], is_active=True)}
    if base == quote or len(currencies) != 2:
        raise BusinessRuleViolation("Unknown, inactive or identical currencies.", code="invalid_pair")
    now = now or timezone.now()
    rate_at = rate_at or now
    if rate_at > now:
        raise BusinessRuleViolation("The rate timestamp cannot be in the future.", code="timestamp_in_future")
    if valid_until is not None and valid_until <= rate_at:
        raise BusinessRuleViolation("valid_until must be after the rate timestamp.", code="invalid_validity")
    return value.quantize(step), rate_at, valid_until, now


def previous_accepted_rate(base: str, quote: str) -> ExchangeRate | None:
    """Latest accepted observation for the pair from any source (for the audit trail and 'change vs previous')."""
    return (
        ExchangeRate.objects.filter(base_id=base, quote_id=quote, status=RateStatus.ACCEPTED)
        .order_by("-rate_at", "-id")
        .first()
    )


@transaction.atomic
def set_manual_rate(
    *,
    base: str,
    quote: str,
    rate,
    actor,
    note: str,
    valid_until: datetime | None = None,
    rate_at: datetime | None = None,
    source: ExchangeRateSource | None = None,
    request=None,
) -> ExchangeRate:
    """
    Record a manual rate. History is kept: a correction is a NEW row, nothing is overwritten or deleted. A written reason
    is mandatory, and the actor needs `accounts.rates_manual_set` (checked here so the API and Django Admin cannot
    differ). The row records who entered it (`created_by`) and the audit entry the previous rate for the pair.
    """
    if actor is None or not actor.has_perm(MANUAL_RATE_PERMISSION):
        raise PermissionDenied("You do not have permission to set manual exchange rates.", "permission_denied")
    value, rate_at, valid_until, now = validate_manual_rate(
        base=base, quote=quote, rate=rate, note=note, rate_at=rate_at, valid_until=valid_until
    )
    source = source or manual_source()
    if source.is_polled:
        raise BusinessRuleViolation("Manual rates can only be recorded on a manual source.", code="source_not_manual")
    previous = previous_accepted_rate(base, quote)
    row = ExchangeRate.objects.create(
        source=source,
        base_id=base,
        quote_id=quote,
        rate=value,
        rate_at=rate_at,
        fetched_at=now,
        valid_until=valid_until,
        status=RateStatus.ACCEPTED,
        is_manual=True,
        created_by=actor,
        note=note.strip()[:300],
    )
    audit.record(
        "currencies.manual_rate_set",
        request=request,
        actor=actor,
        target=row,
        pair=f"{base}/{quote}",
        rate=str(value),
        source=source.code,
        reason=note.strip()[:300],
        valid_until=valid_until.isoformat() if valid_until else None,
        previous_rate=None if previous is None else str(previous.rate),
        previous_source=None if previous is None else previous.source.code,
        previous_rate_at=None if previous is None else previous.rate_at.isoformat(),
    )
    transaction.on_commit(lambda: rates_changed.send(sender=ExchangeRateSource, currencies={base}, source=source.code))
    return row
