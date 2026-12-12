"""Regression tests for 3D.28: checkpoint scope isolation, HEAD-aware guards, unified medical gate verification, and wait_dependency audit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from healthvideo import agents
from healthvideo.company import ModelSlot
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.tts import pronunciation as pronunciation_module
from healthvideo.workflows import (
    audit,
    doctor_questions,
    gate_review,
    holds,
    incidents,
    package,
    produce,
    repair_service,
    review,
    runner,
    shorts_plan,
)
from healthvideo.workflows import product_review as pr
from tests.helpers import (
    create_v2_project_fixture,
    write_critic_review_fixture,
    write_posts_fixture,
)
from tests.workflows.test_runner import _setup_station12_revise_project

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures/3d28_pyh001"
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
SLOT_A = ModelSlot(cli="codex", model="gpt-6.1-sol")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def _init_git(root: Path, initial_files: dict[str, str]) -> str:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")
    for rel, content in initial_files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(root, "add", *sorted(initial_files))
    _git(root, "commit", "-m", "initial commit")
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _seed_revise_product_repo(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    project, rev, _outro = _setup_station12_revise_project(tmp_path)
    registry = tmp_path / "video/src/anatomy/registry.ts"
    r5_scene = tmp_path / "video/src/scenes/R5ShotScene.tsx"
    registry.parent.mkdir(parents=True, exist_ok=True)
    r5_scene.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("export const REGISTRY = ['liver'];\n", encoding="utf-8")
    r5_scene.write_text("export const R5ShotScene = () => null;\n", encoding="utf-8")
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test User")
    _git(
        tmp_path,
        "add",
        "video/src/anatomy/registry.ts",
        "video/src/scenes/R5ShotScene.tsx",
        "video/src/scenes/OutroScene.tsx",
    )
    _git(tmp_path, "commit", "-m", "initial shared video sources")
    return project, rev, registry, r5_scene


def test_revise_product_checkpoint_ignores_concurrent_shared_code_commit(tmp_path: Path) -> None:
    """Reproduce 2026-12-06 ticket 68e8129f5e76: concurrent commit during revise_product must survive."""
    project, rev, registry, r5_scene = _seed_revise_product_repo(tmp_path)
    skin_file = tmp_path / "video/src/anatomy/SkinBarrierCrossSection.tsx"
    sb_path = rev / "storyboard/storyboard.yaml"
    calls = 0

    def invoke_with_concurrent_commit(agents_seq, prompt, *, cwd, log_dir, step, **_kwargs):
        nonlocal calls
        calls += 1
        log_dir.mkdir(parents=True, exist_ok=True)
        if step == "revise_product":
            # Simulate a dev-lead squash-merge (a3515ce) landing mid-turn on master.
            skin_file.write_text("export const SkinBarrierCrossSection = () => <svg />;\n", encoding="utf-8")
            registry.write_text("export const REGISTRY = ['liver', 'skin_barrier_cross_section'];\n", encoding="utf-8")
            r5_scene.write_text("export const R5ShotScene = () => <div data-r5 />;\n", encoding="utf-8")
            _git(
                cwd,
                "add",
                "video/src/anatomy/SkinBarrierCrossSection.tsx",
                "video/src/anatomy/registry.ts",
                "video/src/scenes/R5ShotScene.tsx",
            )
            _git(cwd, "commit", "-m", "squash-merge skin_barrier_cross_section")

            # Valid surgical presentation edit inside assigned S02.
            sb = read_yaml(sb_path)
            sb["scenes"][1]["anatomy"]["motion"] = "Adjusted surgical pacing"
            write_yaml_atomic(sb_path, sb)
            return agents.AgentResult(agents_seq[0].cli, True, False, log_dir / "revise.log")

        # Next cycle after rebuild request.
        assert "S02" in prompt or step == "product_review"
        pr.hold(rev, pr.render_hash(project))
        write_yaml_atomic(
            rev / pr.REPORT,
            {"scores": dict.fromkeys(pr.CRITERIA, 8), "summary": "OK", "issues": []},
        )
        return agents.AgentResult(agents_seq[0].cli, True, False, log_dir / "review.log")

    state = {"value": WorkflowState.PRODUCTION_IN_PROGRESS}

    def fake_produce(_proj: Path) -> None:
        (rev / "renders/video.mp4").write_bytes(b"rendered-mp4-v2")
        (rev / pr.RENDER_MANIFEST).write_text(
            json.dumps({"version": 1, "input_hash": "2" * 64, "pronunciation_sha256": pr.current_pronunciation_sha256(rev) or "pron"}),
            encoding="utf-8",
        )

    def fake_submit(_proj: Path) -> None:
        pr.mark_submitted(rev)
        state["value"] = WorkflowState.AWAITING_VIDEO_REVIEW

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: state["value"],
        reject_note=lambda _: None,
        python_steps={"produce": fake_produce, "submit_video": fake_submit},
        changed_code_paths=lambda _: [],
        invoke=invoke_with_concurrent_commit,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)

    assert report.blocked == []
    assert calls >= 1
    assert skin_file.is_file()
    assert "skin_barrier_cross_section" in registry.read_text(encoding="utf-8")
    assert "data-r5" in r5_scene.read_text(encoding="utf-8")
    assert read_yaml(sb_path)["scenes"][1]["anatomy"]["motion"] == "Adjusted surgical pacing"


def test_revise_product_restore_still_reverts_bad_revision_edit_without_touching_new_commit(tmp_path: Path) -> None:
    """When revise_product violates revision scope, restore_repair rolls back revision YAML only, not HEAD."""
    project, rev, registry, r5_scene = _seed_revise_product_repo(tmp_path)
    skin_file = tmp_path / "video/src/anatomy/SkinBarrierCrossSection.tsx"
    sb_path = rev / "storyboard/storyboard.yaml"
    orig_sb = sb_path.read_bytes()
    calls = 0

    def bad_revision_invoke(agents_seq, _prompt, *, cwd, log_dir, step, **_kwargs):
        nonlocal calls
        calls += 1
        assert step == "revise_product"
        log_dir.mkdir(parents=True, exist_ok=True)
        if calls == 1:
            # Concurrent commit lands on HEAD during the first turn.
            skin_file.write_text("export const SkinBarrierCrossSection = () => <svg />;\n", encoding="utf-8")
            registry.write_text("export const REGISTRY = ['liver', 'skin_barrier_cross_section'];\n", encoding="utf-8")
            r5_scene.write_text("export const R5ShotScene = () => <div data-r5 />;\n", encoding="utf-8")
            _git(
                cwd,
                "add",
                "video/src/anatomy/SkinBarrierCrossSection.tsx",
                "video/src/anatomy/registry.ts",
                "video/src/scenes/R5ShotScene.tsx",
            )
            _git(cwd, "commit", "-m", "squash-merge skin_barrier_cross_section")

        # Content agent tampers with locked S01 narration inside the revision.
        sb = read_yaml(sb_path)
        sb["scenes"][0]["narration"] = f"Tampered locked S01 narration {calls}"
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(agents_seq[0].cli, True, False, log_dir / f"revise-{calls}.log")

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda _: pytest.fail("produce must not run")},
        changed_code_paths=lambda _: [],
        invoke=bad_revision_invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)

    assert calls == 2
    assert report.blocked == [project.name]
    assert "Repair scope violation" in (tmp_path / "topics/logs" / project.name / "blocked.txt").read_text(encoding="utf-8")
    # Revision storyboard was cleanly rolled back, while committed shared files remain untouched.
    assert sb_path.read_bytes() == orig_sb
    assert skin_file.is_file()
    assert "skin_barrier_cross_section" in registry.read_text(encoding="utf-8")
    assert "data-r5" in r5_scene.read_text(encoding="utf-8")


def test_shared_code_guard_is_head_aware(tmp_path: Path) -> None:
    """Concurrent commits moving HEAD must not trigger false shared_code_violation or revert to pre-HEAD."""
    slug = "fixture-topic-a"
    _init_git(
        tmp_path,
        {
            "video/src/anatomy/registry.ts": "export const REGISTRY = ['liver'];\n",
            "src/healthvideo/sample.py": "VALUE = 1\n",
        },
    )
    project_dir = tmp_path / "projects" / slug
    (project_dir / "revisions/001/storyboard").mkdir(parents=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": "production_in_progress",
            "active_revision": "001",
        },
    )
    registry = tmp_path / "video/src/anatomy/registry.ts"
    sample_py = tmp_path / "src/healthvideo/sample.py"
    log_dir = tmp_path / "topics/logs" / slug

    # Subcase 1: preexisting dirty shared file gets committed onto HEAD mid-turn -> clean pass.
    registry.write_text("export const REGISTRY = ['liver', 'skin'];\n", encoding="utf-8")

    def commit_only_runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        _git(tmp_path, "add", "video/src/anatomy/registry.ts")
        _git(tmp_path, "commit", "-m", "commit preexisting dirty registry")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    res1 = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa trình bày.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="storyboard_director",
        slug=slug,
        step="revise_product",
        runner=commit_only_runner,
        now=lambda: NOW,
    )
    assert res1.ok is True
    assert res1.failure_kind is None
    assert "skin" in registry.read_text(encoding="utf-8")
    assert list(log_dir.glob("*-shared-code-violation.patch")) == []

    # Subcase 2: HEAD moves on registry.ts AND content agent modifies sample.py -> only sample.py reverted/ticketed.
    registry.write_text("export const REGISTRY = ['liver', 'skin', 'pending'];\n", encoding="utf-8")

    def commit_plus_bad_write_runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        _git(tmp_path, "add", "video/src/anatomy/registry.ts")
        _git(tmp_path, "commit", "-m", "commit registry v2")
        sample_py.write_text("VALUE = 999  # unauthorized agent write\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    res2 = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa trình bày.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="storyboard_director",
        slug=slug,
        step="revise_product",
        runner=commit_plus_bad_write_runner,
        now=lambda: NOW,
    )
    assert res2.ok is False
    assert res2.failure_kind == "shared_code_violation"
    assert "pending" in registry.read_text(encoding="utf-8")
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert len(list(log_dir.glob("*-shared-code-violation.patch"))) == 1


def test_repair_service_scope_and_restore_are_head_aware(tmp_path: Path) -> None:
    """repair_service._check_scope and _restore_workspace must preserve new HEAD commits."""
    head_before = _init_git(
        tmp_path,
        {
            "src/existing.py": "VAL = 1\n",
            "src/assigned.py": "ASSIGNED = 1\n",
        },
    )
    assigned = tmp_path / "src/assigned.py"
    existing = tmp_path / "src/existing.py"
    backup_dir = tmp_path / "cache/repair-backups"
    before_bytes, before_paths, _ = repair_service._capture_backups(tmp_path, [assigned], backup_dir)

    # New commit lands on HEAD while repair_service holds pre-HEAD snapshot.
    new_mod = tmp_path / "src/new_mod.py"
    new_mod.write_text("NEW_MOD = True\n", encoding="utf-8")
    existing.write_text("VAL = 2\n", encoding="utf-8")
    _git(tmp_path, "add", "src/new_mod.py", "src/existing.py")
    _git(tmp_path, "commit", "-m", "concurrent commit")

    # _check_scope allows the new HEAD commit and still detects assigned edits.
    assigned.write_text("ASSIGNED = 2\n", encoding="utf-8")
    changed = repair_service._check_scope(
        tmp_path, [assigned], before_bytes, before_paths, head_before=head_before,
    )
    assert changed == ["src/assigned.py"]

    # _restore_workspace rolls back assigned.py without deleting new_mod.py or reverting existing.py.
    repair_service._restore_workspace(tmp_path, before_bytes, before_paths, head_before=head_before)
    assert assigned.read_text(encoding="utf-8") == "ASSIGNED = 1\n"
    assert new_mod.is_file() and new_mod.read_text(encoding="utf-8") == "NEW_MOD = True\n"
    assert existing.read_text(encoding="utf-8") == "VAL = 2\n"


def test_unified_medical_gate_checks_with_pyh001_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """All gate callers use verify_approval_hashes (honoring hash_scheme) and reject unsynced drift."""
    profile = tmp_path / "pronunciation.vi.yaml"
    write_yaml_atomic(
        profile,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "evidence", "spoken": "e-vi-đần", "needs_doctor_review": False},
                {"written": "glycerol", "spoken": "gli-xê-rôn", "needs_doctor_review": False},
            ],
        },
    )
    monkeypatch.setattr(pronunciation_module, "PRONUNCIATION_PROFILE_PATH", profile)

    add_to_queue(tmp_path, QueueEntry(slug="muoi-va-huyet-ap-v2", title="PYH-001", question="Q?", added=date(2026, 12, 5)))
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"

    # Seed S04 using the real PYH-001 before/after anatomy3d presentation fixture.
    s04_before = read_yaml(FIXTURE_DIR / "s04-before.yaml")
    s04_after = read_yaml(FIXTURE_DIR / "s04-after.yaml")
    meta = read_yaml(FIXTURE_DIR / "medical-approval-metadata.yaml")

    sb_path = rev / "storyboard/storyboard.yaml"
    script_path = rev / "script/script.yaml"
    sb = read_yaml(sb_path)
    script_data = read_yaml(script_path)
    sb["scenes"][3]["visual"] = s04_before["visual"]
    sb["scenes"][3]["anatomy"] = None
    sb["scenes"][3].pop("beats", None)
    sb["scenes"][3].pop("shots", None)
    sb["scenes"][3]["anatomy3d"] = s04_before["anatomy3d"]
    sb["scenes"][3]["narration"] = s04_before["narration"]
    script_data["lines"][3]["text"] = s04_before["narration"]
    write_yaml_atomic(sb_path, sb)
    write_yaml_atomic(script_path, script_data)
    write_critic_review_fixture(project)

    record = gate_review.approve_gate(project, GateKind.MEDICAL, reviewer=meta["reviewer"], now=NOW)
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    manifest = ProjectManifestV2.model_validate(read_yaml(project / "project.yaml"))

    # Case 1: Legacy approval without hash_scheme where raw hash_reviewed_artifacts(paths) differs.
    raw_whole = canonical_json_hash(read_yaml(profile))
    legacy_payload = record.model_dump(mode="json")
    legacy_payload.pop("hash_scheme", None)
    legacy_payload["artifact_hashes"]["profiles/pronunciation.vi.yaml"] = raw_whole
    write_yaml_atomic(approval_path, legacy_payload)

    assert gate_review.verify_approval_hashes(rev, GateApprovalRecord.model_validate(legacy_payload))["valid"] is True
    assert shorts_plan.missing_dependencies(project) == ()
    assert produce._ensure_v2_medical_approval_current(rev).reviewer == meta["reviewer"]
    assert package._ensure_v2_gate_approval(rev, GateKind.MEDICAL).reviewer == meta["reviewer"]
    assert review.approval_is_stale(project, manifest, GateKind.MEDICAL) is False

    # Case 2: Unsynced storyboard presentation edit (S04.anatomy3d portal_vein -> renal_artery_left)
    # must consistently report invalid/missing across gate_review, shorts_plan, produce, package, review, and runner.
    before_repair = pr.repair_files(project)
    sb_updated = read_yaml(sb_path)
    sb_updated["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
    write_yaml_atomic(sb_path, sb_updated)

    loaded_legacy = GateApprovalRecord.model_validate(read_yaml(approval_path))
    assert gate_review.verify_approval_hashes(rev, loaded_legacy)["valid"] is False
    assert shorts_plan.missing_dependencies(project) == ("reviews/medical-approval.yaml",)
    with pytest.raises(ValueError, match="current medical approval"):
        produce._ensure_v2_medical_approval_current(rev)
    with pytest.raises(ValueError, match="current medical approval"):
        package._ensure_v2_gate_approval(rev, GateKind.MEDICAL)
    assert review.approval_is_stale(project, manifest, GateKind.MEDICAL) is True
    assert any("reviews/medical-approval.yaml" in err for err in runner.validate_step_outputs(tmp_path, project.name, "revise_product"))

    # Case 3: Once finalize_product_repair syncs the presentation hash on legacy approval, all callers pass again.
    pr.finalize_product_repair(project, before_repair, guidance_brief="Sửa nhãn mạch S04.")
    assert shorts_plan.missing_dependencies(project) == ()
    produce._ensure_v2_medical_approval_current(rev)
    package._ensure_v2_gate_approval(rev, GateKind.MEDICAL)
    assert review.approval_is_stale(project, manifest, GateKind.MEDICAL) is False
    assert not any("medical-approval.yaml" in err for err in runner.validate_step_outputs(tmp_path, project.name, "revise_product"))


def test_audit_flags_wait_dependency_when_gate_artifact_is_valid(tmp_path: Path) -> None:
    """audit_root detects projects stuck in wait_dependency for an existing, gate-valid approval."""
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS An", now=NOW)
    slug = project.name

    # Seed block hold indicating wait_dependency on reviews/medical-approval.yaml.
    with holds.edit(holds.path_for(tmp_path, slug)) as hold_data:
        hold_data["block"] = {
            "reason": "Đầu vào bước shorts_plan:\n- reviews/medical-approval.yaml\n",
            "incident": {
                "revision": "001",
                "station": "shorts_plan",
                "code": "missing_inputs",
                "target": {"file": "posts/shorts-plan.yaml"},
                "input_hash": "0" * 64,
                "klass": "deterministic_data",
                "message": "reviews/medical-approval.yaml",
                "details": {"missing": ["reviews/medical-approval.yaml"]},
            },
        }

    rep_valid = audit.audit_root(tmp_path, now=NOW)
    satisfied = [v for v in rep_valid.violations if v.code == audit.CODE_WAIT_DEPENDENCY_SATISFIED]
    assert len(satisfied) == 1
    assert satisfied[0].slug == slug
    assert satisfied[0].station == "shorts_plan"
    assert satisfied[0].details["missing_file"] == "reviews/medical-approval.yaml"

    # If the approval is genuinely stale (storyboard modified without sync), audit must NOT flag wait_dependency_satisfied.
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][0]["narration"] += " Sửa y khoa."
    write_yaml_atomic(sb_path, sb)

    rep_stale = audit.audit_root(tmp_path, now=NOW)
    assert not any(v.code == audit.CODE_WAIT_DEPENDENCY_SATISFIED for v in rep_stale.violations)


def _seed_pyh001_presentation_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, Any], dict[str, Any]]:
    profile = tmp_path / "pronunciation.vi.yaml"
    write_yaml_atomic(
        profile,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "evidence", "spoken": "e-vi-đần", "needs_doctor_review": False},
                {"written": "glycerol", "spoken": "gli-xê-rôn", "needs_doctor_review": False},
            ],
        },
    )
    monkeypatch.setattr(pronunciation_module, "PRONUNCIATION_PROFILE_PATH", profile)
    add_to_queue(tmp_path, QueueEntry(slug="muoi-va-huyet-ap-v2", title="PYH-001", question="Q?", added=date(2026, 12, 5)))
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    s04_before = read_yaml(FIXTURE_DIR / "s04-before.yaml")
    s04_after = read_yaml(FIXTURE_DIR / "s04-after.yaml")
    sb_path = rev / "storyboard/storyboard.yaml"
    script_path = rev / "script/script.yaml"
    sb = read_yaml(sb_path)
    script_data = read_yaml(script_path)
    sb["scenes"][3]["visual"] = s04_before["visual"]
    sb["scenes"][3]["anatomy"] = None
    sb["scenes"][3].pop("beats", None)
    sb["scenes"][3].pop("shots", None)
    sb["scenes"][3]["anatomy3d"] = s04_before["anatomy3d"]
    sb["scenes"][3]["narration"] = s04_before["narration"]
    script_data["lines"][3]["text"] = s04_before["narration"]
    write_yaml_atomic(sb_path, sb)
    write_yaml_atomic(script_path, script_data)
    write_critic_review_fixture(project)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="Tu", now=datetime(2026, 11, 20, tzinfo=UTC))
    manifest_data = read_yaml(project / "project.yaml")
    manifest_data["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_data)
    write_posts_fixture(rev)
    # Record a Station 12 product-review round so snapshot has the approved storyboard preimage.
    (rev / "renders").mkdir(parents=True, exist_ok=True)
    pron_sha = pr.current_pronunciation_sha256(rev) or "pron-sha"
    (rev / pr.RENDER_MANIFEST).write_text(
        json.dumps({"version": 1, "input_hash": "1" * 64, "pronunciation_sha256": pron_sha}),
        encoding="utf-8",
    )
    (rev / "renders/video.mp4").write_bytes(b"rendered-mp4-v1")
    pr.hold(rev, "1" * 64)
    write_yaml_atomic(
        rev / pr.REPORT,
        {
            "scores": {**dict.fromkeys(pr.CRITERIA, 8), "hinh_ro": 6},
            "summary": "S04 cần chỉnh nhãn mạch.",
            "issues": [{
                "at": "S04",
                "criterion": "hinh_ro",
                "problem": "Nhãn mạch chưa khớp.",
                "fix": "Đổi sang renal_artery_left.",
                "fixable": True,
            }],
        },
    )
    pr.record_review(project, pr.render_hash(project))
    t_source_ns = time.time_ns() - 600_000_000_000
    t_render_ns = time.time_ns() - 60_000_000_000
    for p in [*rev.rglob("*.yaml"), project / "project.yaml", profile]:
        if p.is_file():
            os.utime(p, ns=(t_source_ns, t_source_ns))
    for p in (rev / "renders/video.mp4", rev / pr.RENDER_MANIFEST):
        os.utime(p, ns=(t_render_ns, t_render_ns))
    assert pr.render_is_stale(project) is False
    assert pr.next_product_action(project, root=tmp_path) == "revise_product"
    return project, rev, s04_before, s04_after


def test_round2_presentation_recovery_syncs_and_unblocks_shorts_plan_and_produce(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 3D.28 R2 (a): presentation-only S04.anatomy3d drift auto-recovers and unblocks runner."""
    project, rev, _s04_before, s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    sb_path = rev / "storyboard/storyboard.yaml"
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    old_sb_hash = read_yaml(approval_path)["artifact_hashes"]["storyboard/storyboard.yaml"]

    # Simulate interrupted revise_product that edited S04.anatomy3d without finalizing.
    sb = read_yaml(sb_path)
    sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
    write_yaml_atomic(sb_path, sb)

    assert gate_review.verify_approval_hashes(rev, GateApprovalRecord.model_validate(read_yaml(approval_path)))["valid"] is False
    assert shorts_plan.missing_dependencies(project) == ("reviews/medical-approval.yaml",)

    # Runner preflight for shorts_plan invokes recovery and sees empty dependencies.
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("not called"),
        visual_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=project.name, title="PYH-001", question="Q?", added=date(2026, 12, 5))
    pre_inc, missing_inputs, _errors = runner._pre_dispatch_incident(
        tmp_path, deps, entry, project, "shorts_plan", "fp-1",
    )
    assert pre_inc.code == "dispatch"
    assert missing_inputs == ()
    assert shorts_plan.missing_dependencies(project) == ()

    # Approval hash for storyboard updated; sync log records reason, old/new hashes, checked fields.
    new_approval = GateApprovalRecord.model_validate(read_yaml(approval_path))
    assert gate_review.verify_approval_hashes(rev, new_approval)["valid"] is True
    assert new_approval.artifact_hashes["storyboard/storyboard.yaml"] != old_sb_hash
    sync_log = read_yaml(rev / pr.MEDICAL_HASH_SYNC_LOG)
    latest_entry = sync_log["entries"][-1]
    assert latest_entry["reason"] == "interrupted_presentation_repair_recovery"
    assert latest_entry["changed_artifacts"] == ["storyboard/storyboard.yaml"]
    assert latest_entry["updated_hashes"]["storyboard/storyboard.yaml"]["before"] == old_sb_hash
    assert latest_entry["updated_hashes"]["storyboard/storyboard.yaml"]["after"] == new_approval.artifact_hashes["storyboard/storyboard.yaml"]
    assert "storyboard.scenes[].narration" in latest_entry["checked_fields"]

    # Also verify _execute_produce recovers via repair-checkpoint baseline when produce sees unsynced presentation edit.
    pr.save_repair_checkpoint(project, pr.repair_files(project))
    sb2 = read_yaml(sb_path)
    sb2["scenes"][3]["anatomy3d"]["labels"][0]["text"] = "Động mạch thận trái"
    write_yaml_atomic(sb_path, sb2)
    assert shorts_plan.missing_dependencies(project) == ("reviews/medical-approval.yaml",)

    produced: list[bool] = []
    deps_prod = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: (produce._ensure_v2_medical_approval_current(p / "revisions/001"), produced.append(True))},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("not called"),
        visual_review_pending=lambda _: False,
    )
    ok, err, _exc = runner._execute_produce(tmp_path, deps_prod, entry, project, runner.RunReport())
    assert ok is True and err is None
    assert produced == [True]
    assert shorts_plan.missing_dependencies(project) == ()


