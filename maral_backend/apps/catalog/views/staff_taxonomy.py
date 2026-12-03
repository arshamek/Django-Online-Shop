"""Staff management of brands and categories (`accounts.catalog_manage`). Nothing is deleted: items are deactivated."""

from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework import status as http
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.response import Response

from apps.audit import services as audit
from apps.brands.models import Brand, BrandTranslation
from apps.categories.models import Category, CategoryTranslation
from apps.common.api.pagination import StandardPagination
from apps.common.exceptions import Conflict, DomainError
from apps.common.languages import SUPPORTED_LANGUAGES

from ..models import Product, ProductStatus
from .staff import TAG, StaffCatalogView

LANGS = list(SUPPORTED_LANGUAGES)


def _count(queryset):
    return Coalesce(
        Subquery(
            queryset.order_by().values("pk").annotate(_c=Count("pk")).values("_c")[:1], output_field=IntegerField()
        ),
        Value(0),
    )


def _products(field):
    inner = (
        Product.objects.filter(**{field: OuterRef("pk")}).order_by().values(field).annotate(_c=Count("pk")).values("_c")
    )
    return Coalesce(Subquery(inner, output_field=IntegerField()), Value(0))


def _active_products(field):
    inner = (
        Product.objects.filter(**{field: OuterRef("pk")}, status=ProductStatus.ACTIVE)
        .order_by()
        .values(field)
        .annotate(_c=Count("pk"))
        .values("_c")
    )
    return Coalesce(Subquery(inner, output_field=IntegerField()), Value(0))


def _page(view, request, qs, row):
    paginator = StandardPagination()
    page = paginator.paginate_queryset(qs, request, view=view)
    return paginator.get_paginated_response([row(x) for x in page])


def _bool_filter(params, qs):
    value = params.get("is_active")
    if value in ("true", "false"):
        return qs.filter(is_active=(value == "true"))
    if value:
        raise DomainError(
            "`is_active` must be true or false.", code="invalid_filter", fields={"is_active": ["Use true or false."]}
        )
    return qs


# ----------------------------------------------------------------------------------------------- brands
class BrandIn(serializers.Serializer):
    slug = serializers.SlugField(max_length=80)
    name = serializers.CharField(max_length=160)
    is_active = serializers.BooleanField(required=False, default=True)
    translations = serializers.DictField(child=serializers.CharField(max_length=160), required=False)


def brand_out(b: Brand, products: int | None = None, active_products: int | None = None) -> dict:
    return {
        "id": str(b.public_id),
        "slug": b.slug,
        "name": b.name,
        "is_active": b.is_active,
        "translations": {t.language: t.name_local for t in b.translations.all()},
        "products": products,
        "active_products": active_products,
        "updated_at": b.updated_at,
    }


def _check_languages(translations: dict) -> None:
    unknown = [lang for lang in translations if lang not in LANGS]
    if unknown:
        raise DomainError(
            "Unsupported language.", code="validation_error", fields={"translations": [f"Unsupported language '{unknown[0]}'."]}
        )


def _get_brand(public_id) -> Brand:
    brand = Brand.objects.prefetch_related("translations").filter(public_id=public_id).first()
    if brand is None:
        raise NotFound()
    return brand


