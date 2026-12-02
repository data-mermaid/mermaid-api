from dataclasses import dataclass, field

from ...models import AttributeExternalRef


@dataclass
class AttributeTarget:
    """What a source needs to know about a MERMAID attribute to match it."""

    attribute: object  # model instance
    name: str  # MERMAID display name
    query_name: str | None  # cleaned name to look up, or None when the attribute is not a taxon
    lineage: list[str]  # MERMAID ancestor names, nearest first (benthic: parent chain)
    category: str  # top-level MERMAID category, e.g. "Hard coral"; "" if not applicable
    attribute_type: str  # benthic / fish / invert


@dataclass
class MatchResult:
    match_type: str
    external_id: str = ""
    external_name: str = ""
    notes: list[str] = field(default_factory=list)
    record: dict | None = None  # the source's record for the chosen external_id
    # Whether images of external_id actually depict this attribute (not a parent or group taxon).
    images_apply: bool = False

    @property
    def has_taxon(self):
        return bool(self.external_id) and self.match_type not in (
            AttributeExternalRef.NONE,
            AttributeExternalRef.MULTIPLE,
        )


@dataclass
class ImageCandidate:
    source_image_id: str
    source_page_url: str
    original_url: str
    title: str = ""
    author: str = ""
    licence: str = ""  # normalised short name, e.g. "CC BY-NC 4.0", "Copyright", "unknown"
    licence_url: str = ""
    is_open: bool = False
    credit: str = ""
    metadata: dict = field(default_factory=dict)


class ExternalDataSource:
    """One adapter per external source. The command only talks to this interface."""

    name = ""  # ExternalSource value
    attribute_types = ()  # attribute types this source can serve

    def __init__(self, client):
        self.client = client

    def match(self, targets: list[AttributeTarget]) -> dict:
        """Return {id(target.attribute): MatchResult} for every target."""
        raise NotImplementedError

    def fetch_data(self, match: MatchResult) -> dict:
        """Return the payload to store in AttributeExternalRef.cached_payload."""
        raise NotImplementedError

    def list_images(self, match: MatchResult, max_images: int) -> tuple[list, dict]:
        """Return (candidates, report). Candidates include non-open ones; the caller filters."""
        raise NotImplementedError

    def comparable_payload(self, payload: dict) -> dict:
        """Payload with volatile values removed, used to detect real upstream changes."""
        return payload