def test_round2_presentation_recovery_blocks_locked_medical_edit_and_restores_or_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 3D.28 R2 (b): changing a locked medical field must NEVER sync medical-approval.yaml."""
    project, rev, _s04_before, s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    sb_path = rev / "storyboard/storyboard.yaml"
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    orig_approval_bytes = approval_path.read_bytes()
    orig_sb_bytes = sb_path.read_bytes()

    # Subcase b1: checkpoint exists -> restores presentation file cleanly, approval untouched.
    before_files = pr.repair_files(project)
    pr.save_repair_checkpoint(project, before_files)
    sb = read_yaml(sb_path)
    sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
    sb["scenes"][3]["narration"] = "Lời đọc bị thay đổi trái phép."
    write_yaml_atomic(sb_path, sb)

    res_restored = pr.recover_presentation_approval_drift(project)
    assert res_restored["status"] == "restored"
    assert res_restored["restored_artifacts"] == ["storyboard/storyboard.yaml"]
    assert sb_path.read_bytes() == orig_sb_bytes
    assert approval_path.read_bytes() == orig_approval_bytes
    assert not (rev / pr.REPAIR_CHECKPOINT).exists()

    # Subcase b2: no checkpoint -> refuses sync, routes to revise_product (content_quality), no doctor question.
    sb = read_yaml(sb_path)
    sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
    sb["scenes"][3]["narration"] = "Lời đọc bị thay đổi không có checkpoint."
    write_yaml_atomic(sb_path, sb)

    entry = QueueEntry(slug=project.name, title="PYH-001", question="Q?", added=date(2026, 12, 5))
    outcome = runner._recover_presentation_drift_for_runner(tmp_path, project, project.name)
    assert outcome["status"] == "needs_revise_product"
    assert outcome["incident"].klass == "content_quality"
    assert outcome["incident"].station == "revise_product"
    assert approval_path.read_bytes() == orig_approval_bytes
    assert doctor_questions.open_question(tmp_path, project.name) is None
    guide = read_yaml(tmp_path / "topics/logs" / project.name / "leader-guidance.yaml")
    assert guide["step"] == "revise_product"
    assert guide["role"] == "storyboard_director"

    # Also verify _execute_produce refuses to run produce and leaves approval untouched.
    deps_prod = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={"produce": lambda p: produce._ensure_v2_medical_approval_current(p / "revisions/001")},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("not called"),
        visual_review_pending=lambda _: False,
    )
    ok, err, _exc = runner._execute_produce(tmp_path, deps_prod, entry, project, runner.RunReport())
    assert ok is False and err
    assert approval_path.read_bytes() == orig_approval_bytes
    assert doctor_questions.open_question(tmp_path, project.name) is None


def test_round2_core_medical_key_drift_never_auto_syncs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 3D.28 R2 (c): core medical artifact drift stays blocked and never updates approval hashes."""
    project, rev, _s04_before, _s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    orig_approval_bytes = approval_path.read_bytes()

    script_path = rev / "script/script.yaml"
    script_data = read_yaml(script_path)
    script_data["lines"][0]["text"] += " (sửa lõi y khoa)"
    write_yaml_atomic(script_path, script_data)

    res = pr.recover_presentation_approval_drift(project)
    assert res["status"] == "core_mismatch"
    assert "script/script.yaml" in res["mismatched_files"]
    assert approval_path.read_bytes() == orig_approval_bytes
    assert shorts_plan.missing_dependencies(project) == ("reviews/medical-approval.yaml",)


