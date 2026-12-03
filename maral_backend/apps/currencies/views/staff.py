"""Currency administration API. Needs a staff user with `accounts.pricing_manage`. Writes are audited."""

from decimal import Decimal

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin
from apps.audit import services as audit
from apps.common.api.pagination import StandardPagination
from apps.common.exceptions import BusinessRuleViolation, InvalidFilter

from ..errors import RateError
from ..models import (
    ACCOUNTING_CURRENCY,
    Currency,
    ExchangeRate,
    ExchangeRateSource,
    ProviderKey,
    RateRoute,
    RateRouteSource,
    RateStatus,
)
from ..services import administration, health, manual, refresh
from ..services.resolver import resolve_rate
from .public import plain

PERM = "accounts.pricing_manage"
TAG = ["staff-currencies"]


class StaffView(NoStoreMixin, APIView):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    parser_classes = [JSONParser]
    required_permissions = {"GET": PERM, "POST": PERM, "PATCH": PERM, "DELETE": PERM}


def currency_out(c, latest_rate=None):
    """
    `latest_rate` = the most recent ACCEPTED observation `c -> IRR` (any source), or None. It is an observation, not
    necessarily the rate pricing uses: which source counts is decided by the routes (see /staff/currencies/rates/current).
    """
    return {
        "code": c.code,
        "name": c.name,
        "symbol": c.symbol,
        "decimal_places": c.decimal_places,
        "is_source": c.is_source,
        "is_display": c.is_display,
        "is_active": c.is_active,
        "sort_order": c.sort_order,
        "unit_of": {"currency": c.base_currency_id, "factor": plain(c.base_factor)} if c.base_currency_id else None,
        "is_accounting_currency": c.code == ACCOUNTING_CURRENCY,
        "is_display_unit": c.is_display_unit,
        "editable_fields": list(administration.EDITABLE_FIELDS),
        "formatting": {"symbol": c.symbol, "decimal_places": c.decimal_places},
        "latest_accepted_rate_to_irr": None
        if latest_rate is None
        else {
            "rate": str(latest_rate.rate),
            "source": latest_rate.source.code,
            "rate_at": latest_rate.rate_at,
            "is_manual": latest_rate.is_manual,
        },
    }


def _latest_rates_to_irr(codes):
    """Latest accepted `code -> IRR` observation per currency in two queries (no per-row lookups)."""
    newest = (
        ExchangeRate.objects.filter(base=OuterRef("pk"), quote_id=ACCOUNTING_CURRENCY, status=RateStatus.ACCEPTED)
        .order_by("-rate_at", "-id")
        .values("pk")[:1]
    )
    ids = {
        c.pk: c.latest_rate_id
        for c in Currency.objects.filter(pk__in=codes).annotate(latest_rate_id=Subquery(newest))
        if c.latest_rate_id
    }
    rows = ExchangeRate.objects.select_related("source").in_bulk(list(ids.values()))
    return {code: rows.get(rate_id) for code, rate_id in ids.items()}


def source_out(s, now=None):
    return {
        "code": s.code,
        "name": s.name,
        "provider": s.provider_key,
        "kind": s.kind,
        "description": s.description,
        "config": s.config,
        "credential_ref": s.credential_ref,
        "is_enabled": s.is_enabled,
        "poll_interval_seconds": s.poll_interval_seconds,
        "max_observation_age_seconds": s.max_observation_age_seconds,
        "max_jump_percent": None if s.max_jump_percent is None else str(s.max_jump_percent),
        "health": health.source_health(s, now),
        "last_attempt_at": s.last_attempt_at,
        "last_success_at": s.last_success_at,
        "last_failure_at": s.last_failure_at,
        "consecutive_failures": s.consecutive_failures,
        "last_error": s.last_error,
        "live_verified": False,
    }


def rate_out(r, now=None):
    now = now or timezone.now()
    return {
        "id": str(r.public_id),
        "source": r.source.code,
        "provider": r.source.provider_key,
        "source_kind": r.source.kind,
        "is_fixture": r.source.provider_key == ProviderKey.FIXTURE,
        "base": r.base_id,
        "quote": r.quote_id,
        "pair": f"{r.base_id}/{r.quote_id}",
        "rate": str(r.rate),
        "rate_at": r.rate_at,
        "fetched_at": r.fetched_at,
        "valid_until": r.valid_until,
        "is_expired": bool(r.valid_until and r.valid_until <= now),
        "age_seconds": max(0, int((now - r.rate_at).total_seconds())),
        "status": r.status,
        "status_reason": r.status_reason,
        "is_manual": r.is_manual,
        "note": r.note,
        "created_by": r.created_by.email if r.created_by_id and r.created_by.email else None,
    }


