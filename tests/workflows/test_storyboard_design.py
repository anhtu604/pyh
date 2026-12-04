"""Tests for storyboard_validation_error and storyboard_ready diagnostics."""

import re
from datetime import date
from pathlib import Path

import pytest
import yaml

from healthvideo.anatomy3d import catalog
from healthvideo.domain.hook_outro import validate_hook_outro
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import (
    ANATOMY3D_CATALOG_PATH,
    Anatomy3DSpec,
    Storyboard,
)
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import runner, storyboard_design, storyboard_parts
from healthvideo.workflows.factory_standards import STYLE_SPEC_FILE, pin_standards
from healthvideo.workflows.storyboard_design import (
    storyboard_failure,
    storyboard_ready,
    storyboard_validation_error,
)
from tests.helpers import create_v2_project_fixture

REV = Path("revisions/001")
REFERENCE = (
    ANATOMY3D_CATALOG_PATH.parents[1] / ".agents/skills/pyh-storyboard-director/references/anatomy3d.md"
)


def test_anatomy3d_reference_examples_validate():
    blocks = re.findall(r"```yaml\n(.*?)\n```", REFERENCE.read_text(encoding="utf-8"), re.DOTALL)
    examples = [yaml.safe_load(block) for block in blocks]
    assert [[scene["id"] for scene in scenes] for scenes in examples] == [["S03", "S04"], ["S09"]]
    for scenes in examples:
        for scene in scenes:
            assert scene["visual"] == "anatomy_3d"
            spec = Anatomy3DSpec.model_validate(scene["anatomy3d"])
            line_count = len([line for line in scene["narration"].splitlines() if line.strip()])
            assert all(item.line <= line_count for item in (*spec.beats, *spec.flows, *spec.labels))
            assert len(spec.labels) <= 2


def test_storyboard_prompt_catalog_is_generated(monkeypatch):
    loaded = catalog.load_catalog(ANATOMY3D_CATALOG_PATH)
    expected = {
        "template": Anatomy3DSpec.model_json_schema()["properties"]["template"]["enum"],
        "organs / flows.vessel": sorted(loaded.assets),
        "labels.anchor": sorted(loaded.assets.keys() | catalog.KNOWN_SUB_ANCHORS),
        "beats.histology": sorted(catalog.KNOWN_HISTOLOGY),
        "flows.particles": sorted(catalog.KNOWN_PARTICLES),
    }

    def prompt_keys():
        prompt = storyboard_design.anatomy3d_prompt_context()
        rows = re.findall(r"^- `([^`]+)` — (.*)$", prompt, re.MULTILINE)
        return {field: values.split(", ") for field, values in rows}

    assert prompt_keys() == expected
    monkeypatch.setattr(storyboard_design, "load_catalog", lambda _: loaded)
    loaded.assets["example_organ"] = loaded.assets["liver"]
    assert "example_organ" in prompt_keys()["organs / flows.vessel"]
    assert "example_organ" in prompt_keys()["labels.anchor"]


@pytest.mark.parametrize("use_fixer", [False, True])
def test_storyboard_agent_prompt_contains_catalog(tmp_path, use_fixer):
    project = create_v2_project_fixture(tmp_path / "projects")
    entry = runner.QueueEntry(slug=project.name, title="T", question="Q", added=date(2026, 12, 5))
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: runner.WorkflowState.DRAFT_READY,
        reject_note=lambda _: "Sửa cảnh S03" if use_fixer else None,
        python_steps={},
        changed_code_paths=lambda _: [],
    )

    prompt = runner._build_step_prompt(tmp_path, deps, entry, project, "storyboard_design", use_fixer=use_fixer)

    assert prompt.count("## Khóa giải phẫu 3D hợp lệ") == 1
    assert re.search(r"^- `labels.anchor` — .*\bkidney_cortex_l\b", prompt, re.MULTILINE)
    assert re.search(r"^- `beats.histology` — .*\bhepatic_lobule\b", prompt, re.MULTILINE)
    assert "print(anatomy3d_prompt_context())" not in prompt
    assert prompt.index("## Khóa giải phẫu 3D hợp lệ") < prompt.index("## Quy tắc cứng")


@pytest.mark.parametrize(
    ("narration", "accepted"),
    [
        ("Giữ\tnguyên.\r\nĐọc tiếp!", True),
        ("Đổi nguyên.\nĐọc tiếp!", False),
        ("Giữ nguyên!\nĐọc tiếp!", False),
        ("Gi ữ nguyên.\nĐọc tiếp!", False),
    ],
)
def test_narration_alignment_in_migration_parts_and_hook_outro(tmp_path, narration, accepted):
    project = create_v2_project_fixture(tmp_path / "projects", state=runner.WorkflowState.DRAFT_READY)
    root = project / REV
    script_path = root / "script/script.yaml"
    board_path = root / "storyboard/storyboard.yaml"
    script_data = read_yaml(script_path)
    script_data["lines"][0]["text"] = "Giữ nguyên. Đọc tiếp!"
    write_yaml_atomic(script_path, script_data)
    board_data = read_yaml(board_path)
    board_data["scenes"][0]["narration"] = narration
    write_yaml_atomic(board_path, board_data)

    storyboard_parts.migrate(root)
    part_path = root / "storyboard/parts/S01.yaml"
    part = read_yaml(part_path)
    assert part["status"] == ("ok" if accepted else "invalid")
    # A newly authored part can claim success, so check validation independently of migration.
    part["status"] = "ok"
    part.pop("validation_error", None)
    write_yaml_atomic(part_path, part)
    assert storyboard_parts.part_status(root)["S01"] == ("ok" if accepted else "invalid")

    script, board = Script.model_validate(script_data), Storyboard.model_validate(board_data)
    if accepted:
        validate_hook_outro(script, board)
    else:
        with pytest.raises(ValueError, match="line and scene mismatch: S01"):
            validate_hook_outro(script, board)