def test_round2_interrupted_or_failed_revise_product_leaves_no_hash_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 3D.28 R2 (d): interrupted/timed-out revise_product rolls back presentation edits immediately."""
    project, rev, _s04_before, s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    sb_path = rev / "storyboard/storyboard.yaml"
    approval_path = rev / gate_review.MEDICAL_APPROVAL_ARTIFACT
    orig_sb_bytes = sb_path.read_bytes()
    orig_approval_bytes = approval_path.read_bytes()

    # Subcase d1: KeyboardInterrupt mid-turn after agent wrote S04.anatomy3d.
    def interrupt_invoke(agents_seq, _prompt, *, log_dir, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        sb = read_yaml(sb_path)
        sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
        write_yaml_atomic(sb_path, sb)
        raise KeyboardInterrupt("simulated ctrl-c mid revise_product")

    deps_int = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=interrupt_invoke,
        visual_review_pending=lambda _: False,
    )
    with pytest.raises(KeyboardInterrupt):
        runner.run_queue(tmp_path, deps_int, once=True)
    assert sb_path.read_bytes() == orig_sb_bytes
    assert approval_path.read_bytes() == orig_approval_bytes
    assert not (rev / pr.REPAIR_CHECKPOINT).exists()
    assert gate_review.verify_approval_hashes(rev, GateApprovalRecord.model_validate(read_yaml(approval_path)))["valid"] is True

    # Subcase d2: Agent times out (ok=False, timed_out=True) after writing S04.anatomy3d.
    def timeout_invoke(agents_seq, _prompt, *, log_dir, **_kwargs):
        log_dir.mkdir(parents=True, exist_ok=True)
        sb = read_yaml(sb_path)
        sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
        write_yaml_atomic(sb_path, sb)
        return agents.AgentResult(agents_seq[0].cli, False, False, log_dir / "timeout.log", failure_kind="transient", timed_out=True)

    deps_to = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=timeout_invoke,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps_to, once=True)
    assert report.blocked == [project.name]
    assert sb_path.read_bytes() == orig_sb_bytes
    assert approval_path.read_bytes() == orig_approval_bytes
    assert not (rev / pr.REPAIR_CHECKPOINT).exists()
    assert gate_review.verify_approval_hashes(rev, GateApprovalRecord.model_validate(read_yaml(approval_path)))["valid"] is True


def test_revise_production_visual_edit_resumes_with_synced_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PYH-001 2026-12-12: a doctor's S14/S15 picture swap via revise_production stalled on stale hashes."""
    from healthvideo.workflows import change_request

    project, rev, _s04_before, s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    change_request.request_change(project, "edit_production", "Đổi hình S04", {},
                                  now=datetime.now(UTC))
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][3]["anatomy3d"] = s04_after["anatomy3d"]
    write_yaml_atomic(sb_path, sb)
    assert runner._presentation_only_drift(rev) is True

    stale = "posts/shorts-plan.yaml revision_hash lệch (trong file: a, hiện tại: b)"
    monkeypatch.setattr(runner, "_readonly_shorts_plan_errors", lambda _root: [stale])
    (rev / runner.SHORTS_PLAN_ARTIFACT).parent.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(rev / runner.SHORTS_PLAN_ARTIFACT, {"schema_version": "1.0"})
    assert stale not in runner.validate_step_outputs(tmp_path, project.name, "revise_production")
    (rev / runner.SHORTS_PLAN_ARTIFACT).unlink()

    state = gate_review.resume_gate(project, GateKind.VIDEO, target=WorkflowState.PRODUCTION_IN_PROGRESS,
                                    now=datetime.now(UTC))
    assert state is WorkflowState.PRODUCTION_IN_PROGRESS
    approval = GateApprovalRecord.model_validate(read_yaml(rev / gate_review.MEDICAL_APPROVAL_ARTIFACT))
    assert gate_review.verify_approval_hashes(rev, approval)["valid"] is True


