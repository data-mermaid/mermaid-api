"""WoRMS adapter: REST service for matching and data, website photogallery for images."""

import copy
import html
import re

from ...models import AttributeExternalRef, ExternalSource
from ..http import FetchError
from ..licences import normalise_licence
from .base import ExternalDataSource, ImageCandidate, MatchResult

REST = "https://www.marinespecies.org/rest"
SITE = "https://www.marinespecies.org"
IMAGES_HOST = "https://images.marinespecies.org"
BATCH_SIZE = 50

# Which WoRMS records are plausible for each top-level MERMAID category: a record passes if any
# (rank, value) pair matches. Used to resolve homonyms such as Turbinaria (alga vs coral).
CATEGORY_TAXA = {
    "Hard coral": [("phylum", "Cnidaria")],
    "Soft coral": [("phylum", "Cnidaria")],
    "Macroalgae": [("kingdom", "Plantae"), ("kingdom", "Chromista")],
    "Turf algae": [("kingdom", "Plantae"), ("kingdom", "Chromista")],
    "Crustose coralline algae": [("kingdom", "Plantae")],
    "Cyanobacteria": [("kingdom", "Bacteria")],
    "Seagrass": [("kingdom", "Plantae")],
    "Other invertebrates": [("kingdom", "Animalia"), ("phylum", "Foraminifera")],
    "Fish": [("phylum", "Chordata")],
    "Invertebrate": [("kingdom", "Animalia")],
}

# MERMAID group names that are not taxon names but map to one taxon (broader_taxon).
# Hard coral -> Scleractinia is approximate: MERMAID's Hard coral also holds Millepora (Hydrozoa)
# and Heliopora/Tubipora (Octocorallia).
GROUP_TAXA = {
    "Hard coral": "Scleractinia",
    "Soft coral": "Octocorallia",
    "Crustose coralline algae": "Corallinophycidae",
    "Sponge": "Porifera",
}

CLASSIFICATION_FIELDS = ("kingdom", "phylum", "class", "order", "family", "genus")
EXACT = "exact"
DROP_MATCH_TYPES = {"match_quarantine", "match_deleted"}
DROP_STATUSES = {"quarantined", "deleted"}
_ACCESS_DATE_RE = re.compile(r" on \d{4}-\d{2}-\d{2}$")


def _describe(rec):
    return (
        f"{rec.get('scientificname')} {rec.get('authority') or ''} "
        f"[{rec.get('AphiaID')}, {rec.get('status')}, {rec.get('match_type')}, "
        f"{rec.get('kingdom')}/{rec.get('phylum')}/{rec.get('class')}/{rec.get('family')}]"
    ).replace("  ", " ")


def _in_category(rec, category):
    rules = CATEGORY_TAXA.get(category)
    if rules is None:
        return True
    return any(rec.get(rank) == value for rank, value in rules)


def _classification_names(rec):
    return {rec.get(f) for f in CLASSIFICATION_FIELDS if rec.get(f)} | {rec.get("scientificname")}


def resolve_records(records, query_name, category, lineage):
    """Classify WoRMS match-names records for one name. Pure function (no I/O)."""
    from ..attributes import clean_name

    notes = []
    kept = []
    for rec in records or []:
        if (
            rec.get("match_type") in DROP_MATCH_TYPES
            or rec.get("status") in DROP_STATUSES
            or not rec.get("valid_AphiaID")
        ):
            notes.append(f"dropped (quarantined/deleted/no valid name): {_describe(rec)}")
            continue
        if not _in_category(rec, category):
            notes.append(f"dropped (outside MERMAID category {category!r}): {_describe(rec)}")
            continue
        kept.append(rec)
    if category not in CATEGORY_TAXA:
        notes.append(f"no category filter for {category!r}")

    exact = [r for r in kept if r.get("match_type") == EXACT]
    pool = exact or kept
    is_fuzzy = not exact and bool(kept)
    if not pool:
        return MatchResult(
            AttributeExternalRef.NONE, notes=notes or [f"no WoRMS match for {query_name!r}"]
        )

    targets = {r["valid_AphiaID"] for r in pool}
    if len(targets) > 1:
        # Homonyms or several fuzzy candidates: prefer records whose classification contains a
        # MERMAID ancestor name (the plan's "use the MERMAID parent").
        ancestors = {clean_name(n) for n in lineage}
        by_parent = [r for r in pool if _classification_names(r) & ancestors]
        if by_parent and len({r["valid_AphiaID"] for r in by_parent}) == 1:
            notes.append(f"resolved {len(targets)} candidates by MERMAID ancestor")
            pool = by_parent
        else:
            accepted = [r for r in pool if r.get("status") == "accepted"]
            if len({r["valid_AphiaID"] for r in accepted}) == 1:
                notes.append(f"resolved {len(targets)} candidates by preferring the accepted name")
                pool = accepted
            else:
                notes.append("candidates: " + "; ".join(_describe(r) for r in pool))
                return MatchResult(AttributeExternalRef.MULTIPLE, notes=notes)

    rec = next((r for r in pool if r["AphiaID"] == r["valid_AphiaID"]), pool[0])
    is_accepted = rec["AphiaID"] == rec["valid_AphiaID"]
    if is_fuzzy:
        match_type = AttributeExternalRef.FUZZY
        notes.append(
            f"fuzzy ({rec.get('match_type')}): MERMAID {query_name!r} ~ WoRMS {rec['scientificname']!r}"
        )
        if not is_accepted:
            notes.append(
                f"matched name is {rec.get('status')}; accepted name {rec['valid_name']!r}"
            )
    elif is_accepted:
        match_type = AttributeExternalRef.EXACT
    else:
        match_type = AttributeExternalRef.ACCEPTED_SYNONYM
        notes.append(
            f"{rec['scientificname']} is {rec.get('status')} "
            f"({rec.get('unacceptreason') or 'no reason given'}); accepted name {rec['valid_name']} "
            f"[{rec['valid_AphiaID']}]"
        )
    notes.append(f"matched: {_describe(rec)}")

    parent = clean_name(lineage[0]) if lineage else None
    if parent and parent != category and parent not in GROUP_TAXA:
        if parent not in _classification_names(rec):
            notes.append(
                f"MERMAID parent {parent!r} not in WoRMS classification "
                f"(family {rec.get('family')!r}, genus {rec.get('genus')!r})"
            )

    return MatchResult(
        match_type,
        external_id=str(rec["valid_AphiaID"]),
        external_name=rec["valid_name"],
        notes=notes,
        record=rec,
        images_apply=True,
    )


