"""Persist matches, data and images. Re-runs never overwrite reviewed (verified/rejected) data."""

import hashlib
import io
import os
from urllib.parse import urlparse

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from PIL import Image as PILImage, ImageOps

from ..models import AttributeExternalRef, ExternalImage

SCREEN_MAX_PX = 1600
SCREEN_JPEG_QUALITY = 85


def _ref_values(match, payload):
    return {
        "external_id": match.external_id,
        "external_name": match.external_name,
        "match_type": match.match_type,
        "notes": "\n".join(match.notes),
        "cached_payload": payload,
    }


def upsert_ref(attribute, source, match, payload, dry_run=False):
    """Create or update the ref for (attribute, source.name). Returns (ref or None, action).

    auto refs are overwritten. verified/rejected refs keep their values; if upstream differs,
    the new values go into pending_changes for a reviewer.
    """
    ct = ContentType.objects.get_for_model(attribute)
    now = timezone.now()
    new = _ref_values(match, payload)
    ref = AttributeExternalRef.objects.filter(
        content_type=ct, object_id=attribute.pk, source=source.name
    ).first()

    if ref is None:
        if dry_run:
            return None, "would create"
        ref = AttributeExternalRef.objects.create(
            content_type=ct, object_id=attribute.pk, source=source.name, last_synced=now, **new
        )
        return ref, "created"

    def same(a_id, a_type, a_payload):
        return (
            a_id == new["external_id"]
            and a_type == new["match_type"]
            and source.comparable_payload(a_payload) == source.comparable_payload(payload)
        )

    if ref.status == AttributeExternalRef.AUTO:
        unchanged = same(ref.external_id, ref.match_type, ref.cached_payload) and (
            ref.notes == new["notes"] and ref.external_name == new["external_name"]
        )
        if dry_run:
            return ref, "unchanged" if unchanged else "would update"
        for k, v in new.items():
            setattr(ref, k, v)
        ref.pending_changes = None
        ref.last_synced = now
        ref.save()
        return ref, "unchanged" if unchanged else "updated"

    # Reviewed: never overwrite.
    if same(ref.external_id, ref.match_type, ref.cached_payload):
        action = "unchanged (reviewed)"
        pending = None
    else:
        pending = {
            "external_id": new["external_id"],
            "external_name": new["external_name"],
            "match_type": new["match_type"],
            "notes": new["notes"],
            "payload": payload,
            "detected_on": now.isoformat(),
        }
        old = ref.pending_changes
        if old and same(old.get("external_id"), old.get("match_type"), old.get("payload")):
            action = "pending (already flagged)"
            pending = old
        else:
            action = "flagged upstream change"
    if not dry_run:
        ref.pending_changes = pending
        ref.last_synced = now
        ref.save(update_fields=["pending_changes", "last_synced", "updated_on"])
    return ref, action


def make_screen_jpeg(data):
    """Screen-size JPEG: EXIF-rotated, RGB on white, longest side <= SCREEN_MAX_PX."""
    with PILImage.open(io.BytesIO(data)) as im:
        im.seek(0)  # first frame of animated GIFs
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = PILImage.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        else:
            im = im.convert("RGB")
        im.thumbnail((SCREEN_MAX_PX, SCREEN_MAX_PX))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=SCREEN_JPEG_QUALITY, optimize=True)
        return out.getvalue(), im.size


def _image_values(c):
    return {
        "source_page_url": c.source_page_url,
        "author": c.author,
        "licence": c.licence,
        "credit": c.credit,
        "metadata": c.metadata,
    }


