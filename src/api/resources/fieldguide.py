"""Public, read-only field guide endpoints (PoC).

/v1/fieldguide/benthicattributes/  list + detail
/v1/fieldguide/growthforms/        list + detail

Detail responses have three blocks:
- mermaid:  MERMAID's own values
- external: verified external refs only, grouped by source, with citation and link back
- images:   approved external images (whole-image) and a few confirmed-annotation photos
            from the public open data bucket (point-based)
"""

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import CharField, Count, Exists, OuterRef, Prefetch, Subquery
from django.db.models.functions import MD5, Cast, Coalesce
from django_filters import BaseInFilter, CharFilter
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, serializers, viewsets
from rest_framework.permissions import AllowAny

from ..models import (
    Annotation,
    AttributeExternalRef,
    BenthicAttribute,
    BenthicAttributeGrowthFormLifeHistory,
    ExternalImage,
    GrowthForm,
    ObsBenthicPhotoQuadrat,
    Project,
)
from .base import BaseAPIFilterSet, NullableUUIDFilter, StandardResultPagination

MERMAID_IMAGES_PER_ATTRIBUTE = 6
SOURCE_LABELS = {"worms": "WoRMS", "fishbase": "FishBase"}


def open_data_image_urls(image):
    # Unsigned URLs: non-test images live in the image bucket the classification code chose
    # (image_bucket), which in prod is the public open data bucket.
    base = f"https://{image.image_bucket}.s3.amazonaws.com/{settings.IMAGE_S3_PATH}"
    return (
        f"{base}{image.image.name}",
        f"{base}{image.thumbnail.name}" if image.thumbnail else None,
    )


def mermaid_annotation_images(limit=MERMAID_IMAGES_PER_ATTRIBUTE, **annotation_filter):
    """A few confirmed points, spread across projects and growth forms, from submitted photos in
    non-test projects (stored in the public image bucket). Deterministic order."""
    project_path = ObsBenthicPhotoQuadrat.project_lookup
    public_obs = ObsBenthicPhotoQuadrat.objects.filter(
        image=OuterRef("point__image"), **{f"{project_path}__status__gt": Project.TEST}
    )
    qs = (
        Annotation.objects.filter(is_confirmed=True, **annotation_filter)
        .filter(Exists(public_obs))
        .annotate(
            project_id=public_obs.values(f"{project_path}__id")[:1],
            project_name=public_obs.values(f"{project_path}__name")[:1],
        )
        .select_related("point__image", "benthic_attribute", "growth_form")
        .order_by(MD5(Cast("id", CharField())))
    )
    eligible = qs.count()

    # Round-robin over (project, growth form) so one big project doesn't fill the list.
    picked, seen_images, buckets = [], set(), {}
    for a in qs[:300]:
        buckets.setdefault((a.project_id, a.growth_form_id), []).append(a)
    while len(picked) < limit and any(buckets.values()):
        for key in list(buckets):
            if not buckets[key]:
                continue
            a = buckets[key].pop(0)
            if a.point.image_id in seen_images:
                continue
            seen_images.add(a.point.image_id)
            picked.append(a)
            if len(picked) >= limit:
                break

    results = []
    for a in picked:
        image = a.point.image
        url, thumb = open_data_image_urls(image)
        results.append(
            {
                "type": "mermaid_annotation",
                "image_id": str(image.id),
                "image_url": url,
                "thumbnail_url": thumb,
                "width": image.original_image_width,
                "height": image.original_image_height,
                "point": {"id": str(a.point_id), "row": a.point.row, "column": a.point.column},
                "benthic_attribute": {
                    "id": str(a.benthic_attribute_id),
                    "name": a.benthic_attribute.name,
                },
                "growth_form": (
                    {"id": str(a.growth_form_id), "name": a.growth_form.name}
                    if a.growth_form_id
                    else None
                ),
                "project": {"id": str(a.project_id), "name": a.project_name},
                "credit": f"MERMAID: {a.project_name}",
            }
        )
    return {"eligible_points": eligible, "results": results}


def confirmed_point_counts(group, **annotation_filter):
    """[(instance or None, count)] of confirmed points, most first."""
    model = {"growth_form": GrowthForm, "benthic_attribute": BenthicAttribute}[group]
    rows = (
        Annotation.objects.filter(is_confirmed=True, **annotation_filter)
        .values(group)
        .annotate(n=Count("id"))
        .order_by("-n")
    )
    objs = model.objects.in_bulk([r[group] for r in rows if r[group]])
    return [(objs.get(r[group]), r["n"]) for r in rows]


def _absolute(request, url):
    if url and url.startswith("/") and request is not None:
        return request.build_absolute_uri(url)
    return url


