"""
Translation Center API: list, gaps, side-by-side detail, reject, bulk approve, languages, history.

Editing uses the existing correction endpoint (`PUT /staff/translations/products/<id>/<language>`) and approval the
existing approve endpoint; both go through `services.translate`. Reading and editing need `catalog_manage`;
approving, rejecting and replacing approved text need `translations_approve`. All writes are audited.
"""

import uuid
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response

from apps.audit import services as audit
from apps.audit.models import AuditLog
from apps.catalog.models import Product, ProductTranslation, TranslationOrigin, TranslationStatus
from apps.common.api.pagination import StandardPagination
from apps.common.exceptions import BusinessRuleViolation, InvalidFilter
from apps.common.languages import SUPPORTED_LANGUAGES

from ..errors import TranslationValidationError
from ..models import TranslationJob
from ..services import entities, translate
from .staff import APPROVE, PERM, TAG, StaffView

FIELDS = ("name", "short_description", "description", "seo_title", "seo_description")
MAX_BULK = 50


def _language(value) -> str:
    if value not in SUPPORTED_LANGUAGES:
        raise InvalidFilter(f"`language` must be one of: {', '.join(SUPPORTED_LANGUAGES)}.")
    return value


def _day(value: str, name: str, end: bool = False):
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise InvalidFilter(f"`{name}` must be a date in YYYY-MM-DD format.") from None
    day = day + timedelta(days=1) if end else day
    return timezone.make_aware(datetime.combine(day, time.min))


def _product(public_id) -> Product:
    product = Product.objects.filter(public_id=public_id).first()
    if product is None:
        raise NotFound()
    return product


def _row(t: ProductTranslation) -> dict:
    return {
        "product_id": str(t.product.public_id),
        "slug": t.product.slug,
        "language": t.language,
        "is_source_language": t.language == t.product.source_language,
        "name": t.name,
        "status": t.status,
        "origin": t.origin,
        "provider": t.provider,
        "model": t.model,
        "reviewed_at": t.reviewed_at,
        "updated_at": t.updated_at,
    }


class TranslationItemsView(StaffView):
    @extend_schema(
        tags=TAG,
        summary="Translations (product rows) with filters",
        parameters=[
            OpenApiParameter("language", str),
            OpenApiParameter("product", str, description="Product slug or id."),
            OpenApiParameter("status", str),
            OpenApiParameter("origin", str),
            OpenApiParameter("q", str, description="Name contains."),
            OpenApiParameter("updated_from", str),
            OpenApiParameter("updated_to", str),
        ],
        responses={200: dict},
    )
    def get(self, request):
        params = request.query_params
        qs = ProductTranslation.objects.select_related("product")
        if params.get("language"):
            qs = qs.filter(language=_language(params["language"]))
        if params.get("status"):
            if params["status"] not in TranslationStatus.values:
                raise InvalidFilter("Unknown translation status.")
            qs = qs.filter(status=params["status"])
        if params.get("origin"):
            if params["origin"] not in TranslationOrigin.values:
                raise InvalidFilter("Unknown translation origin.")
            qs = qs.filter(origin=params["origin"])
        if params.get("product"):
            ref = params["product"].strip()
            try:
                qs = qs.filter(product__public_id=uuid.UUID(ref))
            except ValueError:  # not a UUID: treat as a slug
                qs = qs.filter(product__slug=ref.lower())
        if params.get("q"):
            qs = qs.filter(name__icontains=params["q"].strip()[:100])
        if params.get("updated_from"):
            qs = qs.filter(updated_at__gte=_day(params["updated_from"], "updated_from"))
        if params.get("updated_to"):
            qs = qs.filter(updated_at__lt=_day(params["updated_to"], "updated_to", end=True))
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs.order_by("-updated_at", "-id"), request, view=self)
        return paginator.get_paginated_response([_row(t) for t in page])


