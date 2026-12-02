"""Resolve MERMAID attributes of a given type into AttributeTargets for external matching."""

import re
import uuid

from django.db.models import Q

from ..models import (
    BenthicAttribute,
    FishFamily,
    FishGenus,
    FishSpecies,
    InvertClass,
    InvertFamily,
    InvertGenus,
    InvertOrder,
    InvertSpecies,
)
from .sources.base import AttributeTarget

ATTRIBUTE_TYPES = ("benthic", "fish", "invert")

# Top-level benthic categories that are not organisms: never sent to a taxonomic source.
NON_TAXON_CATEGORIES = {"Sand", "Rubble", "Bare substrate", "Other"}

_SUFFIX_RE = re.compile(r"-(algae|coral)$", re.IGNORECASE)
_SP_RE = re.compile(r"\s+(sp|spp)\.?$", re.IGNORECASE)


def clean_name(name):
    """'Turbinaria-algae' -> 'Turbinaria'; 'Porites sp.' -> 'Porites'."""
    name = _SUFFIX_RE.sub("", name.strip())
    name = _SP_RE.sub("", name)
    return re.sub(r"\s+", " ", name).strip()


def _benthic_targets(qs):
    by_id = {ba.pk: ba for ba in BenthicAttribute.objects.only("id", "name", "parent_id")}
    targets = []
    for ba in qs:
        lineage = []
        node = by_id.get(ba.parent_id)
        while node is not None:
            lineage.append(node.name)
            node = by_id.get(node.parent_id)
        category = lineage[-1] if lineage else ba.name
        query_name = None if category in NON_TAXON_CATEGORIES else clean_name(ba.name)
        targets.append(AttributeTarget(ba, ba.name, query_name, lineage, category, "benthic"))
    return targets


def _fish_targets(qs_list):
    targets = []
    for attr in qs_list:
        if isinstance(attr, FishSpecies):
            name = f"{attr.genus.name} {attr.name}"
            lineage = [attr.genus.name, attr.genus.family.name]
        elif isinstance(attr, FishGenus):
            name, lineage = attr.name, [attr.family.name]
        else:
            name, lineage = attr.name, []
        targets.append(AttributeTarget(attr, name, clean_name(name), lineage, "Fish", "fish"))
    return targets


# Each invert rank's parent field, nearest first.
INVERT_PARENT_FIELDS = {
    InvertSpecies: "genus",
    InvertGenus: "family",
    InvertFamily: "order",
    InvertOrder: "invert_class",
}
SELECT_RELATED = {
    FishSpecies: ("genus__family",),
    FishGenus: ("family",),
    InvertSpecies: ("genus__family__order__invert_class",),
    InvertGenus: ("family__order__invert_class",),
    InvertFamily: ("order__invert_class",),
    InvertOrder: ("invert_class",),
}
SPECIES_MODELS = (FishSpecies, InvertSpecies)


def _invert_lineage(attr):
    chain = []
    field = INVERT_PARENT_FIELDS.get(type(attr))
    while field:
        attr = getattr(attr, field, None)
        if attr is None:
            break
        chain.append(attr.name)
        field = INVERT_PARENT_FIELDS.get(type(attr))
    return chain


def _invert_targets(qs_list):
    targets = []
    for attr in qs_list:
        if isinstance(attr, InvertSpecies):
            name = f"{attr.genus.name} {attr.name}"
        else:
            name = attr.name
        targets.append(
            AttributeTarget(
                attr, name, clean_name(name), _invert_lineage(attr), "Invertebrate", "invert"
            )
        )
    return targets


def _selector_q(selectors, name_field="name"):
    q = Q(pk__in=[s for s in selectors if _is_uuid(s)])
    for n in selectors:
        if not _is_uuid(n):
            q |= Q(**{f"{name_field}__iexact": n})
    return q


def _is_uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def get_targets(attribute_type, selectors=None, limit=None):
    """Return (targets, unresolved_selectors)."""
    if attribute_type == "benthic":
        qs = BenthicAttribute.objects.order_by("name")
        if selectors:
            qs = BenthicAttribute.objects.filter(_selector_q(selectors)).order_by("name")
        attrs = list(qs[:limit] if limit else qs)
        found = {a.name.lower() for a in attrs} | {str(a.pk) for a in attrs}
        targets = _benthic_targets(attrs)
    elif attribute_type in ("fish", "invert"):
        models_ = (
            [FishFamily, FishGenus, FishSpecies]
            if attribute_type == "fish"
            else [InvertClass, InvertOrder, InvertFamily, InvertGenus, InvertSpecies]
        )
        attrs = []
        for model in models_:
            qs = model.objects.select_related(*SELECT_RELATED.get(model, ())).order_by("name")
            if selectors:
                if model in SPECIES_MODELS:
                    # A species' name column is only its epithet: select by id or binomial.
                    q = Q(pk__in=[s for s in selectors if _is_uuid(s)])
                    for sel in selectors:
                        parts = sel.split()
                        if len(parts) == 2:
                            q |= Q(genus__name__iexact=parts[0], name__iexact=parts[1])
                    qs = qs.filter(q)
                else:
                    qs = qs.filter(_selector_q(selectors))
            attrs.extend(qs)
        builder = _fish_targets if attribute_type == "fish" else _invert_targets
        targets = builder(attrs)
        found = {t.name.lower() for t in targets} | {str(t.attribute.pk) for t in targets}
        if limit:
            targets = targets[:limit]
    else:
        raise ValueError(f"Unknown attribute type {attribute_type!r}")

    unresolved = [s for s in (selectors or []) if s.lower() not in found and s not in found]
    return targets, unresolved
