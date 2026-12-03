"""Staff catalogue management. Requires `accounts.catalog_manage` (Product Manager / Super Admin); audited."""

from django.db import transaction
from django.db.models import Count, DecimalField, IntegerField, Max, Min, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework import status as http
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasStaffPermission, IsStaff
from apps.accounts.views.base import NoStoreMixin
from apps.audit import services as audit
from apps.audit.models import AuditLog
from apps.common.api.pagination import StandardPagination
from apps.common.exceptions import Conflict, DomainError
from apps.common.languages import SUPPORTED_LANGUAGES
from apps.inventory.models import InventoryItem
from apps.product_sources.models import ProductSource

from .. import serializers as s
from ..models import (
    Product,
    ProductImage,
    ProductStatus,
    ProductTranslation,
    ProductVariant,
    TranslationStatus,
    VariantPrice,
)
from ..services import images as image_service
from ..services import publishing
from ..services import variants as variant_service

PERM = "accounts.catalog_manage"
TAG = ["staff"]


class StaffCatalogView(NoStoreMixin, APIView):
    permission_classes = [IsAuthenticated, IsStaff, HasStaffPermission]
    required_permissions = {m: PERM for m in ("GET", "POST", "PUT", "PATCH", "DELETE")}


def _get_product(public_id) -> Product:
    product = Product.objects.select_related("brand", "category").filter(public_id=public_id).first()
    if product is None:
        raise NotFound()
    return product


def _file_url(request, field):
    if not field:
        return None
    url = field.url
    return url if url.startswith("http") else request.build_absolute_uri(url)


def _variant_out(v: ProductVariant) -> dict:
    price = getattr(v, "price", None)
    availability = getattr(v, "availability", None)
    opts = {o.attribute.code: o.option.code for o in v.options.all()}
    return {
        "id": str(v.public_id),
        "sku": v.sku,
        "fulfillment_type": v.fulfillment_type,
        "source": v.source.code,
        "size": opts.get("size"),
        "color": opts.get("color"),
        "is_active": v.is_active,
        "price": None
        if price is None
        else {
            "original_amount": str(price.original_amount),
            "original_currency": price.original_currency,
            "list_irr": str(price.list_irr),
            "final_irr": str(price.final_irr),
            "discount_percent": str(price.discount_percent),
            "origin": price.origin,
        },
        "availability": availability.status if availability else None,
        # Inventory (direct-inventory variants). Read from the prefetched rows: no query per variant.
        "stock": _stock(v),
    }


def _stock(v: ProductVariant) -> dict | None:
    items = list(v.inventory_items.all())
    if not items:
        return None
    on_hand, reserved = sum(i.on_hand for i in items), sum(i.reserved for i in items)
    safety = sum(i.safety_stock for i in items)
    return {"on_hand": on_hand, "reserved": reserved, "safety_stock": safety, "sellable": max(on_hand - reserved - safety, 0)}


def translation_overview(product: Product) -> dict:
    """Per supported language: the row's status (or `missing`). Uses prefetched translations."""
    rows = {t.language: t for t in product.translations.all()}
    return {
        lang: ("source" if lang == product.source_language and lang in rows else rows[lang].status if lang in rows else "missing")
        for lang in SUPPORTED_LANGUAGES
    }


def product_out(request, product: Product) -> dict:
    variants = product.variants.select_related("source", "price", "availability").prefetch_related(
        "options__attribute", "options__option", "inventory_items"
    )
    return {
        "id": str(product.public_id),
        "slug": product.slug,
        "status": product.status,
        "brand": product.brand.slug,
        "category": product.category.slug,
        "source_language": product.source_language,
        "new_until": product.new_until,
        "manufacturer_model_code": product.manufacturer_model_code,
        "translations": {
            t.language: {
                "name": t.name,
                "short_description": t.short_description,
                "description": t.description,
                "origin": t.origin,
                "status": t.status,
            }
            for t in product.translations.all()
        },
        "translation_overview": translation_overview(product),
        "variants": [_variant_out(v) for v in variants],
        "images": [
            {
                "id": str(i.public_id),
                "url": _file_url(request, i.image),
                "thumbnail_url": _file_url(request, i.thumbnail),
                "alt": i.alt,
                "sort_order": i.sort_order,
                "rights": i.rights,
                "source": i.source.code if i.source else None,
                "attribution": i.attribution,
                "is_published": i.is_published,
            }
            for i in product.images.select_related("source").order_by("sort_order", "id")
        ],
        "publish_blockers": publishing.publish_blockers(product) if product.status != ProductStatus.ACTIVE else [],
        "created_at": product.created_at,
        "updated_at": product.updated_at,
    }