def published_images(require_verified_ref=True):
    """Approved, downloaded images. For taxa, also only those whose source ref is verified."""
    qs = ExternalImage.objects.filter(status=ExternalImage.APPROVED).exclude(image="")
    if require_verified_ref:
        qs = qs.filter(
            Exists(
                AttributeExternalRef.objects.filter(
                    content_type=OuterRef("content_type"),
                    object_id=OuterRef("object_id"),
                    source=OuterRef("source"),
                    status=AttributeExternalRef.VERIFIED,
                )
            )
        )
    return qs


def external_images(obj, request=None, require_verified_ref=True):
    imgs = (
        published_images(require_verified_ref)
        .filter(content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk)
        .order_by("created_on")
    )
    out = []
    for img in imgs:
        meta = img.metadata or {}
        out.append(
            {
                "type": "external",
                "id": str(img.id),
                "source": img.source,
                "source_label": SOURCE_LABELS.get(img.source, img.source),
                "image_url": _absolute(request, img.image.url),
                "screen_url": (
                    _absolute(request, img.image_screen.url) if img.image_screen else None
                ),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "title": meta.get("title", ""),
                "author": img.author,
                "licence": img.licence,
                "licence_url": meta.get("licence_url", ""),
                "credit": img.credit,
                "source_page_url": img.source_page_url,
                "content_hash": img.content_hash,
            }
        )
    return out


def external_refs(obj):
    """Verified refs only, keyed by source."""
    refs = AttributeExternalRef.objects.filter(
        content_type=ContentType.objects.get_for_model(obj),
        object_id=obj.pk,
        status=AttributeExternalRef.VERIFIED,
    ).exclude(match_type=AttributeExternalRef.NONE)
    out = {}
    for ref in refs:
        payload = ref.cached_payload or {}
        record = payload.get("record") or {}
        block = {
            "source_label": SOURCE_LABELS.get(ref.source, ref.source),
            "external_id": ref.external_id,
            "name": ref.external_name,
            "authority": record.get("authority"),
            "rank": record.get("rank"),
            "match_type": ref.match_type,
            "matched_name": (payload.get("matched_record") or {}).get("scientificname"),
            "url": payload.get("url"),
            "citation": payload.get("citation"),
            "last_synced": ref.last_synced,
            "verified_on": ref.verified_on,
        }
        if payload.get("algaebase_sourced"):
            # AlgaeBase content is excluded from WoRMS's licence: link only until its terms
            # are checked.
            block.update(link_only=True, link_only_reason="Taxonomic data sourced from AlgaeBase")
        else:
            block.update(
                link_only=False,
                classification=[
                    c for c in payload.get("classification") or [] if c.get("rank") != "Superdomain"
                ],
                vernacular_names=[
                    {"name": v.get("vernacular"), "language": v.get("language")}
                    for v in payload.get("vernaculars") or []
                ],
                distribution=sorted(
                    {
                        d.get("locality")
                        for d in payload.get("distributions") or []
                        if d.get("locality")
                    }
                ),
                attributes=[
                    {"type": a.get("measurementType"), "value": a.get("measurementValue")}
                    for a in payload.get("attributes") or []
                ],
            )
        out[ref.source] = block
    return out


def _ref(obj):
    return {"id": str(obj.pk), "name": obj.name} if obj else None


# ---- Benthic attributes ---------------------------------------------------------------------


class FieldGuideBenthicAttributeListSerializer(serializers.ModelSerializer):
    parent = serializers.SerializerMethodField()
    top_level_category = serializers.SerializerMethodField()
    has_description = serializers.SerializerMethodField()
    external_sources = serializers.SerializerMethodField()
    external_image_count = serializers.IntegerField(source="external_image_count_")

    class Meta:
        model = BenthicAttribute
        fields = [
            "id",
            "name",
            "parent",
            "top_level_category",
            "has_description",
            "external_sources",
            "external_image_count",
            "updated_on",
        ]

    def get_parent(self, obj):
        return _ref(obj.parent)

    def get_top_level_category(self, obj):
        lineage = self.context["lineage"](obj)
        return _ref(lineage[-1] if lineage else obj)

    def get_has_description(self, obj):
        return bool(obj.description)

    def get_external_sources(self, obj):
        return sorted(r.source for r in obj.verified_refs_)


class FieldGuideBenthicAttributeDetailSerializer(serializers.ModelSerializer):
    mermaid = serializers.SerializerMethodField()
    external = serializers.SerializerMethodField()
    images = serializers.SerializerMethodField()

    class Meta:
        model = BenthicAttribute
        fields = ["id", "name", "mermaid", "external", "images"]

    def get_mermaid(self, obj):
        lineage = self.context["lineage"](obj)
        gf_lh = BenthicAttributeGrowthFormLifeHistory.objects.filter(attribute=obj).select_related(
            "growth_form", "life_history"
        )
        return {
            "name": obj.name,
            "parents": [_ref(p) for p in lineage],  # nearest first
            "top_level_category": _ref(lineage[-1] if lineage else obj),
            "children": [_ref(c) for c in obj.children.order_by("name")],
            "growth_forms_in_confirmed_points": [
                {"growth_form": _ref(gf) if gf else None, "points": n}
                for gf, n in confirmed_point_counts(benthic_attribute=obj, group="growth_form")
            ],
            "regions": sorted(r.name for r in obj.regions.all()),
            "life_histories": sorted(lh.name for lh in obj.life_histories.all()),
            "growth_form_life_histories": [
                {"growth_form": _ref(x.growth_form), "life_history": _ref(x.life_history)}
                for x in gf_lh
            ],
            "notes": obj.notes,
            "description": obj.description,
            "updated_on": obj.updated_on,
        }

    def get_external(self, obj):
        return external_refs(obj)

    def get_images(self, obj):
        return {
            "external": external_images(obj, self.context.get("request")),
            "mermaid": mermaid_annotation_images(benthic_attribute=obj),
        }