def route_out(route):
    return {
        "id": route.pk,
        "base": route.base_id,
        "quote": route.quote_id,
        "purpose": route.purpose,
        "max_age_seconds": route.max_age_seconds,
        "allow_stale_fallback": route.allow_stale_fallback,
        "is_enabled": route.is_enabled,
        "note": route.note,
        "sources": [
            {"code": link.source.code, "priority": link.priority}
            for link in route.route_sources.select_related("source")
        ],
    }


# ------------------------------------------------------------------------------------------------ currencies
def _flag(params, name):
    value = params.get(name)
    if value in (None, ""):
        return None
    if str(value).lower() in ("1", "true", "yes"):
        return True
    if str(value).lower() in ("0", "false", "no"):
        return False
    raise InvalidFilter(f"{name} must be true or false.")


CURRENCY_ORDERING = {"code": "code", "name": "name", "sort_order": "sort_order"}


class CurrencyListView(StaffView):
    @extend_schema(
        tags=TAG,
        summary="Currencies (filter: search, is_active, is_source, is_display, kind=unit|real; ordering=code|name|sort_order)",
        responses={200: dict},
    )
    def get(self, request):
        p = request.query_params
        qs = Currency.objects.select_related("base_currency")
        if p.get("search"):
            term = p["search"].strip()
            qs = qs.filter(Q(code__icontains=term) | Q(name__icontains=term))
        for field in ("is_active", "is_source", "is_display"):
            value = _flag(p, field)
            if value is not None:
                qs = qs.filter(**{field: value})
        if p.get("kind"):
            if p["kind"] not in ("unit", "real"):
                raise InvalidFilter("kind must be unit or real.")
            qs = qs.filter(base_currency__isnull=(p["kind"] == "real"))
        ordering = p.get("ordering", "sort_order")
        key = ordering.lstrip("-")
        if key not in CURRENCY_ORDERING:
            raise InvalidFilter(f"Unknown ordering {ordering!r}.")
        qs = qs.order_by(("-" if ordering.startswith("-") else "") + CURRENCY_ORDERING[key], "code")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request)
        latest = _latest_rates_to_irr([c.code for c in page])
        return paginator.get_paginated_response([currency_out(c, latest.get(c.code)) for c in page])


class CurrencyDetailView(StaffView):
    class In(serializers.Serializer):
        name = serializers.CharField(max_length=60, required=False)
        symbol = serializers.CharField(max_length=8, required=False, allow_blank=True)
        is_source = serializers.BooleanField(required=False)
        is_display = serializers.BooleanField(required=False)
        is_active = serializers.BooleanField(required=False)
        sort_order = serializers.IntegerField(min_value=0, required=False)

    def _get(self, code):
        currency = Currency.objects.select_related("base_currency").filter(code=code.upper()).first()
        if currency is None:
            raise NotFound()
        return currency

    @extend_schema(
        tags=TAG,
        summary="One currency: settings, routes that use it and its latest rates",
        operation_id="staff_currency_detail",
        responses={200: dict},
    )
    def get(self, request, code):
        currency = self._get(code)
        now = timezone.now()
        latest = _latest_rates_to_irr([currency.code]).get(currency.code)
        routes = (
            RateRoute.objects.filter(Q(base_id=currency.code) | Q(quote_id=currency.code))
            .select_related("base", "quote")
            .prefetch_related("route_sources__source")
        )
        recent = (
            ExchangeRate.objects.select_related("source", "created_by")
            .filter(Q(base_id=currency.code) | Q(quote_id=currency.code))
            .order_by("-rate_at", "-id")[:10]
        )
        return Response(
            {
                **currency_out(currency, latest),
                "usage": administration.usage(currency),
                "routes": [route_out(r) for r in routes],
                "recent_rates": [rate_out(r, now) for r in recent],
            }
        )

    @extend_schema(
        tags=TAG,
        summary="Enable/disable or relabel a currency (precision and the base currency are not editable)",
        request=In,
        responses={200: dict},
    )
    @audit.atomic_action
    def patch(self, request, code):
        currency = self._get(code)
        unknown = sorted(set(request.data) - set(self.In().fields)) if hasattr(request.data, "keys") else []
        if unknown:  # name the field instead of silently ignoring it (e.g. a client trying to change decimal_places)
            raise BusinessRuleViolation(
                f"These currency fields cannot be changed: {', '.join(unknown)}.", code="field_not_editable"
            )
        data = self.In(data=request.data)
        data.is_valid(raise_exception=True)
        currency, warnings = administration.update_currency(
            currency, dict(data.validated_data), actor=request.user, request=request
        )
        return Response({**currency_out(currency), "warnings": warnings})