def _upsert_translations(product: Product, translations: dict, actor=None) -> None:
    """
    Save translations typed by staff. Approval is a separate decision (`translations_approve`): an editor cannot mark
    text as approved (origin `source` means approved), and cannot replace an already approved translation.
    `actor=None` is a system path.
    """
    can_approve = actor is None or actor.has_perm("accounts.translations_approve")
    for language, data in translations.items():
        if language not in SUPPORTED_LANGUAGES:
            raise DomainError(
                "Unsupported language.",
                code="validation_error",
                fields={"translations": [f"Unsupported language '{language}'."]},
            )
        origin = data.get("origin", "human")
        if origin == "source" and not can_approve:
            raise PermissionDenied("Only a translation approver can mark text as approved.", "permission_denied")
        existing = ProductTranslation.objects.filter(product=product, language=language).first()
        if existing is not None and existing.status == TranslationStatus.APPROVED and not can_approve:
            raise PermissionDenied("Only a translation approver can replace an approved translation.", "permission_denied")
        ProductTranslation.objects.update_or_create(
            product=product,
            language=language,
            defaults={
                **{k: v for k, v in data.items() if k != "origin"},
                "origin": origin,
                "status": TranslationStatus.HUMAN
                if origin == "human"
                else TranslationStatus.MACHINE
                if origin == "machine"
                else TranslationStatus.APPROVED,
            },
        )


def _variant_product():
    from django.db.models import F

    return F("variant__product")


def _display_name(product: Product) -> str:
    rows = {t.language: t for t in product.translations.all()}
    row = rows.get(product.source_language) or next(iter(rows.values()), None)
    return row.name if row else ""


def _sq(queryset, expression, output_field):
    """Scalar subquery `SELECT agg(expression) ... GROUP BY product` for the outer product (no join fan-out)."""
    inner = queryset.order_by().values("product").annotate(_v=expression).values("_v")
    return Subquery(inner, output_field=output_field)


PRODUCT_SORTS = {"created_at": "created_at", "updated_at": "updated_at", "slug": "slug", "status": "status", "price": "price_min"}


