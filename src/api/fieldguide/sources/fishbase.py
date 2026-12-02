from ...models import ExternalSource
from .base import ExternalDataSource


class FishBaseSource(ExternalDataSource):
    """Placeholder: FishBase (parquet tables) is out of scope for the PoC."""

    name = ExternalSource.FISHBASE
    attribute_types = ("fish",)

    def match(self, targets):
        raise NotImplementedError("FishBaseSource is not implemented in the PoC")