class TranslationGapsView(StaffView):
    @extend_schema(
        tags=TAG,
        summary="Missing / incomplete / needs-attention translations for one language",
        parameters=[
            OpenApiParameter("language", str, required=True),
            OpenApiParameter("kind", str, enum=["missing", "incomplete", "needs_attention"]),
        ],
        responses={200: dict},
    )
    def get(self, request):
        language = _language(request.query_params.get("language", ""))
        kind = request.query_params.get("kind", "missing")
        paginator = StandardPagination()
        if kind == "missing":
            has_row = ProductTranslation.objects.filter(product=OuterRef("pk"), language=language)
            has_source = ProductTranslation.objects.filter(product=OuterRef("pk"), language=OuterRef("source_language"))
            qs = (
                Product.objects.exclude(source_language=language)
                .annotate(_has_source=Exists(has_source))
                .filter(~Exists(has_row))
                .order_by("-updated_at", "-id")
            )
            page = paginator.paginate_queryset(qs, request, view=self)
            rows = [
                {
                    "product_id": str(p.public_id),
                    "slug": p.slug,
                    "language": language,
                    "problem": "missing",
                    "can_translate": p._has_source,
                }
                for p in page
            ]
        elif kind in ("incomplete", "needs_attention"):
            rows_qs = (
                ProductTranslation.objects.select_related("product")
                .filter(language=language)
                .exclude(product__source_language=language)
            )
            if kind == "incomplete":
                src = ProductTranslation.objects.filter(
                    product=OuterRef("product"), language=OuterRef("product__source_language")
                )
                rows_qs = rows_qs.filter(
                    (Q(description="") & Exists(src.exclude(description="")))
                    | (Q(short_description="") & Exists(src.exclude(short_description="")))
                )
            else:
                rows_qs = rows_qs.filter(
                    status__in=[TranslationStatus.STALE, TranslationStatus.NEEDS_REVIEW, TranslationStatus.MACHINE]
                )
            page = paginator.paginate_queryset(rows_qs.order_by("-updated_at", "-id"), request, view=self)
            rows = [{**_row(t), "problem": kind} for t in page]
        else:
            raise InvalidFilter("`kind` must be missing, incomplete or needs_attention.")
        return paginator.get_paginated_response(rows)


class TranslationDetailView(StaffView):
    @extend_schema(tags=TAG, summary="Original and translated content side by side", responses={200: dict})
    def get(self, request, id, language):
        _language(language)
        product = _product(id)
        adapter = entities.ADAPTERS["product"]
        loaded = adapter.load(product.pk)
        source = ProductTranslation.objects.filter(product=product, language=product.source_language).first()
        row = (
            ProductTranslation.objects.select_related("reviewed_by").filter(product=product, language=language).first()
        )
        job = TranslationJob.objects.filter(
            entity_type="product", entity_id=product.pk, target_language=language
        ).first()
        return Response(
            {
                "product": {
                    "id": str(product.public_id),
                    "slug": product.slug,
                    "source_language": product.source_language,
                },
                "language": language,
                "is_source_language": language == product.source_language,
                "original": None
                if source is None
                else {"language": source.language, **{f: getattr(source, f) for f in FIELDS}},
                "translation": None
                if row is None
                else {
                    **{f: getattr(row, f) for f in FIELDS},
                    "status": row.status,
                    "origin": row.origin,
                    "provider": row.provider,
                    "model": row.model,
                    "reviewed_by": str(row.reviewed_by.public_id)
                    if row.reviewed_by and hasattr(row.reviewed_by, "public_id")
                    else None,
                    "reviewed_at": row.reviewed_at,
                    "updated_at": row.updated_at,
                    "source_hash_matches": bool(loaded and row.source_text_hash == loaded.source_hash),
                    "machine_generated": row.origin == TranslationOrigin.MACHINE,
                    "human_reviewed": row.status in (TranslationStatus.APPROVED, TranslationStatus.HUMAN),
                },
                "groups": {
                    g: (None if st is None else {"origin": st.origin, "status": st.status})
                    for g, st in adapter.states(product.pk, language).items()
                },
                "latest_job": None
                if job is None
                else {
                    "status": job.status,
                    "error_code": job.error_code,
                    "attempts": job.attempts,
                    "finished_at": job.finished_at,
                },
                "can_approve": request.user.has_perm(APPROVE),
            }
        )


class RejectIn(serializers.Serializer):
    group = serializers.CharField(max_length=20, default="row")
    reason = serializers.CharField(max_length=300, trim_whitespace=True)