def test_anatomy3d_part_schema_error_reaches_repair_context(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    root = project / REV
    board = read_yaml(root / "storyboard/storyboard.yaml")
    scene = board["scenes"][0]
    scene.update(visual="anatomy_3d", anatomy3d={
        "template": "organ_zoom", "organs": ["lvier"], "zoom_chain": ["Gan"],
    })
    scene_id = scene["id"]
    write_yaml_atomic(root / f"storyboard/parts/{scene_id}.yaml", {
        **scene, "script_sha256": storyboard_parts.script_hashes(root)[scene_id],
    })

    status, reason = storyboard_parts.part_details(root)[scene_id]
    assert status == "invalid"
    assert f"Scene {scene_id}: anatomy3d.organs.0:" in reason
    assert "Khóa hợp lệ gần nhất: liver" in storyboard_parts.prompt_context(root)


def test_anatomy3d_schema_error_names_scene_path_and_suggested_key(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    story_path = project / REV / "storyboard/storyboard.yaml"
    board = read_yaml(story_path)
    scene = board["scenes"][0]
    scene.update(visual="anatomy_3d", anatomy3d={
        "template": "organ_zoom", "organs": ["lvier"], "zoom_chain": ["Gan"],
    })
    write_yaml_atomic(story_path, board)
    failure = storyboard_failure(project)
    assert failure is not None
    assert failure.target.scene == scene["id"]
    assert failure.target.field == "anatomy3d.organs.0"
    assert "Khóa hợp lệ gần nhất: liver" in failure.message


def test_anatomy3d_precheck_error_reaches_repair_context(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    root = project / REV
    story_path = root / "storyboard/storyboard.yaml"
    board = read_yaml(story_path)
    scene = next(scene for scene in board["scenes"] if scene["visual"] == "comparison")
    del scene["anatomy"]
    del scene["beats"]
    scene.update(visual="anatomy_3d", anatomy3d={
        "template": "organ_zoom", "organs": ["liver"], "zoom_chain": ["Gan"],
        "labels": [{"line": 1, "anchor": "liver", "text": "Gan"}] * 3,
    })
    write_yaml_atomic(story_path, board)
    failure = storyboard_failure(project)
    assert failure is not None
    findings = (failure.details or {}).get("findings", [])
    assert any(f.get("field") == "anatomy3d.labels" for f in findings), failure.message
    finding = next(f for f in findings if f.get("field") == "anatomy3d.labels")
    assert finding["scenes"] == [scene["id"]]
    assert "tối đa 2 nhãn" in finding["message"]
    assert storyboard_parts.enabled(root)
    assert storyboard_parts.invalidate_scene(root, failure)
    repair_context = storyboard_parts.prompt_context(root)
    assert f"Scene {scene['id']}: anatomy3d.labels tối đa 2 nhãn" in repair_context


def test_storyboard_validation_error_none_when_fixture_valid(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    assert storyboard_validation_error(project) is None
    assert storyboard_ready(project) is True


def test_storyboard_validation_error_surfaces_missing_and_pydantic_failures(tmp_path):
    missing_dir = tmp_path / "no-project"
    missing_dir.mkdir(parents=True, exist_ok=True)
    assert storyboard_validation_error(missing_dir) == "thiếu project.yaml"
    assert storyboard_ready(missing_dir) is False

    project = create_v2_project_fixture(tmp_path / "projects")
    sb_path = project / REV / "storyboard/storyboard.yaml"
    sb_path.unlink()
    assert storyboard_validation_error(project) == "thiếu storyboard/storyboard.yaml"
    assert storyboard_ready(project) is False

    write_yaml_atomic(sb_path, {"schema_version": "1.0", "scenes": "not-a-list"})
    err = storyboard_validation_error(project)
    assert err is not None and err.startswith("storyboard/storyboard.yaml lỗi:")


def test_storyboard_validation_error_surfaces_layout_and_asset_hash_failures(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    sb_path = project / REV / "storyboard/storyboard.yaml"
    sb_data = read_yaml(sb_path)
    # Remove timing / break scene duration so layout or validation reports concrete cause.
    sb_data["scenes"][0]["duration_frames"] = 0
    write_yaml_atomic(sb_path, sb_data)
    err = storyboard_validation_error(project)
    assert err is not None and (
        "duration_frames" in err or "storyboard/storyboard.yaml lỗi:" in err
    )

    project2 = create_v2_project_fixture(tmp_path / "projects2")
    manifest_path = project2 / REV / "assets/asset-manifest.yaml"
    manifest_data = read_yaml(manifest_path)
    if manifest_data.get("assets"):
        first_asset = manifest_data["assets"][0]
        if first_asset.get("sha256"):
            first_asset["sha256"] = "0" * 64
            write_yaml_atomic(manifest_path, manifest_data)
            hash_err = storyboard_validation_error(project2)
            assert hash_err is not None and "sha256" in hash_err.lower()


def test_storyboard_validation_error_checks_style_a_mascot_pose_when_pinned(tmp_path):
    project = create_v2_project_fixture(tmp_path / "projects")
    spec = tmp_path / STYLE_SPEC_FILE
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# Style A\n", encoding="utf-8")
    pin_standards(tmp_path, project)

    sb_path = project / REV / "storyboard/storyboard.yaml"
    sb_data = read_yaml(sb_path)
    # On explain_first / non-outro scene with Style A active, bogus mascot_pose fails validation.
    sb_data["scenes"][0]["mascot_pose"] = "nonexistent_pose"
    write_yaml_atomic(sb_path, sb_data)
    err = storyboard_validation_error(project)
    assert err is not None
