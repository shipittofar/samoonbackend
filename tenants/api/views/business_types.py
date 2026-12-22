"""Business types and their categories.

Everyone:    GET    /api/public/business-types/                      active ones, named in the request language
                                                                 (?include_inactive=1 adds disabled ones)
Superusers, under /api/superadmin/ (every answer but a 4xx is the whole list, all languages):
             GET    business-types/
             POST   business-types/                              {names, category_labels, icon, is_active, slug?}
             PATCH  business-types/<id>/
             DELETE business-types/<id>/                         only one a superuser added, and not in use
             POST   business-types/reorder/                      {"ids": [...]} in the new order
             POST   business-types/translate/                    {"ids": [...]?, "country"?} AI fills empty languages
             POST   business-types/<id>/categories/              {names, is_active}
             POST   business-types/<id>/categories/reorder/      {"ids": [...]}
             PATCH  business-categories/<id>/
             DELETE business-categories/<id>/                    409 {code: "in_use", usage} when a business has it;
                                                                 ?replace_with=<id> moves them to that one first
"""
from __future__ import annotations

from collections import Counter

from django.db import transaction
from django.db.models import Count, Max
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from superadmin.api.permissions import IsPlatformSuperuser
from tenants import categories as service
from tenants.amenities import TranslationUnavailable
from tenants.constants.business_type import BUSINESS_TYPE_VALUES
from tenants.models import BusinessCategory, BusinessTypeRecord, Tenant


@extend_schema(tags=["Tenant - Tenant"], summary="Business types with their categories")
class BusinessTypesPublicView(APIView):
    permission_classes = (AllowAny,)
    authentication_classes: list = []

    def get(self, request):
        include_inactive = request.query_params.get("include_inactive") in ("1", "true")
        return Response(service.public_catalog(include_inactive=include_inactive))


def _list() -> list[dict]:
    businesses = Counter(
        slug for types in Tenant.objects.values_list("business_types", flat=True) for slug in types or []
    )
    grouped: dict[int, list] = {}
    for c in BusinessCategory.objects.order_by("sort_order", "slug").annotate(
        n_businesses=Count("tenant_links", distinct=True),
        n_branches=Count("branch_links", distinct=True),
        n_requests=Count("request_links", distinct=True),
    ):
        grouped.setdefault(c.business_type_id, []).append({
            "id": c.id, "slug": c.slug, "names": dict(c.names or {}),
            "missing": service.missing_languages(c.names), "is_active": c.is_active, "sort_order": c.sort_order,
            "usage": {"businesses": c.n_businesses, "branches": c.n_branches, "requests": c.n_requests},
        })
    return [
        {
            "id": t.id, "slug": t.slug, "names": dict(t.names or {}), "category_labels": dict(t.category_labels or {}),
            "missing": sorted({*service.missing_languages(t.names), *service.missing_languages(t.category_labels)}),
            "icon": t.icon, "is_active": t.is_active, "sort_order": t.sort_order,
            "built_in": t.slug in BUSINESS_TYPE_VALUES, "businesses": businesses[t.slug],
            "categories": grouped.get(t.id, []),
        }
        for t in BusinessTypeRecord.objects.order_by("sort_order", "slug")
    ]


def _not_found() -> Response:
    return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)


def _in_use(usage: dict, detail: str) -> Response:
    return Response({"detail": detail, "code": "in_use", "usage": usage}, status=status.HTTP_409_CONFLICT)


def _next(queryset) -> int:
    last = queryset.aggregate(m=Max("sort_order"))["m"]
    return 0 if last is None else last + 1


def _reorder(queryset, ids) -> bool:
    """Put the rows in the order of ``ids``; rows left out keep their order after them."""
    if not isinstance(ids, list):
        return False
    rows = {row.pk: row for row in queryset.select_for_update()}
    order = [rows.pop(int(i)) for i in dict.fromkeys(ids) if str(i).isdigit() and int(i) in rows]
    order += sorted(rows.values(), key=lambda row: (row.sort_order, row.slug))
    for n, row in enumerate(order):
        row.sort_order = n
    queryset.model.objects.bulk_update(order, ["sort_order"])
    service.clear_cache()
    return True


class _NamesField(serializers.DictField):
    child = serializers.CharField(allow_blank=True)

    def to_internal_value(self, data):
        names = service.clean_names(super().to_internal_value(data))
        if not names:
            raise serializers.ValidationError("Give the name in at least one language.")
        return names


class BusinessTypeInputSerializer(serializers.Serializer):
    slug = serializers.SlugField(max_length=30, required=False)
    names = _NamesField()
    category_labels = _NamesField()
    icon = serializers.CharField(max_length=16, required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)

    def validate_slug(self, value):
        value = value.strip().lower().replace("-", "_")
        if self.instance is not None and value != self.instance.slug:
            raise serializers.ValidationError("The id of a business type cannot change.")
        if self.instance is None and BusinessTypeRecord.objects.filter(slug=value).exists():
            raise serializers.ValidationError("A business type with this id already exists.")
        return value

    def validate_names(self, names):
        others = BusinessTypeRecord.objects.exclude(pk=getattr(self.instance, "pk", None))
        if service.same_name(others, names):
            raise serializers.ValidationError("A business type with this name already exists.")
        return names


