"""Tests for storyboard/parts handling across revision creation (PYH-001 2026-12-12)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.revisions import create_revision

GOLDEN_V2 = Path("tests/fixtures/golden-project-v2")
FROZEN_NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def _copy_golden_v2(root: Path) -> Path:
    destination = root / "golden-project-v2"
    shutil.copytree(GOLDEN_V2, destination)
    return destination


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _seed_storyboard_with_parts(parent: Path) -> None:
    """Seed S13 in storyboard.yaml with new subject and stale subject in parts/S13.yaml."""
    board_path = parent / "storyboard" / "storyboard.yaml"
    board = read_yaml(board_path)
    scenes = list(board.get("scenes") or [])
    scenes.append(
        {
            "id": "S13",
            "script_line_id": "L13",
            "narration": "Cơ thể phân giải protein cơ khi thiếu dinh dưỡng.",
            "visual": "anatomy_3d",
            "anatomy3d": {"subject": "muscle_protein_turnover"},
        }
    )
    board["scenes"] = scenes
    write_yaml_atomic(board_path, board)

    parts_dir = parent / "storyboard" / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        parts_dir / "S13.yaml",
        {
            "id": "S13",
            "script_line_id": "L13",
            "narration": "Cơ thể phân giải protein cơ khi thiếu dinh dưỡng.",
            "visual": "anatomy_3d",
            "anatomy3d": {"subject": "muscle_tumor_amino_acid_balance"},
            "status": "ok",
        },
    )
    write_yaml_atomic(
        parent / "storyboard" / "parts-checkpoint.yaml",
        {"version": 1, "verified_parts": ["S13"]},
    )
    write_yaml_atomic(
        parent / "storyboard" / "parts-metadata.yaml",
        {"title": board.get("title", "Test")},
    )
    write_yaml_atomic(
        parent / "storyboard" / "parts-validation.yaml",
        {"error": "stale validation error"},
    )


def test_create_revision_drops_stale_storyboard_parts_after_medical_gate(
    tmp_path: Path,
) -> None:
    # PYH-001 2026-12-12: parent passed medical gate; child must not inherit stale parts/.
    project = _copy_golden_v2(tmp_path)
    parent = project / "revisions" / "001"
    _seed_storyboard_with_parts(parent)
    write_yaml_atomic(
        parent / "reviews" / "medical-approval.yaml",
        {"approved": True, "revision": "001"},
    )
    parent_before = _snapshot_tree(parent)
    parent_board_bytes = (parent / "storyboard" / "storyboard.yaml").read_bytes()

    new_rev_id = create_revision(project, "Sửa sau cổng y khoa", now=FROZEN_NOW)

    assert new_rev_id == "002"
    assert _snapshot_tree(parent) == parent_before

    child = project / "revisions" / "002"
    assert not (child / "reviews" / "medical-approval.yaml").exists()
    assert not (child / "storyboard" / "parts").exists()
    assert not (child / "storyboard" / "parts-checkpoint.yaml").exists()
    assert not (child / "storyboard" / "parts-metadata.yaml").exists()
    assert not (child / "storyboard" / "parts-validation.yaml").exists()

    child_board_path = child / "storyboard" / "storyboard.yaml"
    assert child_board_path.read_bytes() == parent_board_bytes
    child_board = read_yaml(child_board_path)
    s13 = next(scene for scene in child_board["scenes"] if scene["id"] == "S13")
    assert s13["anatomy3d"]["subject"] == "muscle_protein_turnover"


def test_create_revision_preserves_storyboard_parts_before_medical_gate(
    tmp_path: Path,
) -> None:
    # PYH-001 2026-12-12: parent has not passed medical gate; parts/ must be copied as before.
    project = _copy_golden_v2(tmp_path)
    parent = project / "revisions" / "001"
    _seed_storyboard_with_parts(parent)
    assert not (parent / "reviews" / "medical-approval.yaml").exists()

    new_rev_id = create_revision(project, "Sửa trước cổng y khoa", now=FROZEN_NOW)

    assert new_rev_id == "002"
    child = project / "revisions" / "002"
    for rel in (
        "storyboard/parts/S13.yaml",
        "storyboard/parts-checkpoint.yaml",
        "storyboard/parts-metadata.yaml",
        "storyboard/parts-validation.yaml",
    ):
        assert (child / rel).is_file()
        assert (child / rel).read_bytes() == (parent / rel).read_bytes()


def test_create_revision_recover_validates_dropped_parts_after_medical_gate(
    tmp_path: Path,
) -> None:
    # PYH-001 2026-12-12: recover=True stays consistent with post-gate omission rules.
    project = _copy_golden_v2(tmp_path)
    parent = project / "revisions" / "001"
    _seed_storyboard_with_parts(parent)
    write_yaml_atomic(
        parent / "reviews" / "medical-approval.yaml",
        {"approved": True, "revision": "001"},
    )
    manifest_path = project / "project.yaml"
    manifest_before = manifest_path.read_bytes()

    new_rev_id = create_revision(project, "Phục hồi sau cổng", now=FROZEN_NOW)
    assert new_rev_id == "002"
    # Simulate manifest switch failure after directory promotion.
    manifest_path.write_bytes(manifest_before)

    recovered = create_revision(project, "Phục hồi sau cổng", now=FROZEN_NOW, recover=True)
    assert recovered == "002"
    assert read_yaml(manifest_path)["active_revision"] == "002"


def test_preflight_ignores_stale_parts_after_medical_gate(tmp_path: Path) -> None:
    # PYH-001 2026-12-12: rev 004 parts/ kept asset paths that post-gate repairs had replaced.
    from healthvideo.workflows.step_preflight import _declared_shot_asset_paths

    root = tmp_path / "rev"
    shot = {"id": "S01_SH01", "asset_paths": ["assets/new.png"]}
    write_yaml_atomic(root / "storyboard/storyboard.yaml", {"scenes": [{"id": "S01", "shots": [shot]}]})
    stale = {"id": "S01", "shots": [{"id": "S01_SH01", "asset_paths": ["assets/old.png"]}]}
    write_yaml_atomic(root / "storyboard/parts/S01.yaml", stale)
    assert "assets/old.png" in {path for _, _, path in _declared_shot_asset_paths(root)}
    write_yaml_atomic(root / "reviews/medical-approval.yaml", {"approved": True})
    assert {path for _, _, path in _declared_shot_asset_paths(root)} == {"assets/new.png"}