class StaffProductListCreateView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        operation_id="staff_products_list",
        description=(
            "Filters: status, q (slug / SKU / name), brand (slug), category (slug), source (variant source code), "
            "missing_translation=true|false, ordering=created_at|updated_at|slug|status|price (prefix - for descending)."
        ),
    )
    def get(self, request):
        params = request.query_params
        variants = ProductVariant.objects.filter(product=OuterRef("pk"), is_active=True)
        qs = (
            Product.objects.select_related("brand", "category")
            .prefetch_related("translations")
            .annotate(
                active_variants=Coalesce(
                    Subquery(variants.order_by().values("product").annotate(_c=Count("pk")).values("_c"), output_field=IntegerField()),
                    Value(0),
                ),
                price_min=Subquery(
                    variants.filter(price__isnull=False).order_by().values("product").annotate(_v=Min("price__final_irr")).values("_v"),
                    output_field=DecimalField(max_digits=18, decimal_places=0),
                ),
                price_max=Subquery(
                    variants.filter(price__isnull=False).order_by().values("product").annotate(_v=Max("price__final_irr")).values("_v"),
                    output_field=DecimalField(max_digits=18, decimal_places=0),
                ),
                on_hand=Coalesce(
                    _sq(InventoryItem.objects.filter(variant__product=OuterRef("pk")).annotate(product=_variant_product()), Sum("on_hand"), IntegerField()),
                    Value(0),
                ),
                reserved=Coalesce(
                    _sq(InventoryItem.objects.filter(variant__product=OuterRef("pk")).annotate(product=_variant_product()), Sum("reserved"), IntegerField()),
                    Value(0),
                ),
            )
        )
        status = params.get("status")
        if status:
            if status not in ProductStatus.values:
                raise DomainError("Unknown status.", code="invalid_filter", fields={"status": ["Unknown status."]})
            qs = qs.filter(status=status)
        q = params.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(slug__icontains=q.lower())
                | Q(pk__in=ProductVariant.objects.filter(sku__iexact=q).values("product_id"))
                | Q(pk__in=ProductTranslation.objects.filter(name__icontains=q).values("product_id"))
            )
        if params.get("brand"):
            qs = qs.filter(brand__slug=params["brand"])
        if params.get("category"):
            qs = qs.filter(category__slug=params["category"])
        if params.get("source"):
            qs = qs.filter(pk__in=ProductVariant.objects.filter(source__code=params["source"]).values("product_id"))
        missing = params.get("missing_translation")
        if missing in ("true", "false"):
            complete = Q(
                pk__in=ProductTranslation.objects.values("product_id")
                .annotate(n=Count("language", distinct=True))
                .filter(n__gte=len(SUPPORTED_LANGUAGES))
                .values("product_id")
            )
            qs = qs.exclude(complete) if missing == "true" else qs.filter(complete)
        elif missing:
            raise DomainError("`missing_translation` must be true or false.", code="invalid_filter", fields={"missing_translation": ["Use true or false."]})
        ordering = params.get("ordering", "-created_at")
        field = PRODUCT_SORTS.get(ordering.lstrip("-"))
        if field is None:
            raise DomainError("Unknown ordering.", code="invalid_filter", fields={"ordering": [f"Use one of {', '.join(PRODUCT_SORTS)}."]})
        qs = qs.order_by(("-" if ordering.startswith("-") else "") + field, "-id")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        rows = [
            {
                "id": str(p.public_id),
                "slug": p.slug,
                "status": p.status,
                "brand": p.brand.slug,
                "category": p.category.slug,
                "updated_at": p.updated_at,
                "name": _display_name(p),
                "active_variants": p.active_variants,
                "price_irr": None if p.price_min is None else {"min": str(p.price_min), "max": str(p.price_max)},
                "stock": {"on_hand": p.on_hand, "reserved": p.reserved},
                "translation_overview": translation_overview(p),
            }
            for p in page
        ]
        return paginator.get_paginated_response(rows)

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffProductWriteSerializer,
        operation_id="staff_products_create",
    )
    @transaction.atomic
    def post(self, request):
        ser = s.StaffProductWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        if Product.objects.filter(slug=data["slug"]).exists():
            raise Conflict("Slug already in use.", code="slug_exists", fields={"slug": ["Already in use."]})
        product = Product(
            slug=data["slug"],
            brand=data["brand"],
            category=data["category"],
            source_language=data.get("source_language", "fa"),
            new_until=data.get("new_until"),
            manufacturer_model_code=data.get("manufacturer_model_code", ""),
        )
        from django.core.exceptions import ValidationError

        try:
            product.save()
        except ValidationError as exc:
            raise DomainError("Invalid product.", code="validation_error", fields=exc.message_dict) from exc
        _upsert_translations(product, data.get("translations", {}), request.user)
        audit.record("catalog.product.created", request=request, actor=request.user, target=product, slug=product.slug)
        return Response(product_out(request, product), status=http.HTTP_201_CREATED)


class StaffProductDetailView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_product_detail")
    def get(self, request, id):
        return Response(product_out(request, _get_product(id)))

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffProductWriteSerializer,
        operation_id="staff_product_update",
    )
    @transaction.atomic
    def patch(self, request, id):
        product = _get_product(id)
        ser = s.StaffProductWriteSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        for field in ("brand", "category", "source_language", "new_until", "manufacturer_model_code"):
            if field in data:
                setattr(product, field, data[field])
        if "slug" in data and data["slug"] != product.slug:
            if Product.objects.filter(slug=data["slug"]).exclude(pk=product.pk).exists():
                raise Conflict("Slug already in use.", code="slug_exists", fields={"slug": ["Already in use."]})
            product.slug = data["slug"]
        product.save()
        _upsert_translations(product, data.get("translations", {}), request.user)
        audit.record(
            "catalog.product.updated", request=request, actor=request.user, target=product, fields=sorted(data)
        )
        return Response(product_out(request, product))