def test_revise_production_narration_edit_still_blocks_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from healthvideo.workflows import change_request

    project, rev, _s04_before, _s04_after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    change_request.request_change(project, "edit_production", "Đổi hình S04", {}, now=datetime.now(UTC))
    sb_path = rev / "storyboard/storyboard.yaml"
    sb = read_yaml(sb_path)
    sb["scenes"][3]["narration"] = str(sb["scenes"][3].get("narration") or "") + " thêm"
    write_yaml_atomic(sb_path, sb)
    assert runner._presentation_only_drift(rev) is False
    with pytest.raises(ValueError):
        gate_review.resume_gate(project, GateKind.VIDEO, target=WorkflowState.PRODUCTION_IN_PROGRESS,
                                now=datetime.now(UTC))


@pytest.mark.parametrize(("ready", "failed_code", "target", "message", "code"), [
    (True, "shorts_plan.stale_revision_hash", "posts/shorts-plan.yaml", "Kế hoạch Shorts còn gắn hash cũ.", "dispatch"),
    (False, "shorts_plan.stale_revision_hash", "posts/shorts-plan.yaml", "Kế hoạch Shorts còn gắn hash cũ.",
     "shorts_plan.stale_revision_hash"),
    # Real 001 failure: the agent could not resume while the plan hash was stale.
    (True, "agent.no_state_change", "storyboard/storyboard.yaml",
     "agent không làm đổi trạng thái: posts/shorts-plan.yaml revision_hash lệch", "dispatch"),
    (True, "agent.no_state_change", "storyboard/storyboard.yaml", "agent không làm đổi trạng thái",
     "agent.no_state_change"),
])
def test_repaired_shorts_plan_failure_no_longer_routes_revise_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: bool, failed_code: str, target: str,
    message: str, code: str,
) -> None:
    project, _rev, _before, _after = _seed_pyh001_presentation_project(tmp_path, monkeypatch)
    stale = incidents.Incident(
        "001", "revise_production", failed_code, incidents.Target(file=target), "fp-1", "deterministic_data",
        message=message,
    )
    monkeypatch.setattr(runner, "_matching_failed_incident", lambda *_a, **_k: stale)
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.NEEDS_PRODUCTION_REVISION,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=lambda *a, **k: pytest.fail("not called"),
        shorts_plan_ready=lambda _: ready,
    )
    entry = QueueEntry(slug=project.name, title="PYH-001", question="Q?", added=date(2026, 12, 12))
    inc, _missing, _errors = runner._pre_dispatch_incident(tmp_path, deps, entry, project, "revise_production", "fp-1")
    assert inc.code == code
