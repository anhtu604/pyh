"""Publishing targets: frame size and renderer duration bounds per profile."""

from dataclasses import dataclass
from typing import Literal

FormatProfile = Literal["vertical_clip", "vertical_full", "youtube_long"]
VERTICAL_FORMAT_PROFILES: frozenset[str] = frozenset({"vertical_clip", "vertical_full"})
FPS = 30


def is_vertical_format(profile: str) -> bool:
    """Return True for 9:16 portrait format profiles (vertical_clip and vertical_full)."""
    return profile in VERTICAL_FORMAT_PROFILES


@dataclass(frozen=True)
class FormatSpec:
    width: int
    height: int
    min_frames: int
    max_frames: int


FORMAT_SPECS: dict[str, FormatSpec] = {
    "vertical_clip": FormatSpec(1080, 1920, 45 * FPS, 180 * FPS),
    "vertical_full": FormatSpec(1080, 1920, 60 * FPS, 600 * FPS),
    # ponytail: 60 s floor keeps fixtures small; the 10-min editorial target is
    # outline QA (M8.2), not a renderer rule.
    "youtube_long": FormatSpec(1920, 1080, 60 * FPS, 25 * 60 * FPS),
}
