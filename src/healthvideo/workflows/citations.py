"""Resolve public source markers to validated ledger records."""

from collections.abc import Mapping, Sequence
from typing import Any

from healthvideo.domain.evidence import EvidenceClaim, SourceRecord
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, SourceCard


class SceneCitationError(ValueError):
    def __init__(self, scene: str, field: str, message: str):
        self.scene = scene
        self.field = field
        super().__init__(f"Scene {scene}: {message}")


def resolve_citations(
    script: Script,
    ledger: Mapping[str, Any],
    scenes: Sequence[Scene],
    *,
    strict_line_ids: bool = False,
) -> dict[str, list[SourceRecord]]:
    records = {
        record.id: record
        for record in (
            SourceRecord.model_validate(item) for item in ledger.get("records", [])
        )
    }
    claims = {
        claim.id: claim
        for claim in (
            EvidenceClaim.model_validate(item) for item in ledger.get("claims", [])
        )
    }
    lines_by_id = {line.id: line for line in script.lines}
    citations: dict[str, list[SourceRecord]] = {}
    for index, scene in enumerate(scenes):
        if (scene.on_screen_text and any(char.isdigit() for char in scene.on_screen_text)
                and (scene.claim_id not in claims or not scene.source_marker)):
            raise SceneCitationError(scene.id, "on_screen_text",
                                     "on_screen_text numbers require a ledger claim/source mapping")
        if (scene.visual == "stat_gauge" or scene.stat_gauge is not None) and (
            not scene.claim_id or scene.claim_id not in claims
        ):
            raise ValueError(f"Scene {scene.id}: stat_gauge requires a valid claim_id in ledger")
        if scene.source_card is not None:
            expected = SourceCard.from_ledger(ledger, scene.claim_id or "", scene.source_card.source_id)
            if scene.source_card != expected:
                raise ValueError(f"Scene {scene.id}: source card must match evidence ledger exactly")
        if scene.evidence_highlight is not None:
            source_id = scene.evidence_highlight.source_id
            if source_id is not None and (
                scene.claim_id not in claims or source_id not in records
                or source_id not in claims[scene.claim_id].sources
            ):
                raise ValueError(f"Scene {scene.id}: source crop must belong to claim in ledger")
        if strict_line_ids:
            line = lines_by_id.get(scene.script_line_id or "")
            if index == 0 and line is not None and line.claim_id and not line.source_marker:
                raise ValueError("hook claim requires source marker")
            if line is None or line.claim_id != scene.claim_id or line.source_marker != scene.source_marker:
                raise ValueError(f"Scene {scene.id} claim/source marker mismatches script line")
        else:
            if scene.source_marker is None:
                continue
            line = next(
                (item for item in script.lines if item.source_marker == scene.source_marker and item.claim_id == scene.claim_id),
                None,
            )
            if line is None:
                raise ValueError(f"Render scene {scene.id} shows {scene.source_marker} without a script claim/source mapping")
        if line.claim_id is not None:
            claim = claims.get(line.claim_id)
            if claim is None:
                raise ValueError(f"Script line {line.id} refers to undefined claim {line.claim_id}")
            if strict_line_ids:
                for source_id in claim.sources:
                    if source_id not in records:
                        raise ValueError(f"Script line {line.id} cites undefined source {source_id}")
        if scene.source_marker is None:
            continue
        if line.claim_id is None:
            raise ValueError(f"Scene {scene.id} has source marker without claim")
        claim = claims[line.claim_id]
        cited = []
        for source_id in claim.sources:
            record = records.get(source_id)
            if record is None:
                raise ValueError(f"Script line {line.id} cites undefined source {source_id}")
            cited.append(record)
        if not cited:
            raise ValueError(f"Scene {scene.id} marker has no source")
        existing = citations.get(scene.source_marker)
        if existing is not None and [item.id for item in existing] != [item.id for item in cited]:
            raise ValueError(f"Scene {scene.id} reuses marker for a different source mapping")
        citations[scene.source_marker] = cited
    return citations