class StaffProductStatusView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT, tags=TAG, request=s.StaffStatusSerializer, operation_id="staff_product_status"
    )
    @audit.atomic_action
    def post(self, request, id):
        product = _get_product(id)
        ser = s.StaffStatusSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        before = product.status
        publishing.change_status(product, ser.validated_data["status"], actor=request.user)
        audit.record(
            "catalog.product.status_changed",
            request=request,
            actor=request.user,
            target=product,
            before=before,
            after=product.status,
        )
        return Response(product_out(request, product))


class StaffProductTranslationView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffTranslationInputSerializer,
        operation_id="staff_product_translation_put",
    )
    @audit.atomic_action
    def put(self, request, id, language):
        product = _get_product(id)
        ser = s.StaffTranslationInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        _upsert_translations(product, {language: dict(ser.validated_data)}, request.user)
        audit.record(
            "catalog.product.translation_saved", request=request, actor=request.user, target=product, language=language
        )
        return Response(product_out(request, product))


def _price_snapshot(variant: ProductVariant) -> dict | None:
    price = VariantPrice.objects.filter(variant=variant).first()
    if price is None:
        return None
    return {
        "original_amount": str(price.original_amount),
        "original_currency": price.original_currency,
        "list_irr": str(price.list_irr),
        "final_irr": str(price.final_irr),
    }


class StaffVariantCreateView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffVariantWriteSerializer,
        operation_id="staff_variant_create",
    )
    @audit.atomic_action
    def post(self, request, id):
        product = _get_product(id)
        ser = s.StaffVariantWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        variant = variant_service.create_variant(product, ser.validated_data, actor=request.user)
        audit.record("catalog.variant.created", request=request, actor=request.user, target=product, sku=variant.sku)
        return Response(product_out(request, product), status=http.HTTP_201_CREATED)


class StaffVariantDetailView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffVariantWriteSerializer,
        operation_id="staff_variant_update",
    )
    @audit.atomic_action
    def patch(self, request, id):
        variant = ProductVariant.objects.select_related("product", "source").filter(public_id=id).first()
        if variant is None:
            raise NotFound()
        ser = s.StaffVariantWriteSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        before = _price_snapshot(variant) if ser.validated_data.get("price") else None
        variant_service.update_variant(variant, ser.validated_data, actor=request.user)
        extra = {}
        if before is not None:  # a price change is a sensitive change: keep the old and the new value
            variant.refresh_from_db()
            extra = {"price_before": before, "price_after": _price_snapshot(variant)}
        audit.record(
            "catalog.variant.updated",
            request=request,
            actor=request.user,
            target=variant.product,
            sku=variant.sku,
            fields=sorted(ser.validated_data),
            **extra,
        )
        return Response(product_out(request, _get_product(variant.product.public_id)))


class StaffImageUploadView(StaffCatalogView):
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = None

    @extend_schema(
        responses=OpenApiTypes.OBJECT, tags=TAG, request=s.StaffImageUploadSerializer, operation_id="staff_image_upload"
    )
    def post(self, request, id):
        product = _get_product(id)
        ser = s.StaffImageUploadSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        source = None
        if data.get("source"):
            source = ProductSource.objects.filter(code=data["source"]).first()
            if source is None:
                raise DomainError("Unknown source.", code="validation_error", fields={"source": ["Unknown source."]})
        upload = data["file"]
        image = image_service.add_product_image(
            product,
            upload.read(),
            rights=data["rights"],
            alt=data["alt"],
            attribution=data["attribution"],
            source=source,
            is_published=data["is_published"],
        )
        audit.record(
            "catalog.image.added",
            request=request,
            actor=request.user,
            target=product,
            image=str(image.public_id),
            rights=image.rights,
        )
        from django.core.cache import cache  # noqa: F401

        return Response(product_out(request, product), status=http.HTTP_201_CREATED)


class StaffImageReorderView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(
        responses=OpenApiTypes.OBJECT,
        tags=TAG,
        request=s.StaffImageReorderSerializer,
        operation_id="staff_image_reorder",
    )
    @audit.atomic_action
    def post(self, request, id):
        product = _get_product(id)
        ser = s.StaffImageReorderSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        image_service.reorder_images(product, ser.validated_data["order"])
        from .. import cache

        cache.bump_version()
        audit.record("catalog.image.reordered", request=request, actor=request.user, target=product)
        return Response(product_out(request, product))