class FieldGuideBenthicAttributeFilterSet(BaseAPIFilterSet):
    parent = NullableUUIDFilter(field_name="parent")
    region = BaseInFilter(field_name="regions", lookup_expr="in")
    name = CharFilter(field_name="name", lookup_expr="iexact")

    class Meta:
        model = BenthicAttribute
        fields = ["parent", "region", "name"]


class FieldGuideViewSetMixin:
    permission_classes = [AllowAny]
    authentication_classes = []  # public: never fail on a bad or expired token
    pagination_class = StandardResultPagination
    filter_backends = (DjangoFilterBackend, filters.SearchFilter)
    lookup_value_regex = (
        r"[0-9a-fA-F]{8}\-[0-9a-fA-F]{4}\-[0-9a-fA-F]{4}\-[0-9a-fA-F]{4}\-[0-9a-fA-F]{12}"
    )


class FieldGuideBenthicAttributeViewSet(FieldGuideViewSetMixin, viewsets.ReadOnlyModelViewSet):
    filterset_class = FieldGuideBenthicAttributeFilterSet
    search_fields = ["name"]

    def get_serializer_class(self):
        if self.action == "retrieve":
            return FieldGuideBenthicAttributeDetailSerializer
        return FieldGuideBenthicAttributeListSerializer

    def get_queryset(self):
        return (
            BenthicAttribute.objects.select_related("parent")
            .prefetch_related(
                Prefetch(
                    "external_refs",
                    queryset=AttributeExternalRef.objects.filter(
                        status=AttributeExternalRef.VERIFIED
                    ).exclude(match_type=AttributeExternalRef.NONE),
                    to_attr="verified_refs_",
                )
            )
            .annotate(
                external_image_count_=Coalesce(
                    Subquery(
                        published_images()
                        .filter(
                            content_type=ContentType.objects.get_for_model(BenthicAttribute),
                            object_id=OuterRef("pk"),
                        )
                        .order_by()
                        .values("object_id")
                        .annotate(n=Count("id"))
                        .values("n")
                    ),
                    0,
                )
            )
            .order_by("name")
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        parents = dict(BenthicAttribute.objects.values_list("id", "parent_id"))
        by_id = {}

        def lineage(obj):
            if not by_id:
                by_id.update({ba.pk: ba for ba in BenthicAttribute.objects.only("id", "name")})
            chain, pid = [], parents.get(obj.pk)
            while pid:
                chain.append(by_id[pid])
                pid = parents.get(pid)
            return chain

        ctx["lineage"] = lineage
        return ctx


# ---- Growth forms ---------------------------------------------------------------------------


class FieldGuideGrowthFormListSerializer(serializers.ModelSerializer):
    has_description = serializers.SerializerMethodField()

    class Meta:
        model = GrowthForm
        fields = ["id", "name", "has_description", "updated_on"]

    def get_has_description(self, obj):
        return bool(obj.description)


class FieldGuideGrowthFormDetailSerializer(serializers.ModelSerializer):
    mermaid = serializers.SerializerMethodField()
    images = serializers.SerializerMethodField()

    class Meta:
        model = GrowthForm
        fields = ["id", "name", "mermaid", "images"]

    def get_mermaid(self, obj):
        return {
            "name": obj.name,
            "description": obj.description,
            "top_benthic_attributes_in_confirmed_points": [
                {"benthic_attribute": _ref(ba), "points": n}
                for ba, n in confirmed_point_counts(growth_form=obj, group="benthic_attribute")[:20]
            ],
            "updated_on": obj.updated_on,
        }

    def get_images(self, obj):
        return {
            # Growth forms aren't taxa and have no refs: approval alone publishes their images.
            "external": external_images(
                obj, self.context.get("request"), require_verified_ref=False
            ),
            "mermaid": mermaid_annotation_images(growth_form=obj),
        }


class FieldGuideGrowthFormViewSet(FieldGuideViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = GrowthForm.objects.order_by("name")
    search_fields = ["name"]

    def get_serializer_class(self):
        if self.action == "retrieve":
            return FieldGuideGrowthFormDetailSerializer
        return FieldGuideGrowthFormListSerializer