class CategoryInputSerializer(serializers.Serializer):
    names = _NamesField()
    is_active = serializers.BooleanField(required=False)

    def validate_names(self, names):
        others = self.context["business_type"].categories.exclude(pk=getattr(self.instance, "pk", None))
        clash = service.same_name(others, names)
        if clash:
            state = "" if clash.is_active else " It is turned off; turn it on instead."
            raise serializers.ValidationError(f"This business type already has this category.{state}")
        return names


class _SuperuserView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]


@extend_schema(tags=["Superadmin - Catalog"], summary="Business types and categories")
class BusinessTypeListView(_SuperuserView):
    def get(self, request):
        return Response(_list())

    def post(self, request):
        body = BusinessTypeInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = dict(body.validated_data)
        if not data.get("slug"):
            taken = set(BusinessTypeRecord.objects.values_list("slug", flat=True))
            slug = service.make_slug(data["names"], taken, "business", 26).replace("-", "_")
            data["slug"] = service.make_slug({"en": slug}, taken, slug, 26)
        BusinessTypeRecord.objects.create(sort_order=_next(BusinessTypeRecord.objects), **data)
        return Response(_list(), status=status.HTTP_201_CREATED)


@extend_schema(tags=["Superadmin - Catalog"], summary="Edit or remove a business type")
class BusinessTypeDetailView(_SuperuserView):
    def patch(self, request, type_id: int):
        record = BusinessTypeRecord.objects.filter(pk=type_id).first()
        if record is None:
            return _not_found()
        body = BusinessTypeInputSerializer(record, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(record, field, value)
        record.save()
        return Response(_list())

    @transaction.atomic
    def delete(self, request, type_id: int):
        record = BusinessTypeRecord.objects.select_for_update().filter(pk=type_id).first()
        if record is None:
            return _not_found()
        if record.slug in BUSINESS_TYPE_VALUES:
            return Response(
                {"detail": "A built-in business type can be turned off, not deleted.", "code": "built_in"},
                status=status.HTTP_409_CONFLICT,
            )
        usage = service.type_usage(record)
        if usage or any(sum(service.usage(c).values()) for c in record.categories.all()):
            return _in_use(usage, "This business type is in use. Turn it off instead.")
        record.categories.all().delete()
        record.delete()
        return Response(_list())


@extend_schema(tags=["Superadmin - Catalog"], summary="Put business types in a new order")
class BusinessTypeReorderView(_SuperuserView):
    @transaction.atomic
    def post(self, request):
        if not _reorder(BusinessTypeRecord.objects.all(), request.data.get("ids")):
            return Response({"ids": "Send the ids in their new order."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_list())


@extend_schema(tags=["Superadmin - Catalog"], summary="Fill empty type and category languages with AI")
class BusinessTypeTranslateView(_SuperuserView):
    def post(self, request):
        records = BusinessTypeRecord.objects.all()
        ids = request.data.get("ids")
        if isinstance(ids, list) and ids:
            records = records.filter(pk__in=[i for i in ids if str(i).isdigit()])
        try:
            changed = service.translate_missing(list(records), country=str(request.data.get("country") or ""))
        except TranslationUnavailable as exc:
            return Response({"detail": exc.message, "code": exc.code}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"translated": changed, "results": _list()})


@extend_schema(tags=["Superadmin - Catalog"], summary="Add a category to a business type")
class CategoryCreateView(_SuperuserView):
    def post(self, request, type_id: int):
        record = BusinessTypeRecord.objects.filter(pk=type_id).first()
        if record is None:
            return _not_found()
        body = CategoryInputSerializer(data=request.data, context={"business_type": record})
        body.is_valid(raise_exception=True)
        order = _next(record.categories)
        slug = service.make_slug(
            body.validated_data["names"], set(record.categories.values_list("slug", flat=True)),
            f"category-{order + 1}", 60,
        )
        BusinessCategory.objects.create(business_type=record, slug=slug, sort_order=order, **body.validated_data)
        return Response(_list(), status=status.HTTP_201_CREATED)


@extend_schema(tags=["Superadmin - Catalog"], summary="Put a type's categories in a new order")
class CategoryReorderView(_SuperuserView):
    @transaction.atomic
    def post(self, request, type_id: int):
        if not _reorder(BusinessCategory.objects.filter(business_type_id=type_id), request.data.get("ids")):
            return Response({"ids": "Send the ids in their new order."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_list())


@extend_schema(tags=["Superadmin - Catalog"], summary="Edit or remove a category")
class CategoryDetailView(_SuperuserView):
    def patch(self, request, category_id: int):
        category = BusinessCategory.objects.select_related("business_type").filter(pk=category_id).first()
        if category is None:
            return _not_found()
        body = CategoryInputSerializer(
            category, data=request.data, partial=True, context={"business_type": category.business_type},
        )
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(category, field, value)
        category.save()
        return Response(_list())

    @transaction.atomic
    def delete(self, request, category_id: int):
        category = BusinessCategory.objects.select_for_update().filter(pk=category_id).first()
        if category is None:
            return _not_found()
        target, wanted = None, request.query_params.get("replace_with")
        if wanted:
            target = BusinessCategory.objects.filter(
                pk=wanted if wanted.isdigit() else None, business_type_id=category.business_type_id,
            ).exclude(pk=category.pk).first()
            if target is None:
                return Response(
                    {"replace_with": ["Choose another category of the same business type."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        usage = service.usage(category)
        if target is None and any(usage.values()):
            return _in_use(usage, "Businesses have this category. Choose a replacement or turn it off.")
        service.replace_and_delete(category, target)
        return Response(_list())
