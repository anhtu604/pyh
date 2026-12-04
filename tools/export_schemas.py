import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.brand import BrandProfile
from healthvideo.domain.clip_plan import ClipPlan
from healthvideo.domain.evidence import EvidenceClaim
from healthvideo.domain.explainer import Explainer
from healthvideo.domain.license_ledger import LicenseLedger
from healthvideo.domain.outline import Outline
from healthvideo.domain.posts import PostSet
from healthvideo.domain.project_v2 import ProjectManifestV2
from healthvideo.domain.pronunciation import PronunciationLexicon
from healthvideo.domain.script import Script
from healthvideo.domain.stage import StageManifest
from healthvideo.domain.storyboard import MECHANISM_2D_VISUALS, Storyboard
from healthvideo.domain.topic import TopicCard
from healthvideo.evidence.screening import ScreeningCriteria, ScreeningDecision
from healthvideo.render.input import RenderInput

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "schemas"
SCHEMAS: dict[str, type[BaseModel]] = {
    "posts.schema.json": PostSet,
    "brand.schema.json": BrandProfile,
    "pronunciation.schema.json": PronunciationLexicon,
    "project-v2.schema.json": ProjectManifestV2,
    "topic-card.schema.json": TopicCard,
    "evidence.schema.json": EvidenceClaim,
    "explainer.schema.json": Explainer,
    "script.schema.json": Script,
    "storyboard.schema.json": Storyboard,
    "render-input.schema.json": RenderInput,
    "stage-manifest.schema.json": StageManifest,
    "asset-manifest.schema.json": AssetManifest,
    "license-ledger.schema.json": LicenseLedger,
    "screening-criteria.schema.json": ScreeningCriteria,
    "screening-decision.schema.json": ScreeningDecision,
    "outline.schema.json": Outline,
    "clip-plan.schema.json": ClipPlan,
}


def _annotate_storyboard_contract(schema: dict[str, object], *, anatomy3d_definition: str) -> None:
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict):
        return
    scene = definitions.get("Scene")
    if not isinstance(scene, dict):
        return

    scene["allOf"] = [
        {
            "if": {"properties": {"visual": {"const": "source_card"}}, "required": ["visual"]},
            "then": {
                "required": ["claim_id", "source_marker", "source_card"],
                "properties": {
                    "claim_id": {"type": "string", "pattern": r"\S"},
                    "source_marker": {"type": "string", "pattern": r"\S"},
                    "source_card": {"$ref": "#/$defs/SourceCard"},
                },
            },
            "else": {"properties": {"source_card": {"type": "null"}}},
        },
        {
            "if": {
                "properties": {"visual": {"const": "evidence_highlight"}},
                "required": ["visual"],
            },
            "then": {
                "required": ["source_marker", "evidence_highlight"],
                "properties": {
                    "source_marker": {"type": "string", "pattern": r"\S"},
                    "evidence_highlight": {"$ref": "#/$defs/EvidenceHighlight"},
                },
            },
        },
        {
            "if": {
                "properties": {"visual": {"enum": list(MECHANISM_2D_VISUALS)}},
                "required": ["visual"],
            },
            "then": {
                "required": ["anatomy"],
                "properties": {"anatomy": {"$ref": "#/$defs/SceneAnatomy"}},
            },
            "else": {"properties": {"anatomy": {"type": "null"}}},
        },
        {
            "if": {"properties": {"visual": {"const": "anatomy_3d"}}, "required": ["visual"]},
            "then": {
                "required": ["anatomy3d"],
                "properties": {"anatomy3d": {"$ref": f"#/$defs/{anatomy3d_definition}"}},
            },
            "else": {"properties": {"anatomy3d": {"type": "null"}}},
        },
        {
            "if": {"properties": {"visual": {"const": "stat_gauge"}}, "required": ["visual"]},
            "then": {
                "required": ["claim_id", "stat_gauge"],
                "properties": {
                    "claim_id": {"type": "string", "pattern": r"\S"},
                    "stat_gauge": {"$ref": "#/$defs/StatGauge"},
                },
            },
            "else": {"properties": {"stat_gauge": {"type": "null"}}},
        },
        {
            "if": {"properties": {"visual": {"const": "kinetic_term"}}, "required": ["visual"]},
            "then": {
                "required": ["kinetic_term"],
                "properties": {
                    "kinetic_term": {"$ref": "#/$defs/KineticTerm"},
                },
            },
            "else": {"properties": {"kinetic_term": {"type": "null"}}},
        },
    ]


def export_schemas(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, model in SCHEMAS.items():
        schema = model.model_json_schema()
        if model in (Storyboard, RenderInput):
            _annotate_storyboard_contract(
                schema,
                anatomy3d_definition="Anatomy3DSpec" if model is Storyboard else "Anatomy3DRenderProps",
            )
        schema["$schema"] = JSON_SCHEMA_DIALECT
        serialized = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
        (output_dir / filename).write_text(f"{serialized}\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Export Pydantic JSON schemas.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args(argv)
    export_schemas(args.output_dir)


if __name__ == "__main__":
    main()
