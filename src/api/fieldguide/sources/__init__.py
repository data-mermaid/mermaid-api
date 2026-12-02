from .fishbase import FishBaseSource
from .worms import WormsSource

SOURCE_CLASSES = {cls.name: cls for cls in (WormsSource, FishBaseSource)}

# Default sources per attribute type, in priority order (fish: FishBase wins over WoRMS).
DEFAULT_SOURCES = {
    "benthic": ["worms"],
    "invert": ["worms"],
    "fish": ["fishbase", "worms"],
}