class TranslationRejectView(StaffView):
    required_permissions = {"POST": APPROVE}

    @extend_schema(
        tags=TAG,
        summary="Send a translation back for review (reason required)",
        request=RejectIn,
        responses={200: dict},
    )
    @audit.atomic_action
    def post(self, request, id, language):
        _language(language)
        product = _product(id)
        data = RejectIn(data=request.data)
        data.is_valid(raise_exception=True)
        before = (
            ProductTranslation.objects.filter(product=product, language=language)
            .values_list("status", flat=True)
            .first()
        )
        try:
            translate.reject("product", product.pk, language, data.validated_data["group"], user=request.user)
        except TranslationValidationError as exc:
            raise BusinessRuleViolation(exc.message, code=exc.code) from None
        audit.record(
            "translations.rejected",
            request=request,
            target=product,
            language=language,
            group=data.validated_data["group"],
            reason=data.validated_data["reason"],
            before=before,
            after=TranslationStatus.NEEDS_REVIEW,
        )
        return Response({"rejected": True, "status": TranslationStatus.NEEDS_REVIEW})


class BulkItem(serializers.Serializer):
    product = serializers.UUIDField()
    language = serializers.ChoiceField(choices=list(SUPPORTED_LANGUAGES))
    group = serializers.CharField(max_length=20, default="row")


class BulkApproveIn(serializers.Serializer):
    items = serializers.ListField(child=BulkItem(), allow_empty=False, max_length=MAX_BULK)


class TranslationBulkApproveView(StaffView):
    required_permissions = {"POST": APPROVE}

    @extend_schema(
        tags=TAG, summary=f"Approve up to {MAX_BULK} translations", request=BulkApproveIn, responses={200: dict}
    )
    def post(self, request):
        """Each item uses the same `translate.approve` rule (no stale or missing text) and its own transaction and audit row."""
        data = BulkApproveIn(data=request.data)
        data.is_valid(raise_exception=True)
        results = []
        from django.db import transaction

        for item in data.validated_data["items"]:
            ref = {"product": str(item["product"]), "language": item["language"]}
            product = Product.objects.filter(public_id=item["product"]).first()
            if product is None:
                results.append({**ref, "ok": False, "error": "not_found"})
                continue
            try:
                with transaction.atomic():
                    translate.approve("product", product.pk, item["language"], item["group"], user=request.user)
                    audit.record(
                        "translations.approved", request=request, target=product, language=item["language"], bulk=True
                    )
                results.append({**ref, "ok": True})
            except (TranslationValidationError, PermissionDenied) as exc:
                results.append({**ref, "ok": False, "error": getattr(exc, "code", "permission_denied")})
        return Response({"requested": len(results), "approved": sum(r["ok"] for r in results), "results": results})


class TranslationLanguagesView(StaffView):
    @extend_schema(tags=TAG, summary="Supported languages with translation counts (read-only)", responses={200: dict})
    def get(self, request):
        by = {}
        for r in ProductTranslation.objects.order_by().values("language", "status").annotate(n=Count("pk")):
            by.setdefault(r["language"], {})[r["status"]] = r["n"]
        sources = {
            r["source_language"]: r["n"]
            for r in Product.objects.order_by().values("source_language").annotate(n=Count("pk"))
        }
        total = Product.objects.count()
        return Response(
            {
                "languages": [
                    {
                        "code": code,
                        "primary": code == "fa",
                        "products_with_this_source_language": sources.get(code, 0),
                        "translations_by_status": by.get(code, {}),
                        "products_missing": total - sum(by.get(code, {}).values()),
                    }
                    for code in SUPPORTED_LANGUAGES
                ],
                "note": "The set of languages is defined in code (apps/common/languages.py); enabling another language is a deployment change.",
            }
        )


class TranslationHistoryView(StaffView):
    @extend_schema(tags=TAG, summary="Audit trail of one translation", responses={200: dict})
    def get(self, request, id, language):
        _language(language)
        product = _product(id)
        events = (
            AuditLog.objects.filter(target_type="product", target_id=str(product.public_id))
            .filter(Q(action__startswith="translations.") | Q(action="catalog.product.translation_saved"))
            .order_by("-created_at", "-id")[:300]
        )
        rows = [
            {
                "at": e.created_at,
                "action": e.action,
                "actor_id": str(e.actor_public_id) if e.actor_public_id else None,
                "details": e.metadata,
            }
            for e in events
            if e.metadata.get("language") == language
        ]
        paginator = StandardPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return paginator.get_paginated_response(page)


__all__ = ["PERM"]