# ------------------------------------------------------------------------------------------------ sources
class SourceIn(serializers.Serializer):
    code = serializers.SlugField(max_length=40)
    name = serializers.CharField(max_length=120)
    provider = serializers.ChoiceField(choices=ProviderKey.choices, source="provider_key")
    kind = serializers.CharField(max_length=10)
    description = serializers.CharField(required=False, allow_blank=True)
    config = serializers.JSONField(required=False)
    credential_ref = serializers.CharField(max_length=40, required=False, allow_blank=True)
    is_enabled = serializers.BooleanField(required=False)
    poll_interval_seconds = serializers.IntegerField(min_value=30, max_value=86400, required=False)
    max_observation_age_seconds = serializers.IntegerField(min_value=60, required=False)
    max_jump_percent = serializers.DecimalField(
        max_digits=7, decimal_places=2, min_value=Decimal("0.01"), required=False, allow_null=True
    )


class SourceListView(StaffView):
    @extend_schema(
        tags=TAG,
        operation_id="staff_currencies_sources_list",
        summary="Rate sources with health",
        responses={200: dict},
    )
    def get(self, request):
        now = timezone.now()
        return Response({"results": [source_out(s, now) for s in ExchangeRateSource.objects.all()]})

    @extend_schema(tags=TAG, summary="Add a rate source", request=SourceIn, responses={201: dict})
    @audit.atomic_action
    def post(self, request):
        data = SourceIn(data=request.data)
        data.is_valid(raise_exception=True)
        if ExchangeRateSource.objects.filter(code=data.validated_data["code"]).exists():
            raise BusinessRuleViolation("A source with this code exists.", code="duplicate_code")
        _check_config(data.validated_data)
        source = ExchangeRateSource.objects.create(**data.validated_data)
        audit.record("currencies.source_created", request=request, target=source, code=source.code)
        return Response(source_out(source), status=201)


def _check_config(values):
    kind = values.get("kind", "")
    from ..models import RateKind

    if kind and kind not in RateKind.values:
        raise BusinessRuleViolation("Unknown rate kind.", code="invalid_kind")
    config = values.get("config") or {}
    if "api_key" in config or "secret" in config or "password" in config:
        raise BusinessRuleViolation(
            "Secrets must not be stored in the configuration; use credential_ref.", code="secret_in_config"
        )


class SourceDetailView(StaffView):
    class Patch(SourceIn):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            for f in self.fields.values():
                f.required = False

    def _get(self, code):
        source = ExchangeRateSource.objects.filter(code=code).first()
        if source is None:
            raise NotFound()
        return source

    @extend_schema(tags=TAG, summary="One source", responses={200: dict})
    def get(self, request, code):
        return Response(source_out(self._get(code)))

    @extend_schema(tags=TAG, summary="Configure / enable / disable a source", request=Patch, responses={200: dict})
    @audit.atomic_action
    def patch(self, request, code):
        source = self._get(code)
        data = self.Patch(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        values.pop("code", None)
        _check_config(values)
        for key, value in values.items():
            setattr(source, key, value)
        source.save()
        audit.record("currencies.source_updated", request=request, target=source, changed=sorted(values))
        return Response(source_out(source))


class SourceRefreshView(StaffView):
    @extend_schema(tags=TAG, summary="Poll a source now", request=None, responses={200: dict})
    def post(self, request, code):
        source = ExchangeRateSource.objects.filter(code=code).first()
        if source is None:
            raise NotFound()
        if not source.is_polled or not source.is_enabled:
            raise BusinessRuleViolation("Only enabled, pollable sources can be refreshed.", code="not_pollable")
        log = refresh.refresh_source(source)
        audit.record("currencies.source_refreshed", request=request, target=source, ok=log.ok)
        return Response(
            {
                "ok": log.ok,
                "received": log.n_received,
                "accepted": log.n_accepted,
                "quarantined": log.n_quarantined,
                "rejected": log.n_rejected,
                "error": log.error_code,
                "details": log.details,
            }
        )


# ------------------------------------------------------------------------------------------------ routes
class RouteIn(serializers.Serializer):
    base = serializers.SlugRelatedField(slug_field="code", queryset=Currency.objects.all())
    quote = serializers.SlugRelatedField(
        slug_field="code",
        queryset=Currency.objects.all(),
        required=False,
        default=lambda: Currency.objects.get(pk="IRR"),
    )
    purpose = serializers.ChoiceField(choices=[("purchase", ""), ("display", "")])
    max_age_seconds = serializers.IntegerField(min_value=60)
    allow_stale_fallback = serializers.BooleanField(required=False)
    is_enabled = serializers.BooleanField(required=False)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)
    sources = serializers.ListField(child=serializers.DictField(), allow_empty=False)

    def validate_sources(self, value):
        out = []
        for item in value:
            source = ExchangeRateSource.objects.filter(code=item.get("code")).first()
            if source is None:
                raise serializers.ValidationError(f"Unknown source {item.get('code')!r}.")
            out.append((source, int(item.get("priority", 10))))
        return out


