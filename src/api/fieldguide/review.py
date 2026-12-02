"""Review of external refs and images, shared by the admin actions and the review pages.

One attribute is reviewed at a time: its ref(s) and their candidate images together.
"""

from dataclasses import dataclass, field

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from ..models import Annotation, AttributeExternalRef, BenthicAttribute, ExternalImage

Ref = AttributeExternalRef
Img = ExternalImage

# Severity of a review warning: "check" needs a human look (blocks bulk verify); "info" doesn't.
CHECK = "check"
INFO = "info"


class ReviewError(Exception):
    pass


# ---- Status changes ------------------------------------------------------------------------


def set_ref_status(refs, status, profile):
    """Set status on a queryset of refs; verified/rejected record who and when."""
    is_review = status != Ref.AUTO
    if is_review and profile is None:
        raise ReviewError("No MERMAID profile matches your admin email; nothing was changed.")
    now = timezone.now()
    return refs.update(
        status=status,
        verified_by=profile if is_review else None,
        verified_on=now if is_review else None,
        updated_on=now,
        updated_by=profile,
    )


def set_image_status(images, status, profile):
    """Set status on a queryset of images. Returns (changed, blocked).

    Approving skips images that aren't publishable (closed or withdrawn licence): they're
    returned as `blocked`. Rejecting deletes any stored files first.
    """
    blocked = 0
    with transaction.atomic():
        if status == Img.APPROVED:
            blocked_ids = [img.pk for img in images if not img.is_publishable]
            blocked = len(blocked_ids)
            images = images.exclude(pk__in=blocked_ids)
        elif status == Img.REJECTED:
            for img in images.exclude(image=""):
                img.delete_files(save=True)
        n = images.update(status=status, updated_on=timezone.now(), updated_by=profile)
    return n, blocked


def accept_pending_changes(refs, profile):
    """Apply upstream changes to reviewed refs; they go back to auto for re-review."""
    now = timezone.now()
    n = 0
    with transaction.atomic():
        for ref in refs.filter(pending_changes__isnull=False):
            pending = ref.pending_changes
            # Keys present in pending are authoritative; null means "no longer has a value".
            if "external_id" in pending:
                ref.external_id = pending["external_id"] or ""
            if "external_name" in pending:
                ref.external_name = pending["external_name"] or ""
            if "notes" in pending:
                ref.notes = pending["notes"] or ""
            if pending.get("match_type"):
                ref.match_type = pending["match_type"]
            if "payload" in pending:
                ref.cached_payload = pending["payload"] or {}
            ref.pending_changes = None
            ref.status = Ref.AUTO
            ref.verified_by = None
            ref.verified_on = None
            ref.last_synced = now
            ref.updated_by = profile
            ref.save()
            n += 1
    return n


def discard_pending_changes(refs, profile):
    return refs.filter(pending_changes__isnull=False).update(
        pending_changes=None, updated_on=timezone.now(), updated_by=profile
    )


def review_attribute(attribute, decision, approve_image_ids, profile):
    """Apply a review page decision to one attribute.

    verify: refs -> verified; ticked images -> approved (if publishable); the rest -> rejected.
    reject: refs -> rejected; all images -> rejected (files deleted).
    Returns a short message.
    """
    if profile is None:
        raise ReviewError("No MERMAID profile matches your admin email; nothing was changed.")
    refs = refs_for(attribute)
    images = images_for(attribute)
    with transaction.atomic():
        if decision == "verify":
            set_ref_status(refs, Ref.VERIFIED, profile)
            ticked = images.filter(pk__in=approve_image_ids)
            approved, blocked = set_image_status(ticked, Img.APPROVED, profile)
            rejected, _ = set_image_status(
                images.exclude(pk__in=approve_image_ids).exclude(status=Img.REJECTED),
                Img.REJECTED,
                profile,
            )
            msg = f"Verified. Images: {approved} approved, {rejected} rejected"
            if blocked:
                msg += f", {blocked} not approved (licence not open or withdrawn)"
            return msg + "."
        if decision == "reject":
            set_ref_status(refs, Ref.REJECTED, profile)
            rejected, _ = set_image_status(
                images.exclude(status=Img.REJECTED), Img.REJECTED, profile
            )
            return f"Match rejected. {rejected} image(s) rejected."
    raise ReviewError(f"Unknown decision {decision!r}")


# ---- Reading -------------------------------------------------------------------------------


def _ct(model_or_obj):
    return ContentType.objects.get_for_model(model_or_obj)


def refs_for(attribute):
    return Ref.objects.filter(content_type=_ct(attribute), object_id=attribute.pk)


