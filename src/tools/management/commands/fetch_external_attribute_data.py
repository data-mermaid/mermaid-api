import json
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from api.fieldguide.attributes import ATTRIBUTE_TYPES, get_targets
from api.fieldguide.http import DEFAULT_CACHE_DIR, FetchError, PoliteClient
from api.fieldguide.sources import DEFAULT_SOURCES, SOURCE_CLASSES
from api.fieldguide.sources.base import MatchResult
from api.fieldguide.sources.worms import GalleryParseError
from api.fieldguide.store import (
    download_approved,
    sync_image_refs,
    unpublish_images,
    upsert_ref,
)
from api.models import AttributeExternalRef


class Command(BaseCommand):
    help = (
        "Match MERMAID attributes to external sources (WoRMS; FishBase later), store their data "
        "for review, and record openly licensed images as pending references; approved images are "
        "downloaded (original + screen size) on later runs. Defaults: every attribute of the type, every "
        "source registered for it, data and images."
    )

    def add_arguments(self, parser):
        parser.add_argument("type", choices=ATTRIBUTE_TYPES)
        parser.add_argument(
            "--attributes", nargs="+", metavar="NAME_OR_ID", help="Only these attributes"
        )
        parser.add_argument(
            "--sources", nargs="+", choices=sorted(SOURCE_CLASSES), help="Override sources"
        )
        images = parser.add_mutually_exclusive_group()
        images.add_argument("--no-images", action="store_true", help="Data only")
        images.add_argument(
            "--images-only", action="store_true", help="Images only, for existing refs"
        )
        parser.add_argument("--limit", type=int, help="At most N attributes")
        parser.add_argument(
            "--max-images", type=int, default=10, help="Images considered per taxon (default 10)"
        )
        parser.add_argument("--dry-run", action="store_true", help="Print, don't write")
        parser.add_argument(
            "--refresh", action="store_true", help="Ignore cached responses (re-fetch upstream)"
        )
        parser.add_argument(
            "--offline", action="store_true", help="Use cached responses only; never call out"
        )
        parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR))
        parser.add_argument("--report", help="Write a JSON run report (incl. dropped images)")

    def handle(self, *args, **opts):
        attr_type = opts["type"]
        targets, unresolved = get_targets(attr_type, opts["attributes"], opts["limit"])
        if unresolved:
            raise CommandError(f"Unknown {attr_type} attributes: {', '.join(unresolved)}")
        if not targets:
            raise CommandError("No attributes selected")

        source_names = opts["sources"] or DEFAULT_SOURCES[attr_type]
        client = PoliteClient(
            cache_dir=opts["cache_dir"], refresh=opts["refresh"], offline=opts["offline"]
        )
        do_data = not opts["images_only"]
        do_images = not opts["no_images"]
        dry = opts["dry_run"]
        self.stdout.write(
            f"{len(targets)} {attr_type} attribute(s); sources: {', '.join(source_names)}; "
            f"data={do_data} images={do_images}{' [DRY RUN]' if dry else ''}"
        )

        report = {
            "run_at": timezone.now().isoformat(),
            "type": attr_type,
            "dry_run": dry,
            "sources": source_names,
            "attributes": [],
        }
        errors = 0
        for source_name in source_names:
            source = SOURCE_CLASSES[source_name](client)
            if attr_type not in source.attribute_types:
                self.stdout.write(self.style.WARNING(f"{source_name}: does not serve {attr_type}"))
                continue
            try:
                matches = (
                    source.match(targets)
                    if do_data
                    else self._matches_from_db(targets, source_name)
                )
            except NotImplementedError as e:
                self.stdout.write(self.style.WARNING(f"{source_name}: skipped ({e})"))
                continue

            for t in targets:
                match = matches.get(id(t.attribute))
                row = {
                    "attribute": t.name,
                    "attribute_id": str(t.attribute.pk),
                    "category": t.category,
                    "source": source_name,
                }
                report["attributes"].append(row)
                if match is None:
                    row["action"] = "no existing ref (run without --images-only first)"
                    self._print_row(row)
                    continue
                row.update(
                    match_type=match.match_type,
                    external_id=match.external_id,
                    external_name=match.external_name,
                    notes=match.notes,
                )
                ref = None
                try:
                    if do_data:
                        payload = source.fetch_data(match)
                        ref, row["action"] = upsert_ref(t.attribute, source, match, payload, dry)
                        row["algaebase_sourced"] = payload.get("algaebase_sourced", False)
                    if do_images:
                        row["images"] = self._images(source, t, match, ref, opts, client, dry)
                except FetchError as e:
                    # One failed request (timeout, 5xx) shouldn't lose the rest of the run.
                    row["error"] = str(e)
                    errors += 1
                self._print_row(row)

        self.stdout.write(
            f"HTTP: {client.network_requests} network request(s), {client.cache_hits} cache hit(s)"
        )
        if opts["report"]:
            path = Path(opts["report"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, indent=1, default=str))
            self.stdout.write(f"Report written to {path}")
        if errors:
            self.stdout.write(
                self.style.WARNING(f"{errors} attribute(s) failed; re-run them to retry")
            )

    def _matches_from_db(self, targets, source_name):
        out = {}
        for t in targets:
            ref = AttributeExternalRef.objects.filter(
                content_type=ContentType.objects.get_for_model(t.attribute),
                object_id=t.attribute.pk,
                source=source_name,
            ).first()
            if ref:
                out[id(t.attribute)] = MatchResult(
                    ref.match_type,
                    external_id=ref.external_id,
                    external_name=ref.external_name,
                    notes=["from stored ref"],
                    images_apply=bool((ref.cached_payload or {}).get("images_apply")),
                )
                out[id(t.attribute)].ref = ref
        return out

    def _images(self, source, t, match, ref, opts, client, dry):
        ref = ref or getattr(match, "ref", None)
        if ref is not None and ref.status == AttributeExternalRef.REJECTED:
            return self._skip(source, t, "ref rejected", dry)
        if ref is not None and ref.status == AttributeExternalRef.VERIFIED:
            # Images follow the verified taxon, not any pending upstream change.
            match = MatchResult(
                ref.match_type,
                external_id=ref.external_id,
                images_apply=bool((ref.cached_payload or {}).get("images_apply")),
            )
        if not match.has_taxon:
            return self._skip(source, t, f"match type {match.match_type}", dry)
        if not match.images_apply:
            return self._skip(source, t, "taxon is a parent or group, not this attribute", dry)
        try:
            candidates, info = source.list_images(match, opts["max_images"])
        except GalleryParseError as e:
            raise CommandError(
                f"Could not read the WoRMS image gallery for {t.name} "
                f"(AphiaID {match.external_id}): {e}. Stopping rather than guessing."
            ) from e
        info["results"] = sync_image_refs(t.attribute, source, candidates, info["image_ids"], dry)
        info["downloads"] = download_approved(t.attribute, source, client, dry)
        return info

    def _skip(self, source, t, reason, dry):
        info = {"skipped": reason}
        n = unpublish_images(t.attribute, source, reason, dry)
        if n:
            info["unpublished"] = n
        return info

    def _print_row(self, row):
        imgs = row.get("images") or {}
        if "skipped" in imgs:
            img_txt = f"images skipped: {imgs['skipped']}"
            if imgs.get("unpublished"):
                img_txt += f" ({imgs['unpublished']} approved image(s) back to pending)"
        elif imgs:
            results = imgs.get("results", [])
            kept = sum(
                1 for r in results if not r["action"].startswith(("dropped", "missing", "licence"))
            )
            downloads = imgs.get("downloads", [])
            done = sum(1 for d in downloads if d["action"] == "downloaded")
            gallery = imgs.get("gallery_checked", 0) + imgs.get("gallery_unchecked", 0)
            licences = sorted({r["licence"] for r in results})
            img_txt = (
                f"images: gallery {gallery} ({imgs.get('external_links', 0)} external links), "
                f"considered {len(results)}, open {kept} [{', '.join(licences)}]"
                + (f"; approved downloads {done}/{len(downloads)}" if downloads else "")
            )
        else:
            img_txt = ""
        self.stdout.write(
            f"- {row['attribute']}: {row.get('match_type', '-')} "
            f"{row.get('external_id') or ''} {row.get('external_name') or ''} "
            f"-> {row.get('action', '')}  {img_txt}".rstrip()
        )
        if row.get("error"):
            self.stdout.write(self.style.ERROR(f"    error: {row['error']}"))
        for note in row.get("notes") or []:
            self.stdout.write(f"    {note}")