def _save_route(route, data):
    sources = data.pop("sources", None)
    for key, value in data.items():
        setattr(route, key, value)
    route.save()
    if sources is not None:
        route.route_sources.all().delete()
        RateRouteSource.objects.bulk_create([RateRouteSource(route=route, source=s, priority=p) for s, p in sources])
    return route


class RouteListView(StaffView):
    @extend_schema(
        tags=TAG,
        operation_id="staff_currencies_routes_list",
        summary="Which sources provide each rate, in which order",
        responses={200: dict},
    )
    def get(self, request):
        return Response({"results": [route_out(r) for r in RateRoute.objects.select_related("base", "quote")]})

    @extend_schema(tags=TAG, summary="Configure the rate source for a currency", request=RouteIn, responses={201: dict})
    @audit.atomic_action
    def post(self, request):
        data = RouteIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = dict(data.validated_data)
        if RateRoute.objects.filter(base=v["base"], quote=v["quote"], purpose=v["purpose"]).exists():
            raise BusinessRuleViolation(
                "A route for this pair and purpose exists; update it instead.", code="duplicate_route"
            )
        with transaction.atomic():
            route = _save_route(RateRoute(), v)
            audit.record("currencies.route_created", request=request, target=("rate_route", route.pk), pair=str(route))
        return Response(route_out(route), status=201)