def flatten_classification(node):
    out = []
    while node:
        out.append(
            {
                "rank": node.get("rank"),
                "name": node.get("scientificname"),
                "id": node.get("AphiaID"),
            }
        )
        node = node.get("child")
    return out


# ---- HTML parsing (pure functions) -------------------------------------------------------------

_GALLERY_DATA_RE = re.compile(r'<div id="image-gallery-data"(?P<attrs>[^>]*)>', re.S)
_DATA_ATTR_RE = re.compile(r'data-([a-z\-]+)="([^"]*)"')
_LIST_RE = re.compile(r'<div id="(?P<which>checked|unchecked)-image-list"')
_ITEM_RE = re.compile(
    r'<div class="gallery-item" data-image-id="(?P<pic>\d+)" data-image-type="(?P<type>[^"]+)"'
)
_ITEM_LINK_RE = re.compile(
    r"aphia\.php\?p=image&(?:amp;)?pic=(?P<pic>\d+)&(?:amp;)?tid=(?P<tid>\d+)"
)


class GalleryParseError(Exception):
    pass


def parse_gallery(page):
    """Parse the Images tab of a WoRMS taxdetails page.

    Returns {"checked_count", "unchecked_count", "items": [{"pic", "tid", "checked", "type"}]}.
    Raises GalleryParseError when the listed items don't add up to the counts the page states,
    i.e. when the page is paginated or its layout has changed.
    """
    m = _GALLERY_DATA_RE.search(page)
    if not m:
        if 'href="#images"' in page:
            raise GalleryParseError("Images tab present but no image-gallery-data element")
        return {"checked_count": 0, "unchecked_count": 0, "items": []}
    attrs = dict(_DATA_ATTR_RE.findall(m.group("attrs")))
    checked_count = int(attrs.get("checked-image-count") or 0)
    unchecked_count = int(attrs.get("unchecked-image-count") or 0)

    sections = [(lm.start(), lm.group("which") == "checked") for lm in _LIST_RE.finditer(page)]
    items = []
    for im in _ITEM_RE.finditer(page):
        checked = None
        for start, is_checked in sections:
            if start < im.start():
                checked = is_checked
        link = _ITEM_LINK_RE.search(page, im.end(), im.end() + 1500)
        items.append(
            {
                "pic": im.group("pic"),
                "tid": link.group("tid") if link and link.group("pic") == im.group("pic") else None,
                "checked": bool(checked),
                "type": im.group("type"),
            }
        )
    if len(items) != checked_count + unchecked_count:
        raise GalleryParseError(
            f"found {len(items)} gallery items but the page states "
            f"{checked_count} checked + {unchecked_count} unchecked"
        )
    return {"checked_count": checked_count, "unchecked_count": unchecked_count, "items": items}


def _span_text(page, cls):
    m = re.search(
        rf'<span class="photogallery_caption {cls}">.*?<span class="photogallery_caption '
        rf'photogallery_text">(?P<text>.*?)</span>',
        page,
        re.S,
    )
    return _clean_html(m.group("text")) if m else ""