def sync_image_refs(attribute, source, candidates, gallery_ids, dry_run=False):
    """Record open-licence candidates as pending references (no files are downloaded here).

    - New open images: created as pending, with the source's own preview URL for review.
    - Changed licence/author/credit on a reviewed image: back to pending.
    - Licence no longer open: rejected and any stored files deleted.
    - Stored images no longer in the source gallery (gallery_ids): flagged, approved -> pending.
    Returns a list of per-image result dicts for reporting.
    """
    ct = ContentType.objects.get_for_model(attribute)
    now = timezone.now().isoformat()
    existing_rows = {
        img.original_url: img
        for img in ExternalImage.objects.filter(
            content_type=ct, object_id=attribute.pk, source=source.name
        )
    }
    results = []
    seen_urls = set()
    for c in candidates:
        row = {
            "source_image_id": c.source_image_id,
            "licence": c.licence,
            "author": c.author,
            "source_page_url": c.source_page_url,
        }
        results.append(row)
        if c.original_url in seen_urls:
            row["action"] = "duplicate file in gallery (skipped)"
            continue
        seen_urls.add(c.original_url)
        existing = existing_rows.get(c.original_url)

        if not c.is_open:
            if existing is None:
                row["action"] = "dropped (licence not open)"
                continue
            row["action"] = "licence no longer open: rejected, files deleted"
            if not dry_run:
                existing.licence = c.licence
                existing.status = ExternalImage.REJECTED
                existing.metadata = {**existing.metadata, "licence_withdrawn_on": now}
                existing.delete_files(save=False)
                existing.content_hash = ""
                existing.save()
            continue

        new = _image_values(c)
        if existing is None:
            row["action"] = "would add (pending)" if dry_run else "added (pending)"
            if not dry_run:
                img = ExternalImage.objects.create(
                    content_type=ct,
                    object_id=attribute.pk,
                    source=source.name,
                    original_url=c.original_url,
                    **new,
                )
                existing_rows[c.original_url] = img
                row["id"] = str(img.pk)
            continue

        merged_meta = {**existing.metadata, **c.metadata}
        merged_meta.pop("missing_upstream_since", None)
        changed = {k for k, v in new.items() if k != "metadata" and getattr(existing, k) != v}
        row["action"] = f"changed ({', '.join(sorted(changed))})" if changed else "unchanged"
        if dry_run:
            continue
        if changed:
            for k, v in new.items():
                setattr(existing, k, v)
            if existing.status != ExternalImage.PENDING:
                existing.status = ExternalImage.PENDING
                row["action"] += "; back to pending"
        if changed or merged_meta != existing.metadata:
            existing.metadata = merged_meta
            existing.save()

    seen = {str(i) for i in gallery_ids}
    for img in existing_rows.values():
        sid = str((img.metadata or {}).get("source_image_id", ""))
        if not sid or sid in seen or (img.metadata or {}).get("missing_upstream_since"):
            continue
        row = {"source_image_id": sid, "licence": img.licence, "author": img.author}
        row["action"] = "missing upstream: flagged"
        if img.status == ExternalImage.APPROVED:
            row["action"] += ", back to pending"
        results.append(row)
        if not dry_run:
            img.metadata = {**img.metadata, "missing_upstream_since": now}
            if img.status == ExternalImage.APPROVED:
                img.status = ExternalImage.PENDING
            img.save()
    return results


def download_approved(attribute, source, client, dry_run=False):
    """Download originals and make screen-size copies for approved images without files."""
    ct = ContentType.objects.get_for_model(attribute)
    results = []
    todo = ExternalImage.objects.filter(
        content_type=ct, object_id=attribute.pk, source=source.name, status=ExternalImage.APPROVED
    ).filter(image="")
    for img in todo:
        row = {"source_image_id": (img.metadata or {}).get("source_image_id"), "id": str(img.pk)}
        results.append(row)
        if not img.is_publishable:
            row["action"] = "skipped: licence not open or withdrawn"
            continue
        if dry_run:
            row["action"] = "would download"
            continue
        r = client.get(img.original_url)
        if not r.ok or not r.content_type.startswith("image/"):
            row["action"] = f"download failed (HTTP {r.status_code}, {r.content_type})"
            continue
        content_hash = hashlib.sha256(r.content).hexdigest()
        try:
            screen, screen_size = make_screen_jpeg(r.content)
        except Exception as e:  # noqa: BLE001 - report any decode failure and move on
            row["action"] = f"image decode failed: {e}"
            continue
        ext = os.path.splitext(urlparse(img.original_url).path)[1].lower() or ".jpg"
        stem = f"{source.name}/{row['source_image_id'] or img.pk}_{content_hash[:12]}"
        with transaction.atomic():
            img.image.save(f"{stem}{ext}", ContentFile(r.content), save=False)
            img.image_screen.save(f"{stem}-screen.jpg", ContentFile(screen), save=False)
            img.content_hash = content_hash
            img.metadata = {**img.metadata, "screen_size": list(screen_size)}
            img.save()
        row["action"] = "downloaded"
    return results


def unpublish_images(attribute, source, reason, dry_run=False):
    """Approved images go back to pending when their ref no longer supports them (ref rejected,
    or the match became a parent/group/none). Files stay until a reviewer rejects."""
    ct = ContentType.objects.get_for_model(attribute)
    qs = ExternalImage.objects.filter(
        content_type=ct, object_id=attribute.pk, source=source.name, status=ExternalImage.APPROVED
    )
    n = 0
    for img in qs:
        n += 1
        if not dry_run:
            img.status = ExternalImage.PENDING
            img.metadata = {
                **img.metadata,
                "unpublished_reason": reason,
                "unpublished_on": timezone.now().isoformat(),
            }
            img.save()
    return n
