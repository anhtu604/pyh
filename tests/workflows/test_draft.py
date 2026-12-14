"""Public draft submission starts from evidence, without direct state edits."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.evidence import EvidenceClaim, EvidenceQuestion, SourceRecord
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.topic import TopicCard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.create_project_v2 import create_project_v2
from healthvideo.workflows.evidence import build_evidence_ledger, record_question
from healthvideo.workflows.topic import select_topic
from tests.helpers import write_critic_review_fixture, write_explainer_fixture

SOURCE = Path("tests/fixtures/golden-project-v2/revisions/001")
NOW = datetime(2026, 9, 17, tzinfo=UTC)


def _evidence_ready(tmp_path: Path) -> Path:
    project = create_project_v2(tmp_path, "draft-test", "Draft test", now=NOW)
    manifest = read_yaml(project / "project.yaml")
    write_yaml_atomic(project / "project.yaml", manifest)
    select_topic(project, TopicCard.model_validate(read_yaml(SOURCE / "topic/card.yaml")))
    record_question(
        project,
        EvidenceQuestion(
            patient_population="Người trưởng thành",
            intervention="Giảm muối",
            outcome="Huyết áp",
            search_keywords=["sodium blood pressure"],
        ),
    )
    ledger = read_yaml(SOURCE / "evidence/ledger.yaml")
    write_explainer_fixture(project / "revisions/001", ledger["claims"][0]["id"])
    build_evidence_ledger(
        project,
        [EvidenceClaim.model_validate(item) for item in ledger["claims"]],
        [SourceRecord.model_validate(item) for item in ledger["records"]],
    )
    asset_dir = project / "revisions/001/assets"
    for asset in (SOURCE / "assets").iterdir():
        if asset.is_file():
            shutil.copy2(asset, asset_dir)
    return project


def _state(project: Path) -> WorkflowState:
    return ProjectManifestV2.model_validate(read_yaml(project / "project.yaml")).state


def _draft_args(project: Path) -> list[str]:
    return [
        "step", "draft", str(project),
        "--script", str(SOURCE / "script/script.yaml"),
        "--storyboard", str(SOURCE / "storyboard/storyboard.yaml"),
        "--assets", str(SOURCE / "assets/asset-manifest.yaml"),
    ]


def test_cli_submits_draft_then_opens_medical_gate(tmp_path: Path) -> None:
    project = _evidence_ready(tmp_path)
    runner = CliRunner()
    draft = runner.invoke(app, _draft_args(project))
    assert draft.exit_code == 0, draft.stdout
    assert _state(project) is WorkflowState.DRAFT_READY
    assert (project / "revisions/001/script/script.yaml").is_file()
    assert not (project / "revisions/001/reviews/medical-approval.yaml").exists()

    write_critic_review_fixture(project)
    submitted = runner.invoke(app, ["step", "submit-medical", str(project)])
    assert submitted.exit_code == 0, submitted.stdout
    assert _state(project) is WorkflowState.AWAITING_MEDICAL_REVIEW
    assert not (project / "revisions/001/reviews/medical-approval.yaml").exists()


def test_invalid_claim_leaves_project_unchanged(tmp_path: Path) -> None:
    project = _evidence_ready(tmp_path)
    script = read_yaml(SOURCE / "script/script.yaml")
    script["lines"][0]["claim_id"] = "UNKNOWN"
    input_file = tmp_path / "bad-script.yaml"
    write_yaml_atomic(input_file, script)
    args = _draft_args(project)
    args[args.index("--script") + 1] = str(input_file)
    result = CliRunner().invoke(app, args)
    assert result.exit_code != 0
    assert "unknown claim" in result.stdout
    assert _state(project) is WorkflowState.EVIDENCE_READY
    assert not (project / "revisions/001/script/script.yaml").exists()


def test_missing_semantic_asset_prevents_medical_submission(tmp_path: Path) -> None:
    project = _evidence_ready(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, _draft_args(project)).exit_code == 0
    (project / "revisions/001/assets/evidence-r01.svg").unlink()
    result = runner.invoke(app, ["step", "submit-medical", str(project)])
    assert result.exit_code != 0
    assert _state(project) is WorkflowState.DRAFT_READY


def test_submit_draft_at_draft_ready_replaces_storyboard(tmp_path: Path) -> None:
    from healthvideo.workflows.draft import submit_draft

    project = _evidence_ready(tmp_path)
    assert CliRunner().invoke(app, _draft_args(project)).exit_code == 0
    board = read_yaml(SOURCE / "storyboard/storyboard.yaml")
    board["scenes"][1]["anatomy"]["motion"] += " Revised draft."
    board_file = tmp_path / "revised.yaml"
    write_yaml_atomic(board_file, board)
    submit_draft(project, SOURCE / "script/script.yaml", board_file,
                 SOURCE / "assets/asset-manifest.yaml")
    assert _state(project) is WorkflowState.DRAFT_READY
    assert read_yaml(project / "revisions/001/storyboard/storyboard.yaml")["scenes"][1]["anatomy"]["motion"] == board["scenes"][1]["anatomy"]["motion"]


def test_cli_submit_medical_creates_r5_snapshot_before_gate(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.storage.files import sha256_file
    from healthvideo.workflows.gate_review import (
        R5_CATALOG,
        R5_LICENSE_LEDGER,
        R5_USED_ASSETS,
        approve_gate,
        hash_reviewed_artifacts,
        medical_reviewed_paths,
    )
    from tests.workflows.test_produce import V2_REVIEWED_AT, _r5_project

    project = _r5_project(tmp_path, state=WorkflowState.DRAFT_READY, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    asset = revision / "assets/cell.svg"
    asset.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    digest = sha256_file(asset)
    record = {
        "id": "cell",
        "file": "assets/cell.svg",
        "source_page": "https://smart.servier.com/smart_image/cell/",
        "original_url": "https://smart.servier.com/cell.svg",
        "author": "Fixture author",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "attribution": "Minh họa tế bào",
        "sha256": digest,
    }
    write_yaml_atomic(revision / R5_CATALOG, {"assets": [record]})
    manifest_data = read_yaml(revision / "assets/asset-manifest.yaml")
    manifest_data["assets"].append({
        "path": "assets/cell.svg",
        "kind": "medical_diagram",
        "semantic": True,
        "creator": record["author"],
        "revision": "001",
        "source": record["source_page"],
        "license": record["license"],
        "sha256": digest,
    })
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", manifest_data)
    board_data = read_yaml(revision / "storyboard/storyboard.yaml")
    board_data["scenes"][0]["shots"][0]["asset_paths"] = ["assets/cell.svg"]
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board_data)
    write_critic_review_fixture(project)
    rights_before = (revision / "assets/license-ledger.yaml").read_bytes()

    assert not (revision / R5_USED_ASSETS).exists()
    assert not (revision / R5_LICENSE_LEDGER).exists()

    result = CliRunner().invoke(app, ["step", "submit-medical", str(project)])
    assert result.exit_code == 0, result.stdout
    assert _state(project) is WorkflowState.AWAITING_MEDICAL_REVIEW
    assert (revision / R5_USED_ASSETS).is_file()
    assert (revision / R5_LICENSE_LEDGER).is_file()
    assert (revision / "assets/license-ledger.yaml").read_bytes() == rights_before

    hashes = hash_reviewed_artifacts(medical_reviewed_paths(revision))
    assert f"r5-byte:{R5_USED_ASSETS}" in hashes
    assert f"r5-byte:{R5_LICENSE_LEDGER}" in hashes
    assert f"r5-byte:{R5_CATALOG}" in hashes
    assert "r5-byte:assets/cell.svg" in hashes

    approval = approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    assert approval.artifact_hashes[f"r5-byte:{R5_USED_ASSETS}"] == hashes[f"r5-byte:{R5_USED_ASSETS}"]
    assert approval.artifact_hashes[f"r5-byte:{R5_LICENSE_LEDGER}"] == hashes[f"r5-byte:{R5_LICENSE_LEDGER}"]


@pytest.mark.parametrize(
    "case",
    ["new", "merge", "existing", "missing_ccby_url", "missing_pd_basis", "manifest_mismatch"],
)
def test_pyh006_submit_medical_checks_r5_rights(tmp_path: Path, monkeypatch, case: str) -> None:
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.license_ledger import LicenseLedger, validate_license_ledger
    from healthvideo.domain.storyboard import SourceCard
    from healthvideo.storage.files import sha256_file
    from healthvideo.workflows import auto_resolution, incidents
    from healthvideo.workflows.draft import submit_medical_review
    from healthvideo.workflows.gate_review import (
        ASSET_LICENSE_LEDGER,
        R5_CATALOG,
        R5_LICENSE_LEDGER,
        R5_USED_ASSETS,
        validate_medical_gate,
    )
    from healthvideo.workflows.incidents import (
        ValidationIncidentError,
        preview_decision,
    )
    from tests.workflows.test_produce import _r5_project

    # PYH-006 (2026-12-14), revision 001: Servier CC BY catalog assets marked
    # rights_required=true must be written to assets/license-ledger.yaml from
    # real catalog license metadata, or block before the medical gate and route
    # to storyboard_director (never a dev ticket).
    project = _r5_project(tmp_path / "projects", state=WorkflowState.DRAFT_READY, monkeypatch=monkeypatch)
    revision = project / "revisions/001"
    asset = revision / "assets/cell.svg"
    asset.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    digest = sha256_file(asset)
    is_pd = case == "missing_pd_basis"
    record = {
        "id": "cell",
        "file": "assets/cell.svg",
        "source_page": (
            "https://bioart.niaid.nih.gov/bioart/505"
            if is_pd
            else "https://smart.servier.com/smart_image/cell/"
        ),
        "original_url": (
            "https://bioart.niaid.nih.gov/api/bioarts/505/files/636183"
            if is_pd
            else "https://smart.servier.com/cell.svg"
        ),
        "author": "NIAID Visual & Medical Arts" if is_pd else "Servier Medical Art (Laboratoires Servier)",
        "license": "Public Domain" if is_pd else "CC BY 4.0",
        "license_url": (
            None
            if case in {"missing_ccby_url", "missing_pd_basis"}
            else "https://creativecommons.org/licenses/by/4.0/"
        ),
        "attribution": "Minh họa tế bào",
        "sha256": digest,
    }
    write_yaml_atomic(revision / R5_CATALOG, {"assets": [record]})
    manifest_data = read_yaml(revision / "assets/asset-manifest.yaml")
    manifest_data["assets"].append({
        "path": "assets/cell.svg",
        "kind": "medical_diagram",
        "semantic": True,
        "creator": "Wrong Creator" if case == "manifest_mismatch" else record["author"],
        "revision": "001",
        "source": record["source_page"],
        "license": record["license"],
        "sha256": digest,
        "rights_required": True,
    })
    board_data = read_yaml(revision / "storyboard/storyboard.yaml")
    board_data["scenes"][0]["shots"][0]["asset_paths"] = ["assets/cell.svg"]
    rights_path = revision / ASSET_LICENSE_LEDGER
    existing_entries = []
    if case == "merge":
        existing_entries = LicenseLedger.model_validate(read_yaml(rights_path)).entries
    else:
        # Remove the unrelated synthetic crop and its rights entry from the base fixture.
        manifest_data["assets"] = [
            item for item in manifest_data["assets"] if item["path"] != "assets/evidence-r01-crop.png"
        ]
        evidence = read_yaml(revision / "evidence/ledger.yaml")
        for scene in board_data["scenes"]:
            if scene.pop("evidence_highlight", None):
                scene["visual"] = "source_card"
                scene["source_card"] = SourceCard.from_ledger(
                    evidence, scene["claim_id"], "R01"
                ).model_dump(mode="json")
        rights_path.unlink()
    if case == "existing":
        write_yaml_atomic(
            rights_path,
            {
                "schema_version": "2.0",
                "entries": [
                    {
                        "path": "assets/cell.svg",
                        "source": record["source_page"],
                        "creator": record["author"],
                        "license": record["license"],
                        "rights_basis": "https://creativecommons.org/licenses/by/4.0/",
                        "source_license": None,
                        "revision": "001",
                        "sha256": digest,
                    }
                ],
            },
        )
        existing_bytes = rights_path.read_bytes()
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", manifest_data)
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board_data)
    write_critic_review_fixture(project)

    assert not (revision / R5_USED_ASSETS).exists()
    assert not (revision / R5_LICENSE_LEDGER).exists()
    assert rights_path.exists() == (case in {"merge", "existing"})

    if case in {"missing_ccby_url", "missing_pd_basis", "manifest_mismatch"}:
        with pytest.raises(ValidationIncidentError, match="license") as failure:
            submit_medical_review(project)
        inc = failure.value.incident
        assert inc.klass == "deterministic_data"
        routing = preview_decision(tmp_path, project.name, inc, writable=lambda _: False)
        assert (routing.action, routing.owner_role) == ("route_to_owner", "storyboard_director")
        resolved = auto_resolution.auto_resolve(tmp_path, project.name, inc, retry_existing=True)
        assert resolved.role == "storyboard_director"
        assert not incidents.open_tickets(tmp_path)
        assert not rights_path.exists()
        assert not (revision / R5_USED_ASSETS).exists()
        assert not (revision / R5_LICENSE_LEDGER).exists()
        assert _state(project) is WorkflowState.DRAFT_READY
        assert not (revision / "reviews/medical-approval.yaml").exists()
        return

    result = CliRunner().invoke(app, ["step", "submit-medical", str(project)])
    assert result.exit_code == 0, result.stdout
    assert _state(project) is WorkflowState.AWAITING_MEDICAL_REVIEW
    assert (revision / R5_USED_ASSETS).is_file()
    assert (revision / R5_LICENSE_LEDGER).is_file()
    if case == "existing":
        assert rights_path.read_bytes() == existing_bytes

    ledger = LicenseLedger.model_validate(read_yaml(rights_path))
    validate_license_ledger(load_asset_manifest(revision / "assets/asset-manifest.yaml"), ledger, "001")
    if case != "existing":
        assert ledger.entries[:-1] == tuple(existing_entries)
    entry = ledger.entries[-1]
    assert (entry.path, entry.rights_basis) == ("assets/cell.svg", "https://creativecommons.org/licenses/by/4.0/")

    _, hashes = validate_medical_gate(project, revision)
    assert "assets/license-ledger.yaml" in hashes
    assert f"r5-byte:{R5_USED_ASSETS}" in hashes
    assert f"r5-byte:{R5_LICENSE_LEDGER}" in hashes
    assert f"r5-byte:{R5_CATALOG}" in hashes
    assert "r5-byte:assets/cell.svg" in hashes
    assert not (revision / "reviews/medical-approval.yaml").exists()


@pytest.mark.usefixtures("fake_factory_wake")
@pytest.mark.parametrize("case", ["missing_non_r5_ledger", "invalid_ledger", "pending_hook_outro"])
def test_pyh006_submit_medical_shares_gate_prechecks_and_routes_to_owner(
    tmp_path: Path, case: str,
) -> None:
    from datetime import date

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.domain.storyboard import SourceCard
    from healthvideo.storage.files import sha256_file
    from healthvideo.workflows import incidents, repair_service, runner
    from healthvideo.workflows.draft import submit_medical_review
    from healthvideo.workflows.gate_review import ASSET_LICENSE_LEDGER
    from tests.helpers import create_v2_project_fixture

    # PYH-006 (2026-12-14): every no-PIN medical gate condition must fail at
    # submit_medical (not only when the doctor clicks approve) and route data
    # defects to storyboard_director without opening a dev ticket.
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    revision = project / "revisions/001"
    rights_path = revision / ASSET_LICENSE_LEDGER
    if case in {"missing_non_r5_ledger", "invalid_ledger"}:
        # Remove evidence_highlight scene so _validate would previously skip
        # license-ledger checks, leaving only a rights_required diagram asset.
        board = read_yaml(revision / "storyboard/storyboard.yaml")
        evidence = read_yaml(revision / "evidence/ledger.yaml")
        for scene in board["scenes"]:
            if scene.pop("evidence_highlight", None):
                scene["visual"] = "source_card"
                scene["source_card"] = SourceCard.from_ledger(
                    evidence, scene["claim_id"], "R01"
                ).model_dump(mode="json")
        write_yaml_atomic(revision / "storyboard/storyboard.yaml", board)
        diagram = revision / "assets/diagram.svg"
        diagram.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        manifest = read_yaml(revision / "assets/asset-manifest.yaml")
        manifest["assets"] = [
            item for item in manifest["assets"] if item["path"] != "assets/evidence-r01-crop.png"
        ]
        manifest["assets"].append({
            "path": "assets/diagram.svg",
            "kind": "medical_diagram",
            "semantic": True,
            "creator": "External Author",
            "revision": "001",
            "source": "https://example.org/diagram",
            "license": "CC BY 4.0",
            "sha256": sha256_file(diagram),
            "rights_required": True,
        })
        write_yaml_atomic(revision / "assets/asset-manifest.yaml", manifest)
        if case == "missing_non_r5_ledger":
            rights_path.unlink()
        else:
            write_yaml_atomic(rights_path, {"schema_version": "2.0", "entries": []})
    else:
        write_yaml_atomic(revision / "workflow/pending-hook-outro.yaml", {"pending": True})
    write_critic_review_fixture(project)

    expected_exc = FileNotFoundError if case == "missing_non_r5_ledger" else ValueError
    expected_match = (
        "medical gate needs asset license ledger"
        if case == "missing_non_r5_ledger"
        else ("license ledger" if case == "invalid_ledger" else "pending hook/outro")
    )
    with pytest.raises(expected_exc, match=expected_match) as caught:
        submit_medical_review(project)
    assert isinstance(caught.value, incidents.IncidentError)
    assert caught.value.incident.klass == "deterministic_data"
    assert _state(project) is WorkflowState.DRAFT_READY
    assert not (revision / "reviews/medical-approval.yaml").exists()

    entry = QueueEntry(slug=project.name, title="PYH-006", question="Test?", added=date(2026, 12, 14))
    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: _state(project),
        reject_note=lambda _: None,
        python_steps={"submit_medical": submit_medical_review},
        changed_code_paths=lambda _: [],
    )
    ok, err, fail_inc = runner._execute_python_step(
        tmp_path, deps, entry, project, runner.RunReport(), "submit_medical",
    )
    assert ok is False and err and fail_inc is not None
    assert not incidents.open_tickets(tmp_path)
    incidents.write_blocked(tmp_path / "topics/logs" / project.name / "blocked.txt", err, fail_inc)
    phase = repair_service.repair_once(
        tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail("Data route must not call LLM"),
    )
    assert phase == "retry_requested"
    assert not incidents.open_tickets(tmp_path)
    guidance = read_yaml(tmp_path / "topics/logs" / project.name / "leader-guidance.yaml")
    assert (guidance["role"], guidance["step"]) == ("storyboard_director", "storyboard_design")


def test_pyh006_snapshot_r5_refuses_unused_rights_asset_with_missing_file(tmp_path: Path) -> None:
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows.gate_review import (
        ASSET_LICENSE_LEDGER,
        R5_CATALOG,
        snapshot_r5_assets,
    )
    from tests.render.test_quality import board, shot

    # PYH-006 (2026-12-14): never write an assets/license-ledger.yaml entry
    # for a catalog asset whose bytes are missing on disk.
    revision = tmp_path / "revisions/001"
    (revision / "assets").mkdir(parents=True)
    digest = "a" * 64
    record = {
        "id": "cell",
        "file": "assets/cell.svg",
        "source_page": "https://smart.servier.com/smart_image/cell/",
        "original_url": "https://smart.servier.com/cell.svg",
        "author": "Servier Medical Art (Laboratoires Servier)",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "sha256": digest,
    }
    write_yaml_atomic(revision / R5_CATALOG, {"assets": [record]})
    write_yaml_atomic(
        revision / "assets/asset-manifest.yaml",
        {
            "schema_version": "2.0",
            "assets": [
                {
                    "path": "assets/cell.svg",
                    "kind": "background",
                    "semantic": False,
                    "classification_reason": "synthetic unused test asset",
                    "creator": record["author"],
                    "revision": "001",
                    "source": record["source_page"],
                    "license": record["license"],
                    "sha256": digest,
                    "rights_required": True,
                }
            ],
        },
    )
    empty_board = Storyboard.model_validate(board([shot(0, 90, kind="story")], frames=90).model_dump(mode="json"))
    with pytest.raises(ValueError, match="missing or escapes"):
        snapshot_r5_assets(revision, empty_board)
    assert not (revision / ASSET_LICENSE_LEDGER).exists()


@pytest.mark.parametrize("medical", [False, True])
def test_unsupported_anatomy_subject_refused_before_submission(tmp_path: Path, medical: bool) -> None:
    from healthvideo.workflows.draft import submit_draft, submit_medical_review

    project = _evidence_ready(tmp_path)
    if medical:
        assert CliRunner().invoke(app, _draft_args(project)).exit_code == 0
    board = read_yaml(SOURCE / "storyboard/storyboard.yaml")
    board["scenes"][1]["visual"] = "anatomy_animation"
    board["scenes"][1]["anatomy"] = {"subject": "kidney", "state": "normal", "motion": "pulse"}
    board_file = (project / "revisions/001/storyboard/storyboard.yaml" if medical
                  else tmp_path / "unsupported.yaml")
    write_yaml_atomic(board_file, board)
    if medical:
        write_critic_review_fixture(project)
    before = (project / "project.yaml").read_bytes()
    with pytest.raises(ValueError, match="unsupported anatomy subject"):
        if medical:
            submit_medical_review(project)
        else:
            submit_draft(project, SOURCE / "script/script.yaml", board_file,
                         SOURCE / "assets/asset-manifest.yaml")
    assert (project / "project.yaml").read_bytes() == before


def test_submit_draft_preserves_validation_value_error_when_staging_cleanup_hits_permission_error(
    tmp_path: Path, monkeypatch,
) -> None:
    from healthvideo.workflows.draft import submit_draft

    project = _evidence_ready(tmp_path)
    board = read_yaml(SOURCE / "storyboard/storyboard.yaml")
    board["scenes"][1]["visual"] = "anatomy_animation"
    board["scenes"][1]["anatomy"] = {"subject": "kidney", "state": "normal", "motion": "pulse"}
    board_file = tmp_path / "unsupported.yaml"
    write_yaml_atomic(board_file, board)

    def fail_rmtree(path, *args, **kwargs):
        if kwargs.get("ignore_errors"):
            return
        raise PermissionError("WinError 5: locked staging dir")

    monkeypatch.setattr(shutil, "rmtree", fail_rmtree)
    with pytest.raises(ValueError, match="unsupported anatomy subject"):
        submit_draft(project, SOURCE / "script/script.yaml", board_file,
                     SOURCE / "assets/asset-manifest.yaml")


def test_r5_estimated_precheck_aggregates_scenes_without_tts(tmp_path, monkeypatch):
    from healthvideo.domain.script import Script
    from healthvideo.render import timing
    from healthvideo.workflows.draft import validate_estimated_layout
    from healthvideo.workflows.incidents import IncidentError
    from tests.render.test_quality import board, shot, window

    b = board([shot(0, 300, windows=[window(0, 250)])], 300)
    second = b.scenes[0].model_copy(update={"id": "S2", "start_frame": 300,
        "shots": tuple(s.model_copy(update={"id": "SH2"}) for s in b.scenes[0].shots)})
    b = b.model_copy(update={"scenes": (*b.scenes, second)})
    script = Script(title="Synthetic", lines=[{"id": "L1", "text": "w0 w250 Question1? Question2?"}])
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 20000})
    before = b.model_dump_json(), script.model_dump_json()
    with pytest.raises(IncidentError) as exc:
        validate_estimated_layout(tmp_path, script, b)
    message = str(exc.value)
    assert "S1" in message and "S2" in message and "storyboard_director" in message
    assert [(r["scenes"], r["shot"], r["rule"]) for r in exc.value.incident.details["findings"]] == [
        (["S1"], "SH1", "component.ScaleChain.visual_source"),
        (["S2"], "SH2", "component.ScaleChain.visual_source"),
    ]
    assert before == (b.model_dump_json(), script.model_dump_json())


def _r5_board_with_anatomy(shots, frames):
    from healthvideo.domain.storyboard import SceneAnatomy
    from tests.render.test_quality import board

    source = board(shots, frames)
    anatomy = SceneAnatomy(subject="liver_organ", state="normal", motion="progressive")
    scene = source.scenes[0].model_copy(update={"visual": "anatomy_animation", "anatomy": anatomy})
    return source.model_copy(update={"scenes": (scene,)})


def test_r5_precheck_allows_storyshot_share_and_blocks_empty_scalechain(tmp_path, monkeypatch):
    # PYH-006, 2026-12-14: precheck before medical gate allows illustrated StoryShot (>50%),
    # never blocks on visual.storyshot_share, and blocks empty ScaleChain with scene + shot + owner.
    from healthvideo.domain.quality_standards import storyshot_share_findings
    from healthvideo.domain.script import Script
    from healthvideo.domain.storyboard import VisualAssetRef
    from healthvideo.render import timing
    from healthvideo.workflows.draft import validate_estimated_layout
    from healthvideo.workflows.incidents import IncidentError
    from tests.render.test_quality import board, shot

    script = Script(title="Synthetic", lines=[{"id": "L1", "text": "w0 Question1? Question2?"}])
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 2700})

    # 100% illustrated StoryShot (> 50%) passes precheck without blocking or warning.
    illustrated_board = board([{**shot(0, 90, kind="story"), "component": "StoryShot", "tier": None}], 90)
    illustrated_scene = illustrated_board.scenes[0].model_copy(update={
        "visual_assets": (VisualAssetRef(path="assets/illustrations/s1.png", role="whiteboard"),),
    })
    illustrated_board = illustrated_board.model_copy(update={"scenes": (illustrated_scene,)})
    validate_estimated_layout(tmp_path, script, illustrated_board, check_visual_variety=True)
    assert storyshot_share_findings(illustrated_board) == []

    # 100% mascot-only StoryShot (> 50%) emits a non-blocking warning and never raises visual.storyshot_share.
    mascot_board = board([{**shot(0, 90, kind="story"), "component": "StoryShot", "tier": None}], 90)
    mascot_scene = mascot_board.scenes[0].model_copy(update={
        "visual_assets": (VisualAssetRef(path="assets/brand/explain.png", role="mascot", pose="explain"),),
    })
    mascot_board = mascot_board.model_copy(update={"scenes": (mascot_scene,)})
    warning, = storyshot_share_findings(mascot_board)
    assert warning["rule"] == "visual.storyshot_share" and warning["blocking"] is False
    try:
        validate_estimated_layout(tmp_path, script, mascot_board, check_visual_variety=True)
    except ValueError as err:
        assert "storyshot_share" not in str(err).lower()
        assert "tỷ lệ storyshot" not in str(err).lower()

    # Switching StoryShot -> ScaleChain without anatomy is blocked at precheck with scene, shot, owner.
    empty_scale = board([shot(0, 90, kind="story")], 90)
    with pytest.raises(IncidentError, match="owner=storyboard_director") as exc:
        validate_estimated_layout(tmp_path, script, empty_scale, check_visual_variety=True)
    assert [(r["scenes"], r["shot"], r["rule"]) for r in exc.value.incident.details["findings"]] == [
        (["S1"], "SH1", "component.ScaleChain.visual_source"),
    ]


def test_r5_estimated_precheck_returns_runtime_and_preserves_sources(tmp_path, monkeypatch):
    from healthvideo.domain.script import Script
    from healthvideo.render import timing
    from healthvideo.workflows.draft import validate_estimated_layout
    from tests.render.test_quality import shot

    b = _r5_board_with_anatomy([shot(0, 90, kind="story")], 90)
    script = Script(title="Synthetic", lines=[{"id": "L1", "text": "w0 Question1? Question2?"}])
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 2700})
    before = b.model_dump_json(), script.model_dump_json()
    runtime = validate_estimated_layout(tmp_path, script, b)
    assert runtime.estimated is True
    assert runtime.scenes[0].resolved_shots[0].end_frame == 90
    assert before == (b.model_dump_json(), script.model_dump_json())


def test_storyboard_precheck_runs_ts_validator(tmp_path: Path) -> None:
    from healthvideo.domain.script import Script
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows.draft import validate_estimated_layout
    from healthvideo.workflows.incidents import IncidentError

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    board = Storyboard.model_validate(
        {
            "title": "Precheck TS",
            "scenes": [
                {
                    "id": "S01",
                    "start_frame": 0,
                    "duration_frames": 200,
                    "narration": "Nguồn không hợp lệ.",
                    "visual": "source_card",
                    "claim_id": "C01",
                    "source_marker": "[1]",
                    "source_card": {
                        "source_id": "R01",
                        "title": "Study",
                        "journal": "Lancet",
                        "year": 0,
                        "pmid": "12345",
                        "doi": None,
                        "interpretation": "Claim text",
                    },
                },
                {
                    "id": "S02",
                    "start_frame": 200,
                    "duration_frames": 680,
                    "narration": "Cơ chế.",
                    "visual": "process_animation",
                    "anatomy": {"subject": "heart", "state": "normal", "motion": "flow"},
                    "beats": [
                        {"at": 0, "focus": "overview"},
                        {"at": 5, "focus": None},
                        {"at": 10, "focus": "overview"},
                        {"at": 15, "focus": None},
                        {"at": 20, "focus": "overview"},
                    ],
                },
                {
                    "id": "S03",
                    "start_frame": 880,
                    "duration_frames": 120,
                    "narration": "Tóm tắt.",
                    "visual": "whiteboard",
                    "on_screen_text": "Tóm tắt",
                },
            ],
        },
        context={"allow_legacy_render_parity": True},
    )
    script = Script(title="Precheck TS", lines=[])
    with pytest.raises(IncidentError) as exc_info:
        validate_estimated_layout(tmp_path, script, board)
    inc = exc_info.value.incident
    assert inc.klass == "deterministic_data"
    assert inc.code == "zod.too_small"
    assert inc.target.scene == "S01"
    assert inc.target.file == "storyboard/storyboard.yaml"


def test_precheck_validates_each_clip(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.domain.clip_plan import ClipPlan, ClipSpec
    from healthvideo.domain.evidence import EvidenceClaim
    from healthvideo.domain.script import Script, ScriptLine
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows.draft import validate_estimated_layout
    from healthvideo.workflows.incidents import IncidentError
    from tests.render.test_quality import shot

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    base = _r5_board_with_anatomy([shot(0, 1800)], frames=1800)
    main = base.scenes[0].model_copy(update={"chapter_id": "CH01"})
    scene_shot = {
        **shot(0, 90),
        "asset_paths": [],
        "start": {"kind": "scene_start"},
        "end": {"kind": "scene_end"},
    }
    valid_hook = {
        "id": "H01", "start_frame": 0, "duration_frames": 90,
        "narration": "Hook 1", "script_line_id": "LH1", "clip_only": "CL01",
        "visual": "anatomy_animation", "anatomy": main.anatomy.model_dump(), "on_screen_text": "Hook 1",
        "shots": [{**scene_shot, "id": "SH_H1"}],
    }
    valid_outro = {
        "id": "O01", "start_frame": 0, "duration_frames": 90,
        "narration": "Outro 1", "script_line_id": "LO1", "clip_only": "CL01",
        "visual": "anatomy_animation", "anatomy": main.anatomy.model_dump(), "on_screen_text": "Outro 1",
        "shots": [{**scene_shot, "id": "SH_O1"}],
    }
    bad_hook_cl02 = {
        "id": "H02", "start_frame": 0, "duration_frames": 90,
        "narration": "Hook 2", "script_line_id": "LH2", "clip_only": "CL02",
        "visual": "whiteboard", "on_screen_text": "Hook 2",
        "shots": [{
            "id": "SH_H2", "kind": "credit", "tier": None, "component": "CreditCard",
            "asset_paths": [], "question_ids": ["Q1"],
            "start": {"kind": "scene_start"}, "end": {"kind": "scene_end"},
            "actions": [], "text_windows": [],
        }],
    }
    valid_outro_cl02 = {
        "id": "O02", "start_frame": 0, "duration_frames": 90,
        "narration": "Outro 2", "script_line_id": "LO2", "clip_only": "CL02",
        "visual": "anatomy_animation", "anatomy": main.anatomy.model_dump(), "on_screen_text": "Outro 2",
        "shots": [{**scene_shot, "id": "SH_O2"}],
    }
    storyboard = Storyboard.model_validate({
        **base.model_dump(mode="json"),
        "format_profile": "youtube_long",
        "scenes": [valid_hook, bad_hook_cl02, main.model_dump(mode="json"), valid_outro, valid_outro_cl02],
    })
    script = Script(title="Clip check", lines=[
        ScriptLine(id="L1", text=f"{main.narration} Question1? Question2?"),
        ScriptLine(id="LH1", text="Hook 1", purpose="clip_hook", clip_id="CL01"),
        ScriptLine(id="LO1", text="Outro 1", purpose="clip_outro", clip_id="CL01"),
        ScriptLine(id="LH2", text="Hook 2", purpose="clip_hook", clip_id="CL02"),
        ScriptLine(id="LO2", text="Outro 2", purpose="clip_outro", clip_id="CL02"),
    ])
    plan = ClipPlan(clips=(
        ClipSpec(id="CL01", title="Clip 1", first_scene_id="S1", last_scene_id="S1",
                 hook_scene_id="H01", outro_scene_id="O01"),
        ClipSpec(id="CL02", title="Clip 2", first_scene_id="S1", last_scene_id="S1",
                 hook_scene_id="H02", outro_scene_id="O02"),
    ))
    monkeypatch.setattr(
        "healthvideo.workflows.voice_preview.draft_line_ms",
        lambda *_: {"L1": 60000, "LH1": 2700, "LO1": 2700, "LH2": 2700, "LO2": 2700},
    )
    claims = {"C01": EvidenceClaim(id="C01", text_public="a", text_technical="b", type="evidence", sources=["R01"])}
    with pytest.raises(IncidentError) as exc_info:
        validate_estimated_layout(tmp_path, script, storyboard, clip_plan=plan, claims=claims)
    inc = exc_info.value.incident
    assert inc.klass == "content_quality"
    assert inc.code == "needs_asset.credit_card"
    assert inc.target.clip == "CL02"
    assert inc.target.scene == "H02"
    assert inc.target.shot == "SH_H2"


def test_credit_card_without_assets_blocked_at_precheck(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.domain.script import Script
    from healthvideo.render import timing
    from healthvideo.workflows.draft import validate_estimated_layout
    from healthvideo.workflows.incidents import IncidentError
    from tests.render.test_quality import shot

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    story_shots = [
        {**shot(i * 90, (i + 1) * 90, id=f"ST{i}", kind="story"), "component": "ScaleChain", "asset_paths": []}
        for i in range(7)
    ]
    cc_shot = {**shot(630, 720, kind="credit"), "tier": None, "component": "CreditCard", "asset_paths": []}
    b = _r5_board_with_anatomy([*story_shots, cc_shot], 720)
    script = Script(title="CreditCard", lines=[{"id": "L1", "text": f"{b.scenes[0].narration} Question1? Question2?"}])
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 23700})

    with pytest.raises(IncidentError) as exc_info:
        validate_estimated_layout(tmp_path, script, b)
    inc = exc_info.value.incident
    assert inc.klass == "content_quality"
    assert inc.code == "needs_asset.credit_card"
    assert inc.target.scene == "S1"
    assert inc.target.shot == "SH1"


def test_estimated_r5_precheck_uses_margin(tmp_path: Path, monkeypatch) -> None:
    from healthvideo.domain.quality_standards import D2_STORY_MEDIAN_SECONDS
    from healthvideo.domain.script import Script
    from healthvideo.render import timing
    from healthvideo.render.quality import measure_r5_quality, validate_r5_quality
    from healthvideo.render.timing import retime_storyboard
    from healthvideo.workflows.draft import validate_estimated_layout
    from tests.render.test_quality import shot

    if not (Path(__file__).resolve().parents[2] / "video" / "node_modules" / "zod").exists():
        pytest.skip("video/node_modules missing")

    assert D2_STORY_MEDIAN_SECONDS == (2.5, 3.5)
    b = _r5_board_with_anatomy([shot(0, 90, kind="story")], 90)
    script = Script(title="Margin", lines=[{"id": "L1", "text": "w0 Question1? Question2?"}])

    # 3100ms + 9 pad frames = 102 frames (3.4s): passes nominal 3.5s cap, but +10% exceeds 3.5s.
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 3100})
    with pytest.raises(ValueError, match="10% faster/slower"):
        validate_estimated_layout(tmp_path, script, b)

    # 2700ms + 9 pad frames = 90 frames (3.0s): safe margin passes both precheck and +-10% real TTS.
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *args: {"L1": 2700})
    runtime = validate_estimated_layout(tmp_path, script, b)
    assert runtime.estimated is True
    from healthvideo.domain.storyboard import CaptionWord
    for factor in (0.9, 1.1):
        real_timed, _ = retime_storyboard(b, {"L1": round(2700 * factor)})
        real_timed = real_timed.model_copy(update={
            "scenes": (real_timed.scenes[0].model_copy(update={
                "words": (CaptionWord(text="w0", start_frame=0, end_frame=1),)
            }),)
        })
        validate_r5_quality(measure_r5_quality(real_timed), estimated=False)


@pytest.mark.parametrize("layer_id", ["L1", "L2"])
def test_draft_allows_anatomy_3d_on_mechanism_explainer_layers(
    tmp_path: Path, layer_id: str,
) -> None:
    from healthvideo.workflows.draft import submit_draft

    project = _evidence_ready(tmp_path)
    board = read_yaml(SOURCE / "storyboard/storyboard.yaml")
    scene = board["scenes"][1]
    scene.pop("anatomy", None)
    scene.pop("beats", None)
    scene.update(
        visual="anatomy_3d",
        explainer_layer_id=layer_id,
        anatomy3d={"template": "organ_zoom", "organs": ["liver"], "zoom_chain": ["Gan"]},
    )
    board_file = tmp_path / f"board-{layer_id}.yaml"
    write_yaml_atomic(board_file, board)

    submit_draft(
        project,
        SOURCE / "script/script.yaml",
        board_file,
        SOURCE / "assets/asset-manifest.yaml",
    )
    assert _state(project) is WorkflowState.DRAFT_READY


@pytest.mark.parametrize(
    ("visual", "layer_id", "expected_kind"),
    [
        ("anatomy_3d", "L3", "comparison"),
        ("anatomy_3d", "L4", "timelapse"),
        ("comparison", "L1", "anatomy_animation"),
    ],
)
def test_draft_rejects_mismatched_explainer_layer_visual(
    tmp_path: Path, visual: str, layer_id: str, expected_kind: str,
) -> None:
    from healthvideo.workflows.draft import submit_draft

    project = _evidence_ready(tmp_path)
    board = read_yaml(SOURCE / "storyboard/storyboard.yaml")
    scene = board["scenes"][1]
    scene["explainer_layer_id"] = layer_id
    if visual == "anatomy_3d":
        scene.pop("anatomy", None)
        scene.pop("beats", None)
        scene.update(
            visual="anatomy_3d",
            anatomy3d={"template": "organ_zoom", "organs": ["liver"], "zoom_chain": ["Gan"]},
        )
    else:
        scene["visual"] = visual
    board_file = tmp_path / f"bad-{visual}-{layer_id}.yaml"
    write_yaml_atomic(board_file, board)

    with pytest.raises(
        ValueError,
        match=rf"Scene {scene['id']}: visual must match explainer layer {layer_id}: {expected_kind}",
    ):
        submit_draft(
            project,
            SOURCE / "script/script.yaml",
            board_file,
            SOURCE / "assets/asset-manifest.yaml",
        )