class RouteDetailView(StaffView):
    def _get(self, pk):
        route = RateRoute.objects.filter(pk=pk).first()
        if route is None:
            raise NotFound()
        return route

    @extend_schema(tags=TAG, summary="One route", responses={200: dict})
    def get(self, request, pk):
        return Response(route_out(self._get(pk)))

    @extend_schema(
        tags=TAG,
        summary="Change a route (sources, order, maximum age, stale fallback)",
        request=RouteIn,
        responses={200: dict},
    )
    @audit.atomic_action
    def patch(self, request, pk):
        route = self._get(pk)
        data = RouteIn(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        with transaction.atomic():
            _save_route(route, dict(data.validated_data))
            audit.record(
                "currencies.route_updated",
                request=request,
                target=("rate_route", route.pk),
                changed=sorted(data.validated_data),
            )
        return Response(route_out(route))

    @extend_schema(tags=TAG, summary="Delete a route (the pair then has no rate)", responses={204: None})
    @audit.atomic_action
    def delete(self, request, pk):
        route = self._get(pk)
        audit.record("currencies.route_deleted", request=request, target=("rate_route", route.pk), pair=str(route))
        route.delete()
        return Response(status=204)


# ------------------------------------------------------------------------------------------------ rates
RATE_ORDERING = {"rate_at": "rate_at", "fetched_at": "fetched_at", "rate": "rate"}


def _currency_code(value, field):
    code = str(value).strip().upper()
    if not Currency.objects.filter(code=code).exists():
        raise InvalidFilter(f"{field}: unknown currency {code!r}.")
    return code


def _parse_pair(p):
    """`pair=USD/IRR` (also USD-IRR, USD:IRR) -> ("USD", "IRR"), or None. Unknown currencies are refused, not ignored."""
    if not p.get("pair"):
        return None
    parts = [x for x in str(p["pair"]).replace("-", "/").replace(":", "/").split("/") if x]
    if len(parts) != 2 or parts[0].upper() == parts[1].upper():
        raise InvalidFilter("pair must look like USD/IRR with two different currencies.")
    return _currency_code(parts[0], "pair"), _currency_code(parts[1], "pair")


def _filtered_rates(p):
    """Rate history queryset for the filters in `p`. Read-only; invalid filters are explained, never ignored."""
    qs = ExchangeRate.objects.select_related("source", "created_by")
    pair = _parse_pair(p)
    if pair:
        qs = qs.filter(base_id=pair[0], quote_id=pair[1])
    for field in ("base", "quote"):
        if p.get(field):
            qs = qs.filter(**{f"{field}_id": _currency_code(p[field], field)})
    for field, lookup in (("source", "source__code"), ("provider", "source__provider_key"), ("kind", "source__kind")):
        if p.get(field):
            qs = qs.filter(**{lookup: p[field]})
    if p.get("status"):
        if p["status"] not in RateStatus.values:
            raise InvalidFilter(f"status must be one of {', '.join(RateStatus.values)}.")
        qs = qs.filter(status=p["status"])
    manual_flag = _flag(p, "is_manual")
    if manual_flag is not None:
        qs = qs.filter(is_manual=manual_flag)
    for field, lookup in (("from", "rate_at__gte"), ("to", "rate_at__lte")):
        if p.get(field):
            parsed = parse_datetime(p[field])
            if parsed is None:
                raise InvalidFilter(f"Invalid {field} timestamp.")
            qs = qs.filter(**{lookup: parsed})
    if p.get("search"):
        term = p["search"].strip()
        qs = qs.filter(Q(note__icontains=term) | Q(created_by__email__icontains=term) | Q(status_reason__icontains=term))
    ordering = p.get("ordering", "-rate_at")
    key = ordering.lstrip("-")
    if key not in RATE_ORDERING:
        raise InvalidFilter(f"Unknown ordering {ordering!r}.")
    return qs.order_by(("-" if ordering.startswith("-") else "") + RATE_ORDERING[key], "-id")


class RateHistoryView(StaffView):
    # Reading rates is pricing_manage; *setting* one is a separate, narrower permission.
    required_permissions = {"GET": PERM, "POST": "accounts.rates_manual_set"}

    class ManualIn(serializers.Serializer):
        base = serializers.SlugRelatedField(slug_field="code", queryset=Currency.objects.all())
        quote = serializers.SlugRelatedField(
            slug_field="code",
            queryset=Currency.objects.all(),
            required=False,
            default=lambda: Currency.objects.get(pk="IRR"),
        )
        rate = serializers.CharField(max_length=40)
        note = serializers.CharField(max_length=300)
        valid_until = serializers.DateTimeField(required=False, allow_null=True)
        source = serializers.SlugField(required=False)

    @extend_schema(
        tags=TAG,
        summary=(
            "Historical rates, newest first (filter: pair=USD/IRR, base, quote, source, provider, kind, status, "
            "is_manual, from, to, search; ordering=rate_at|fetched_at|rate)"
        ),
        responses={200: dict},
    )
    def get(self, request):
        qs = _filtered_rates(request.query_params)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request)
        now = timezone.now()
        return paginator.get_paginated_response([rate_out(r, now) for r in page])

    @extend_schema(tags=TAG, summary="Set a manual exchange rate", request=ManualIn, responses={201: dict})
    def post(self, request):
        data = self.ManualIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        source = None
        if v.get("source"):
            source = ExchangeRateSource.objects.filter(code=v["source"]).first()
            if source is None:
                raise NotFound()
        row = manual.set_manual_rate(
            base=v["base"].code,
            quote=v["quote"].code,
            rate=v["rate"],
            actor=request.user,
            note=v["note"],
            valid_until=v.get("valid_until"),
            source=source,
            request=request,
        )
        return Response(rate_out(row), status=201)