def images_for(attribute):
    return Img.objects.filter(content_type=_ct(attribute), object_id=attribute.pk)


def review_warnings(ref):
    """[(severity, text)] for a ref, derived from stored data only."""
    payload = ref.cached_payload or {}
    accepted = (payload.get("record") or {}).get("valid_name") or ref.external_name
    matched = (payload.get("matched_record") or {}).get("scientificname")
    out = []
    if ref.match_type == Ref.ACCEPTED_SYNONYM:
        out.append(
            (CHECK, f"MERMAID's name {matched or ''} is a synonym; accepted name is {accepted}.")
        )
    elif ref.match_type == Ref.FUZZY:
        out.append((CHECK, f"MERMAID's spelling differs from {ref.external_name}: typo?"))
    elif ref.match_type == Ref.BROADER_TAXON:
        out.append(
            (CHECK, f"Data is for a broader taxon ({ref.external_name}); images aren't used.")
        )
    elif ref.match_type == Ref.MULTIPLE:
        out.append((CHECK, "Several candidates; nothing chosen. Reject, or fix in the ref admin."))
    elif ref.match_type == Ref.NONE:
        out.append((INFO, "No external match (not a taxon, or not found). Verify to confirm."))
    for line in (ref.notes or "").splitlines():
        if line.startswith("MERMAID parent") or line.startswith("no category filter"):
            out.append((CHECK, line))
    if payload.get("algaebase_sourced"):
        out.append((INFO, "Data sourced from AlgaeBase: the public page shows a link only."))
    if ref.pending_changes is not None:
        out.append((CHECK, "Upstream data changed since review: accept or discard below."))
    return out


def is_clean(ref):
    """Safe to verify in bulk: plain exact match, nothing to check, still auto."""
    return (
        ref.status == Ref.AUTO
        and ref.match_type == Ref.EXACT
        and not any(sev == CHECK for sev, _ in review_warnings(ref))
    )


@dataclass
class QueueRow:
    attribute: BenthicAttribute
    points: int = 0
    refs: list = field(default_factory=list)
    images: dict = field(default_factory=dict)  # status -> count

    @property
    def ref(self):
        return self.refs[0] if self.refs else None

    @property
    def needs_review(self):
        if not self.refs:
            return False  # not fetched yet: nothing to review
        return (
            any(r.status == Ref.AUTO or r.pending_changes is not None for r in self.refs)
            or self.images.get(Img.PENDING, 0) > 0
        )

    @property
    def warnings(self):
        return [w for r in self.refs for w in review_warnings(r)]

    @property
    def clean(self):
        """Refs can be verified in bulk (images still need their own review)."""
        return bool(self.refs) and all(is_clean(r) for r in self.refs)


def benthic_queue(show="needs", match_type="", q=""):
    """Benthic attributes for review, most-used (confirmed points) first."""
    ct = _ct(BenthicAttribute)
    attrs = BenthicAttribute.objects.select_related("parent")
    if q:
        attrs = attrs.filter(name__icontains=q)
    rows = {a.pk: QueueRow(a) for a in attrs}

    for ref in Ref.objects.filter(content_type=ct, object_id__in=rows.keys()).order_by("source"):
        rows[ref.object_id].refs.append(ref)
    for r in (
        Img.objects.filter(content_type=ct, object_id__in=rows.keys())
        .values("object_id", "status")
        .annotate(n=Count("id"))
    ):
        rows[r["object_id"]].images[r["status"]] = r["n"]
    for r in (
        Annotation.objects.filter(is_confirmed=True, benthic_attribute__in=rows.keys())
        .values("benthic_attribute")
        .annotate(n=Count("id"))
    ):
        rows[r["benthic_attribute"]].points = r["n"]

    out = list(rows.values())
    if show == "needs":
        out = [r for r in out if r.needs_review]
    elif show == "reviewed":
        out = [r for r in out if r.refs and not r.needs_review]
    elif show == "unfetched":
        out = [r for r in out if not r.refs]
    if match_type:
        out = [r for r in out if any(ref.match_type == match_type for ref in r.refs)]
    out.sort(key=lambda r: (-r.points, r.attribute.name))
    return out


def next_in_queue(current_id, **queue_filters):
    """The next attribute needing review after `current_id` in queue order, wrapping round."""
    order = benthic_queue(show="all", **queue_filters)
    ids = [r.attribute.pk for r in order]
    start = ids.index(current_id) + 1 if current_id in ids else 0
    for r in order[start:] + order[:start]:
        if r.needs_review and r.attribute.pk != current_id:
            return r.attribute
    return None