class BrandListCreateView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_brands_list")
    def get(self, request):
        qs = _bool_filter(request.query_params, Brand.objects.prefetch_related("translations"))
        q = request.query_params.get("q", "").strip()
        if q:
            qs = qs.filter(Q(slug__icontains=q.lower()) | Q(name__icontains=q))
        qs = qs.annotate(_n=_products("brand"), _active=_active_products("brand")).order_by("name", "id")
        return _page(self, request, qs, lambda b: brand_out(b, b._n, b._active))

    @extend_schema(request=BrandIn, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_brands_create")
    @audit.atomic_action
    def post(self, request):
        ser = BrandIn(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        _check_languages(data.get("translations", {}))
        if Brand.objects.filter(slug=data["slug"]).exists():
            raise Conflict("Slug already in use.", code="slug_exists", fields={"slug": ["Already in use."]})
        brand = Brand.objects.create(slug=data["slug"], name=data["name"].strip(), is_active=data["is_active"])
        for lang, name in data.get("translations", {}).items():
            BrandTranslation.objects.create(brand=brand, language=lang, name_local=name.strip())
        audit.record("catalog.brand.created", request=request, actor=request.user, target=brand, slug=brand.slug)
        return Response(brand_out(_get_brand(brand.public_id), 0, 0), status=http.HTTP_201_CREATED)


class BrandPatch(serializers.Serializer):
    name = serializers.CharField(max_length=160, required=False)
    is_active = serializers.BooleanField(required=False)
    translations = serializers.DictField(child=serializers.CharField(max_length=160), required=False)


class BrandDetailView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_brand_detail")
    def get(self, request, id):
        brand = _get_brand(id)
        n = Product.objects.filter(brand=brand)
        return Response(brand_out(brand, n.count(), n.filter(status=ProductStatus.ACTIVE).count()))

    @extend_schema(request=BrandPatch, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_brand_update")
    @audit.atomic_action
    def patch(self, request, id):
        brand = _get_brand(id)
        ser = BrandPatch(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        _check_languages(data.get("translations", {}))
        before = {"name": brand.name, "is_active": brand.is_active}
        if data.get("is_active") is False and brand.is_active:
            active = Product.objects.filter(brand=brand, status=ProductStatus.ACTIVE).count()
            if active:
                raise Conflict(
                    f"{active} active product(s) use this brand. Archive or move them first.",
                    code="brand_has_active_products",
                    fields={"is_active": [f"{active} active product(s) use this brand."]},
                )
        if "name" in data:
            brand.name = data["name"].strip()
        if "is_active" in data:
            brand.is_active = data["is_active"]
        brand.save()
        for lang, name in data.get("translations", {}).items():
            BrandTranslation.objects.update_or_create(brand=brand, language=lang, defaults={"name_local": name.strip()})
        audit.record(
            "catalog.brand.updated",
            request=request,
            actor=request.user,
            target=brand,
            fields=sorted(data),
            before=before,
            after={"name": brand.name, "is_active": brand.is_active},
        )
        brand = _get_brand(id)
        return Response(
            brand_out(
                brand,
                Product.objects.filter(brand=brand).count(),
                Product.objects.filter(brand=brand, status=ProductStatus.ACTIVE).count(),
            )
        )


# -------------------------------------------------------------------------------------------- categories
class CategoryTranslationIn(serializers.Serializer):
    name = serializers.CharField(max_length=160)
    description = serializers.CharField(allow_blank=True, required=False, default="")


class CategoryIn(serializers.Serializer):
    slug = serializers.SlugField(max_length=80)
    parent = serializers.SlugRelatedField(
        slug_field="slug", queryset=Category.objects.all(), required=False, allow_null=True
    )
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    is_active = serializers.BooleanField(required=False, default=True)
    translations = serializers.DictField(child=CategoryTranslationIn(), required=False)


class CategoryPatch(serializers.Serializer):
    parent = serializers.SlugRelatedField(
        slug_field="slug", queryset=Category.objects.all(), required=False, allow_null=True
    )
    sort_order = serializers.IntegerField(min_value=0, required=False)
    is_active = serializers.BooleanField(required=False)
    translations = serializers.DictField(child=CategoryTranslationIn(), required=False)


def category_out(c: Category, products: int | None = None, active_products: int | None = None) -> dict:
    return {
        "id": str(c.public_id),
        "slug": c.slug,
        "parent": c.parent.slug if c.parent_id else None,
        "depth": c.depth,
        "sort_order": c.sort_order,
        "is_active": c.is_active,
        "translations": {t.language: {"name": t.name, "description": t.description} for t in c.translations.all()},
        "products": products,
        "active_products": active_products,
        "updated_at": c.updated_at,
    }


def _get_category(public_id) -> Category:
    category = (
        Category.objects.select_related("parent").prefetch_related("translations").filter(public_id=public_id).first()
    )
    if category is None:
        raise NotFound()
    return category


def _save_category_translations(category: Category, translations: dict) -> None:
    for lang, tr in translations.items():
        CategoryTranslation.objects.update_or_create(
            category=category,
            language=lang,
            defaults={"name": tr["name"].strip(), "description": tr.get("description", "")},
        )


class CategoryListCreateView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_categories_list")
    def get(self, request):
        qs = _bool_filter(
            request.query_params, Category.objects.select_related("parent").prefetch_related("translations")
        )
        q = request.query_params.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(slug__icontains=q.lower())
                | Q(pk__in=CategoryTranslation.objects.filter(name__icontains=q).values("category_id"))
            )
        if request.query_params.get("parent"):
            qs = qs.filter(parent__slug=request.query_params["parent"])
        qs = qs.annotate(_n=_products("category"), _active=_active_products("category")).order_by("path", "id")
        return _page(self, request, qs, lambda c: category_out(c, c._n, c._active))

    @extend_schema(request=CategoryIn, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_categories_create")
    @audit.atomic_action
    def post(self, request):
        ser = CategoryIn(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        _check_languages(data.get("translations", {}))
        if Category.objects.filter(slug=data["slug"]).exists():
            raise Conflict("Slug already in use.", code="slug_exists", fields={"slug": ["Already in use."]})
        category = Category.objects.create(
            slug=data["slug"], parent=data.get("parent"), sort_order=data["sort_order"], is_active=data["is_active"]
        )
        _save_category_translations(category, data.get("translations", {}))
        audit.record(
            "catalog.category.created", request=request, actor=request.user, target=category, slug=category.slug
        )
        return Response(category_out(_get_category(category.public_id), 0, 0), status=http.HTTP_201_CREATED)


class CategoryDetailView(StaffCatalogView):
    parser_classes = [JSONParser]

    @extend_schema(responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_category_detail")
    def get(self, request, id):
        category = _get_category(id)
        n = Product.objects.filter(category=category)
        return Response(category_out(category, n.count(), n.filter(status=ProductStatus.ACTIVE).count()))

    @extend_schema(request=CategoryPatch, responses=OpenApiTypes.OBJECT, tags=TAG, operation_id="staff_category_update")
    @audit.atomic_action
    def patch(self, request, id):
        category = _get_category(id)
        ser = CategoryPatch(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        _check_languages(data.get("translations", {}))
        before = {
            "parent": category.parent.slug if category.parent_id else None,
            "sort_order": category.sort_order,
            "is_active": category.is_active,
        }
        if "parent" in data and data["parent"] is not None:
            new_parent = data["parent"]
            if new_parent.pk == category.pk or new_parent.path.startswith(category.path):
                raise DomainError(
                    "A category cannot be moved under itself or one of its own sub-categories.",
                    code="validation_error",
                    fields={"parent": ["Would create a cycle."]},
                )
        if data.get("is_active") is False and category.is_active:
            active = Product.objects.filter(category=category, status=ProductStatus.ACTIVE).count()
            active_children = Category.objects.filter(parent=category, is_active=True).count()
            if active or active_children:
                raise Conflict(
                    f"{active} active product(s) and {active_children} active sub-categories use this category.",
                    code="category_in_use",
                    fields={"is_active": ["The category is still in use."]},
                )
        for field in ("sort_order", "is_active"):
            if field in data:
                setattr(category, field, data[field])
        if "parent" in data:
            category.parent = data["parent"]
        category.save()
        _save_category_translations(category, data.get("translations", {}))
        category = _get_category(id)
        audit.record(
            "catalog.category.updated",
            request=request,
            actor=request.user,
            target=category,
            fields=sorted(data),
            before=before,
            after={
                "parent": category.parent.slug if category.parent_id else None,
                "sort_order": category.sort_order,
                "is_active": category.is_active,
            },
        )
        n = Product.objects.filter(category=category)
        return Response(category_out(category, n.count(), n.filter(status=ProductStatus.ACTIVE).count()))