class RateCurrentView(StaffView):
    """What is in force now: the effective rate per configured route, and the newest accepted observation per source."""

    @extend_schema(
        tags=TAG,
        summary="Current rates: effective rate per route + latest accepted rate per pair and source",
        responses={200: dict},
    )
    def get(self, request):
        now = timezone.now()
        p = request.query_params
        effective = []
        routes = RateRoute.objects.select_related("base", "quote").order_by("base_id", "quote_id", "purpose")
        pair = _parse_pair(p)
        if pair:
            routes = routes.filter(base_id=pair[0], quote_id=pair[1])
        for route in routes:
            entry = {"pair": f"{route.base_id}/{route.quote_id}", "purpose": route.purpose, "is_enabled": route.is_enabled}
            try:
                r = resolve_rate(route.base_id, route.quote_id, route.purpose, now)
                entry |= {
                    "state": "stale_fallback" if r.is_stale else "ok",
                    "source": r.source_code,
                    "rate": str(r.rate),
                    "rate_at": r.rate_at,
                    "age_seconds": int((now - r.rate_at).total_seconds()) if r.rate_at else None,
                    "is_fallback": r.is_fallback,
                    "is_manual": getattr(r, "is_manual", None),
                }
            except RateError as exc:
                entry |= {"state": exc.code, "rate": None}  # no usable rate: stated, never defaulted
            effective.append(entry)
        newer = ExchangeRate.objects.filter(
            base=OuterRef("base"), quote=OuterRef("quote"), source=OuterRef("source"), status=RateStatus.ACCEPTED
        ).filter(Q(rate_at__gt=OuterRef("rate_at")) | Q(rate_at=OuterRef("rate_at"), id__gt=OuterRef("id")))
        qs = _filtered_rates(p).filter(status=RateStatus.ACCEPTED).annotate(_newer=Exists(newer)).filter(_newer=False)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs.order_by("base_id", "quote_id", "source__code"), request)
        return Response(
            {
                "effective": effective,
                "latest_by_source": paginator.get_paginated_response([rate_out(r, now) for r in page]).data,
                "notes": [
                    "`effective` is what pricing actually uses, decided by the configured routes.",
                    "`latest_by_source` lists observations; a source that is not on a route is not used for prices.",
                    "Automatic synchronisation is only as live as the source's provider: fixture and manual sources are not live feeds.",
                ],
            }
        )


class RateReviewView(StaffView):
    class In(serializers.Serializer):
        decision = serializers.ChoiceField(choices=["accept", "reject"])
        reason = serializers.CharField(max_length=200)

    @extend_schema(tags=TAG, summary="Accept or reject a quarantined rate", request=In, responses={200: dict})
    @audit.atomic_action
    def post(self, request, id):
        row = ExchangeRate.objects.select_related("source").filter(public_id=id).first()
        if row is None:
            raise NotFound()
        if row.status != RateStatus.QUARANTINED:
            raise BusinessRuleViolation("Only quarantined rates can be reviewed.", code="not_quarantined")
        data = self.In(data=request.data)
        data.is_valid(raise_exception=True)
        row.status = RateStatus.ACCEPTED if data.validated_data["decision"] == "accept" else RateStatus.REJECTED
        row.status_reason = f"reviewed: {data.validated_data['reason']}"[:200]
        row.save(update_fields=["status", "status_reason"])
        audit.record("currencies.rate_reviewed", request=request, target=row, decision=data.validated_data["decision"])
        return Response(rate_out(row))


class HealthView(StaffView):
    @extend_schema(tags=TAG, summary="Source health and the state of every configured route", responses={200: dict})
    def get(self, request):
        now = timezone.now()
        routes = []
        for route in RateRoute.objects.all():
            try:
                r = resolve_rate(route.base_id, route.quote_id, route.purpose, now)
                state = {
                    "state": "stale_fallback" if r.is_stale else "ok",
                    "source": r.source_code,
                    "rate": str(r.rate),
                    "rate_at": r.rate_at,
                    "age_seconds": int((now - r.rate_at).total_seconds()) if r.rate_at else None,
                    "is_fallback": r.is_fallback,
                }
            except RateError as exc:
                state = {"state": exc.code}
            routes.append({"pair": f"{route.base_id}/{route.quote_id}", "purpose": route.purpose, **state})
        missing = [
            c
            for c in Currency.objects.filter(is_source=True, is_active=True).values_list("code", flat=True)
            if not RateRoute.objects.filter(base=c, quote="IRR", purpose="purchase", is_enabled=True).exists()
        ]
        return Response(
            {
                "sources": [source_out(s, now) for s in ExchangeRateSource.objects.all()],
                "routes": routes,
                "source_currencies_without_purchase_route": missing,
            }
        )
