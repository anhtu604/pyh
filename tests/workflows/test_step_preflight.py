"""Tests for FIX.ESCALATE P5b step_preflight conditional catalog and stage target reporting."""

from __future__ import annotations

from pathlib import Path

from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows.step_preflight import preflight, preflight_storyboard_assets
from tests.visuals.test_medanim_assets import DATA, record

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVER_CATALOG = REPO_ROOT / "library" / "medanim" / "liver-anatomy" / "assets.yaml"


def _seed_r5_project(root: Path, slug: str = "r5-proj") -> tuple[Path, Path]:
    project_dir = root / "projects" / slug
    rev = project_dir / "revisions" / "001"
    for sub in ("script", "storyboard", "workflow", "evidence"):
        (rev / sub).mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "state": "draft_ready",
            "active_revision": "001",
            "artifact_hashes": {},
        },
    )
    write_yaml_atomic(rev / "workflow" / "standards.yaml", {"quality_standard": {"profile": "r5_v1"}})
    write_yaml_atomic(
        rev / "script" / "script.yaml",
        {
            "schema_version": "2.0",
            "title": "Tiêu đề kiểm thử",
            "lines": [{"id": "L01", "text": "Lời đọc mẫu.", "claim_ids": ["C01"]}],
        },
    )
    return project_dir, rev


def test_catalog_absent_ok_without_asset_paths(tmp_path: Path) -> None:
    project_dir, rev = _seed_r5_project(tmp_path)

    # 1. No storyboard yet and no catalog -> valid.
    assert preflight("storyboard_design", project_dir) == []

    # 2. Storyboard exists with StoryShot / non-asset shots and no asset_paths -> absent catalog is still valid.
    write_yaml_atomic(
        rev / "storyboard" / "storyboard.yaml",
        {
            "title": "Test",
            "quality_profile": "r5_v1",
            "scenes": [
                {
                    "id": "S01",
                    "script_line_id": "L01",
                    "narration": "Lời đọc mẫu.",
                    "shots": [
                        {
                            "id": "S01_SH01",
                            "kind": "story",
                            "component": "StoryShot",
                            "asset_paths": [],
                        }
                    ],
                }
            ],
        },
    )
    assert preflight("storyboard_design", project_dir) == []
    assert preflight("voice_prep", project_dir) == []
    assert preflight("shorts_plan", project_dir) == []

    # 2026-12-13 PYH-006: a stale shot declaration may block consumers, but
    # the storyboard writer is about to replace it.
    write_yaml_atomic(
        rev / "storyboard" / "storyboard.yaml",
        {
            "title": "Test",
            "quality_profile": "r5_v1",
            "scenes": [
                {
                    "id": "S01",
                    "script_line_id": "L01",
                    "narration": "Lời đọc mẫu.",
                    "shots": [
                        {
                            "id": "S01_SH01",
                            "kind": "mechanism",
                            "component": "ZoomChain",
                            "asset_paths": ["assets/r5/servier-liver-lobule.png"],
                        }
                    ],
                }
            ],
        },
    )
    assert preflight("storyboard_design", project_dir) == []
    errors = preflight("voice_prep", project_dir)
    assert any("assets/r5/catalog.yaml" in err for err in errors)
    assert any("S01/S01_SH01" in err for err in errors)
    assert any("assets/r5/catalog.yaml" in err for err in preflight("shorts_plan", project_dir))


def test_preflight_reports_stage_target_before_shot(tmp_path: Path) -> None:
    # Seed repo library so verified library asset IDs are discoverable before staging.
    lib_dst = tmp_path / "library" / "medanim" / "liver-anatomy"
    lib_dst.mkdir(parents=True)
    for src_file in LIVER_CATALOG.parent.iterdir():
        if src_file.is_file():
            (lib_dst / src_file.name).write_bytes(src_file.read_bytes())

    project_dir, rev = _seed_r5_project(tmp_path, slug="stage-report")
    report_before = preflight_storyboard_assets(project_dir)

    assert report_before.errors == ()
    assert report_before.r5_active is True
    assert report_before.stage_target == rev / "assets" / "r5"
    assert report_before.catalog_path == rev / "assets" / "r5" / "catalog.yaml"
    assert report_before.catalog_present is False
    assert report_before.staged_asset_ids == ()
    assert "servier-liver-lobule" in report_before.library_asset_ids
    assert "servier-liver-lobule" in report_before.verified_asset_ids
    summary = report_before.summary()
    assert str(rev / "assets" / "r5") in summary
    assert "servier-liver-lobule" in summary

    # Now stage an asset into revision assets/r5/catalog.yaml and verify staged_asset_ids.
    asset_data = record(retrieved_at="2026-11-26").model_dump(mode="json")
    asset_data["file"] = "assets/r5/liver.svg"
    (rev / "assets" / "r5").mkdir(parents=True, exist_ok=True)
    (rev / "assets" / "r5" / "liver.svg").write_bytes(DATA)
    write_yaml_atomic(rev / "assets" / "r5" / "catalog.yaml", {"assets": [asset_data]})

    report_after = preflight_storyboard_assets(project_dir)
    assert report_after.errors == ()
    assert report_after.catalog_present is True
    assert report_after.staged_asset_ids == ("liver",)
    assert report_after.verified_asset_ids[0] == "liver"
    assert "servier-liver-lobule" in report_after.verified_asset_ids