class StaffImageDetailView(StaffCatalogView):
    parser_classes = [JSONParser]

    def _image(self, id) -> ProductImage:
        image = ProductImage.objects.select_related("product").filter(public_id=id).first()
        if image is None:
            raise NotFound()
        return image

    @extend_schema(
        request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_image_update"
    )
    @audit.atomic_action
    def patch(self, request, id):
        image = self._image(id)
        allowed = {"alt": str, "attribution": str, "is_published": bool}
        for key, kind in allowed.items():
            if key in request.data:
                value = request.data[key]
                if not isinstance(value, kind):
                    raise DomainError("Invalid value.", code="validation_error", fields={key: ["Invalid type."]})
                setattr(image, key, value)
        image.save()
        audit.record(
            "catalog.image.updated",
            request=request,
            actor=request.user,
            target=image.product,
            image=str(image.public_id),
        )
        return Response(product_out(request, image.product))

    @extend_schema(responses={204: None}, tags=TAG, operation_id="staff_image_delete")
    @audit.atomic_action
    def delete(self, request, id):
        image = self._image(id)
        product = image.product
        storage_names = [n for n in (image.image.name, image.thumbnail.name if image.thumbnail else None) if n]
        storage = image.image.storage
        image.delete()
        for name in storage_names:
            storage.delete(name)
        audit.record("catalog.image.deleted", request=request, actor=request.user, target=product)
        return Response(status=http.HTTP_204_NO_CONTENT)


HISTORY_PREFIXES = ("catalog.", "translations.", "imports.")


class StaffProductHistoryView(StaffCatalogView):
    """
    Change history of one product: the audit events whose target is that product (catalogue, translation and import
    events only). Same server-side rule as the audit log: no other event types are returned here.
    """

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_product_history")
    def get(self, request, id):
        product = _get_product(id)
        condition = Q()
        for prefix in HISTORY_PREFIXES:
            condition |= Q(action__startswith=prefix)
        qs = AuditLog.objects.filter(target_type="product", target_id=str(product.public_id)).filter(condition).order_by("-created_at", "-id")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        rows = [
            {
                "at": e.created_at,
                "action": e.action,
                "actor_id": str(e.actor_public_id) if e.actor_public_id else None,
                "details": e.metadata,
            }
            for e in page
        ]
        return paginator.get_paginated_response(rows)


class BulkStatusIn(serializers.Serializer):
    ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=False, max_length=100)
    status = serializers.ChoiceField(choices=ProductStatus.choices)


class StaffProductBulkStatusView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(request=BulkStatusIn, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_products_bulk_status")
    def post(self, request):
        """
        Move up to 100 products to one status. Each product goes through the same `publishing.change_status` rules as
        the single endpoint (state machine, publish blockers, `products_publish`) and is audited; failures are reported
        per product and do not stop the others. Activating requires `products_publish` for the whole request.
        """
        ser = BulkStatusIn(data=request.data)
        ser.is_valid(raise_exception=True)
        target = ser.validated_data["status"]
        if target == ProductStatus.ACTIVE and not request.user.has_perm(publishing.PUBLISH_PERMISSION):
            raise PermissionDenied("You do not have permission to publish products.", "permission_denied")
        ids = list(dict.fromkeys(ser.validated_data["ids"]))
        products = {p.public_id: p for p in Product.objects.select_related("brand", "category").filter(public_id__in=ids)}
        results = []
        for public_id in ids:
            product = products.get(public_id)
            if product is None:
                results.append({"id": str(public_id), "ok": False, "error": "not_found"})
                continue
            try:
                with transaction.atomic():
                    before = product.status
                    publishing.change_status(product, target, actor=request.user)
                    audit.record(
                        "catalog.product.status_changed",
                        request=request,
                        actor=request.user,
                        target=product,
                        before=before,
                        after=product.status,
                        bulk=True,
                    )
                results.append({"id": str(public_id), "ok": True, "status": product.status})
            except (DomainError, PermissionDenied) as exc:
                results.append({"id": str(public_id), "ok": False, "error": exc.get_codes() if hasattr(exc, "get_codes") else "error", "message": str(exc.detail)})
        return Response({"requested": len(ids), "succeeded": sum(r["ok"] for r in results), "results": results})