def _clean_html(fragment):
    text = re.sub(r"<br\s*/?>", "\n", fragment)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).replace("\xa0", " ").strip()


def parse_image_page(page):
    """Parse a WoRMS photogallery image page (aphia.php?p=image&pic=...)."""
    title = re.search(
        r'<div class="photogallery_caption photogallery_title">(.*?)</div>', page, re.S
    )
    licence_meta = re.search(r'<meta itemprop="license" content="([^"]+)"', page)
    creative = re.search(r'<div class="photogallery_creative".*?</div>\s*</div>', page, re.S)
    thumb = re.search(r'(https://images\.marinespecies\.org/thumbs/(?P<file>[^"?]+))\?w=\d+', page)
    dims = re.search(
        r'photogallery_dimensions">\s*-\s*([\d\s&nbsp;]+)\s*x\s*([\d\s&nbsp;]+)\s*pixels', page
    )
    description = _span_text(page, "photogallery_descr")
    holder = re.search(r"Copyright Holder:\s*(.+)", description)
    taxa = [
        {"aphia_id": int(m.group(1)), "name": _clean_html(m.group(2))}
        for m in re.finditer(
            r'<span class="photogallery_caption photogallery_aphia"><a href="aphia\.php\?p=taxdetails&(?:amp;)?id=(\d+)"[^>]*>(.*?)</a>',
            page,
        )
    ]
    # Licence text outside the CC block, e.g. "Copyright" on all-rights-reserved images.
    licence_text = _clean_html(creative.group(0)) if creative else ""
    if not licence_text:
        m = re.search(r"photogallery_(?:copyright|license|licence)[^>]*>(.*?)</", page, re.S)
        licence_text = _clean_html(m.group(1)) if m else ""

    def _int(s):
        return int(re.sub(r"\D", "", html.unescape(s))) if s else None

    return {
        "title": _clean_html(title.group(1)) if title else "",
        "author": _span_text(page, "photogallery_author"),
        "description": description,
        "copyright_holder": holder.group(1).strip() if holder else "",
        "licence_url": licence_meta.group(1) if licence_meta else "",
        "licence_text": licence_text,
        "file_name": thumb.group("file") if thumb else "",
        "width": _int(dims.group(1)) if dims else None,
        "height": _int(dims.group(2)) if dims else None,
        "taxa": taxa,
        "checked": "Item is checked" in page,
    }


# ---- Source --------------------------------------------------------------------------------------


