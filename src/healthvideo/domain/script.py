import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from healthvideo.storage.files import read_yaml

VOICE_PROFILE_PATH = Path(__file__).resolve().parents[3] / "profiles" / "voice.yaml"
DEFAULT_DELIVERY_TAGS = frozenset({
    "sarcastic", "curious", "excited", "chuckles", "sighs", "whispers", "pause",
})
_DELIVERY_TAG = re.compile(r"\[([^\[\]]+)\]")
MYTH_LABEL_PREFIX = "Mẹo truyền miệng:"
_MYTH_LABEL_PREFIX_RE = re.compile(
    r"^\s*(?:Mẹo\s+truyền\s+miệng|Mẹo\s+sai)\s*:\s*",
    re.IGNORECASE,
)
_MYTH_QUOTE_RE = re.compile(r'^[“"]([^“”"]+)[”"]\s*[.!?…]*$')


def has_myth_label(text: str) -> bool:
    """Return True when ``text`` opens with a recognized myth label prefix."""
    return _MYTH_LABEL_PREFIX_RE.match(text or "") is not None


def extract_myth_quote(text: str) -> str | None:
    """Extract the quoted folk myth inside ``“...”`` or ``"..."`` (after optional label prefix)."""
    body = _MYTH_LABEL_PREFIX_RE.sub("", text or "", count=1).strip()
    match = _MYTH_QUOTE_RE.fullmatch(body)
    if match is None:
        return None
    inner = match.group(1).strip()
    return inner or None


def normalize_myth_quote(text: str) -> str:
    """Normalize outer quotes and whitespace for exact script/storyboard myth matching."""
    cleaned = (text or "").strip()
    if len(cleaned) >= 2 and (
        (cleaned[0] == "“" and cleaned[-1] == "”")
        or (cleaned[0] == '"' and cleaned[-1] == '"')
    ):
        cleaned = cleaned[1:-1].strip()
    return " ".join(cleaned.split())


def allowed_delivery_tags() -> frozenset[str]:
    """Read the configured v3 tag allowlist without loading any credentials."""
    if not VOICE_PROFILE_PATH.is_file():
        return DEFAULT_DELIVERY_TAGS
    configured = read_yaml(VOICE_PROFILE_PATH).get("allowed_tags", DEFAULT_DELIVERY_TAGS)
    return frozenset(configured)


def strip_delivery_tags(text: str) -> str:
    return _DELIVERY_TAG.sub("", text).strip()


def _normalized_delivery(text: str) -> str:
    # Preserve words and numeric punctuation: removing a decimal separator,
    # range, sign or percent mark can change the approved medical meaning.
    normalized = unicodedata.normalize("NFC", text)
    pieces = []
    for index, char in enumerate(normalized):
        if unicodedata.category(char).startswith("P"):
            before = normalized[:index].rstrip()
            after = normalized[index + 1:].lstrip()
            numeric = ((before and before[-1].isnumeric())
                       or (after and after[0].isnumeric()))
            pieces.append(f" {char} " if numeric else " ")
        else:
            pieces.append(char)
    return " ".join("".join(pieces).split())


class Delivery(BaseModel):
    schema_version: str = "1.0"
    intent: str
    pace: str = "normal"
    pause_before_ms: int = 0
    pause_after_ms: int = 0
    emphasis_words: list[str] = Field(default_factory=list)
    emotional_color: str = ""


class ScriptLine(BaseModel):
    schema_version: str = "1.0"
    id: str
    text: str
    purpose: Literal["content", "outro", "clip_hook", "clip_outro", "myth_quote"] = "content"
    clip_id: str | None = Field(default=None, pattern=r"^CL\d{2}$", exclude_if=lambda v: v is None)
    claim_id: str | None = None
    source_marker: str | None = None
    arc_beat: int | None = Field(default=None, ge=1, le=7)
    explainer_layer_id: str | None = None
    delivery: str | Delivery | None = None

    @model_validator(mode="after")
    def validate_clip_purpose(self) -> "ScriptLine":
        if (self.purpose in {"clip_hook", "clip_outro"}) != (self.clip_id is not None):
            raise ValueError("clip_id is required exactly for clip_hook or clip_outro lines")
        if self.purpose == "clip_hook" and self.claim_id is not None:
            raise ValueError("clip_hook forbids claim_id")
        return self

    @model_validator(mode="after")
    def validate_delivery(self) -> "ScriptLine":
        if not isinstance(self.delivery, str):
            return self
        tags = _DELIVERY_TAG.findall(self.delivery)
        remaining = strip_delivery_tags(self.delivery)
        if "[" in remaining or "]" in remaining:
            raise ValueError("delivery contains an unclosed or nested tag")
        if any(tag not in allowed_delivery_tags() for tag in tags):
            raise ValueError("delivery contains a tag not allowed by profiles/voice.yaml")
        if _normalized_delivery(remaining) != _normalized_delivery(self.text):
            raise ValueError("delivery must match text after removing tags and normalizing punctuation")
        return self

    def tts_text(self, *, expressive: bool = True) -> str:
        """Captions always retain text; only v3 receives expressive brackets."""
        if isinstance(self.delivery, str):
            return self.delivery if expressive else strip_delivery_tags(self.delivery)
        return self.text

    def delivery_beats(self) -> tuple[dict[str, Any], ...]:
        if isinstance(self.delivery, Delivery):
            return (self.delivery.model_dump(mode="json"),)
        return ()


class Script(BaseModel):
    schema_version: str = "1.0"
    title: str
    format_profile: Literal["hook_outro_v1", "explain_first_v1"] = "explain_first_v1"
    language: str = "vi"
    lines: list[ScriptLine] = Field(default_factory=list)