class WormsSource(ExternalDataSource):
    name = ExternalSource.WORMS
    attribute_types = ("benthic", "invert", "fish")

    def _match_names(self, names):
        results = {}
        names = sorted(set(names))
        for i in range(0, len(names), BATCH_SIZE):
            batch = names[i : i + BATCH_SIZE]
            r = self.client.get(
                f"{REST}/AphiaRecordsByMatchNames",
                {"scientificnames[]": batch, "marine_only": "true"},
            )
            if r.status_code == 204:
                data = [[] for _ in batch]
            elif r.ok:
                data = r.json()
            else:
                raise FetchError(f"WoRMS match-names failed: HTTP {r.status_code} {r.url}")
            for name, recs in zip(batch, data):
                results[name] = recs or []
        return results

    def match(self, targets):
        from ..attributes import clean_name

        names = set()
        for t in targets:
            if t.query_name is None:
                continue
            names.add(GROUP_TAXA.get(t.name, t.query_name))
            for ancestor in t.lineage:
                if ancestor not in GROUP_TAXA and ancestor != t.category:
                    names.add(clean_name(ancestor))
        records = self._match_names(names)

        results = {}
        for t in targets:
            results[id(t.attribute)] = self._match_one(t, records)
        return results

    def _match_one(self, t, records):
        from ..attributes import clean_name

        if t.query_name is None:
            return MatchResult(
                AttributeExternalRef.NONE,
                notes=[f"MERMAID category {t.category!r} is not a taxon; not sent to WoRMS"],
            )
        if t.name in GROUP_TAXA:
            group_name = GROUP_TAXA[t.name]
            res = resolve_records(records.get(group_name), group_name, t.category, [])
            if res.has_taxon:
                res.match_type = AttributeExternalRef.BROADER_TAXON
                res.images_apply = False
                res.notes.insert(0, f"MERMAID group {t.name!r} mapped to {group_name}")
            return res

        res = resolve_records(records.get(t.query_name), t.query_name, t.category, t.lineage)
        if res.match_type != AttributeExternalRef.NONE:
            return res

        # Fall back to the nearest MERMAID ancestor that matched a real taxon (not a group).
        for i, ancestor in enumerate(t.lineage):
            if ancestor in GROUP_TAXA or ancestor == t.category:
                break
            name = clean_name(ancestor)
            parent_res = resolve_records(records.get(name), name, t.category, t.lineage[i + 1 :])
            if parent_res.has_taxon:
                parent_res.notes = (
                    res.notes
                    + [f"no match for {t.query_name!r}; using MERMAID ancestor {ancestor!r}"]
                    + parent_res.notes
                )
                parent_res.match_type = AttributeExternalRef.BROADER_TAXON
                parent_res.images_apply = False
                return parent_res
        return res

    def _get_json(self, path):
        r = self.client.get(f"{REST}/{path}")
        if r.status_code in (204, 404):
            return None
        if not r.ok:
            raise FetchError(f"WoRMS request failed: HTTP {r.status_code} {r.url}")
        return r.json()

    def fetch_data(self, match):
        if not match.has_taxon:
            return {"images_apply": False}
        aphia_id = match.external_id
        record = self._get_json(f"AphiaRecordByAphiaID/{aphia_id}") or {}
        classification = flatten_classification(
            self._get_json(f"AphiaClassificationByAphiaID/{aphia_id}")
        )
        citation = record.get("citation") or ""
        return {
            "aphia_id": int(aphia_id),
            "url": record.get("url") or f"{SITE}/aphia.php?p=taxdetails&id={aphia_id}",
            "citation": citation,
            "algaebase_sourced": "AlgaeBase" in citation,
            "record": record,
            "matched_record": match.record,
            "classification": classification,
            "vernaculars": self._get_json(f"AphiaVernacularsByAphiaID/{aphia_id}") or [],
            "distributions": self._get_json(f"AphiaDistributionsByAphiaID/{aphia_id}") or [],
            "attributes": self._get_json(f"AphiaAttributesByAphiaID/{aphia_id}") or [],
            "images_apply": match.images_apply,
        }

    def comparable_payload(self, payload):
        """Drop the access date WoRMS appends to every citation ("... on 2026-12-02")."""
        p = copy.deepcopy(payload or {})

        def strip(obj):
            if isinstance(obj, dict):
                return {
                    k: (
                        _ACCESS_DATE_RE.sub("", v)
                        if k == "citation" and isinstance(v, str)
                        else strip(v)
                    )
                    for k, v in obj.items()
                }
            if isinstance(obj, list):
                return [strip(v) for v in obj]
            return obj

        return strip(p)

    def list_images(self, match, max_images):
        page = self.client.get(f"{SITE}/aphia.php", {"p": "taxdetails", "id": match.external_id})
        if not page.ok:
            raise FetchError(f"WoRMS taxdetails failed: HTTP {page.status_code} {page.url}")
        gallery = parse_gallery(page.text)
        # "link" items are thumbnails hosted on other sites (e.g. DAMSL) with no licence: skip.
        items = sorted(
            (it for it in gallery["items"] if it["type"] == "image"),
            key=lambda it: not it["checked"],
        )
        report = {
            "gallery_checked": gallery["checked_count"],
            "gallery_unchecked": gallery["unchecked_count"],
            "external_links": sum(1 for it in gallery["items"] if it["type"] == "link"),
            "other_types": sum(1 for it in gallery["items"] if it["type"] not in ("image", "link")),
            "image_ids": [it["pic"] for it in items],
            "considered": min(len(items), max_images),
            "not_considered": max(0, len(items) - max_images),
        }
        candidates = []
        for item in items[:max_images]:
            params = {"p": "image", "pic": item["pic"]}
            if item["tid"]:
                params["tid"] = item["tid"]
            r = self.client.get(f"{SITE}/aphia.php", params)
            if not r.ok:
                continue
            info = parse_image_page(r.text)
            licence, is_open = normalise_licence(info["licence_url"], info["licence_text"])
            page_url = r.url
            author = info["author"]
            holder = info["copyright_holder"]
            who = author if not holder or holder == author else f"{author} / {holder}"
            candidates.append(
                ImageCandidate(
                    source_image_id=item["pic"],
                    source_page_url=page_url,
                    original_url=f"{IMAGES_HOST}/{info['file_name']}" if info["file_name"] else "",
                    title=info["title"],
                    author=author,
                    licence=licence,
                    licence_url=info["licence_url"],
                    is_open=is_open and bool(info["file_name"]),
                    credit=f"{who or 'Unknown'}, via WoRMS photogallery ({licence})",
                    metadata={
                        "source_image_id": item["pic"],
                        "preview_url": (
                            f"{IMAGES_HOST}/thumbs/{info['file_name']}?w=700"
                            if info["file_name"]
                            else ""
                        ),
                        "title": info["title"],
                        "description": info["description"],
                        "copyright_holder": holder,
                        "licence_url": info["licence_url"],
                        "licence_text": info["licence_text"],
                        "width": info["width"],
                        "height": info["height"],
                        "depicted_taxa": info["taxa"],
                        "worms_checked": item["checked"],
                    },
                )
            )
        return candidates, report
