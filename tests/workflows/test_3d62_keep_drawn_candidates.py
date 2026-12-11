"""Regression tests for 3D.62: preserve drawn candidates across interruptions and diagnose invalid_png."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.visuals import illustration
from healthvideo.workflows import (
    factory,
    gate_review,
    incidents,
    production_retry,
    repair_service,
    visual_review,
)
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record

NOW = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)


def _setup_cli_repo(root: Path, yaml_text: str) -> Path:
    profiles = root / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    (profiles / "brand.vi.yaml").write_bytes((illustration.REPO_ROOT / "profiles/brand.vi.yaml").read_bytes())
    (profiles / "illustration.yaml").write_text(yaml_text, encoding="utf-8")
    return root


def _usage(root: Path) -> dict[str, int]:
    path = root / "cache/illustration-usage.json"
    if not path.is_file():
        return {}
    dates = json.loads(path.read_text(encoding="utf-8"))
    return next(reversed(dates.values()))


def _make_board(assets: list[tuple[str, str]]) -> Storyboard:
    scenes = [
        {
            "id": scene_id,
            "start_frame": idx * 90,
            "duration_frames": 90,
            "narration": f"Lời thoại minh họa cho cảnh {scene_id}.",
            "visual": "whiteboard",
            "on_screen_text": f"Cảnh {scene_id}",
            "visual_assets": [{"path": asset_path, "role": "whiteboard"}],
        }
        for idx, (scene_id, asset_path) in enumerate(assets)
    ]
    return Storyboard.model_validate({"title": "3D.62 Fixture", "scenes": scenes})


def _make_manifest(specs: list[tuple[str, str, int]]) -> AssetManifest:
    return AssetManifest.model_validate({
        "assets": [
            {**illustration_record(), "path": path, "prompt": prompt, "seed": seed}
            for path, prompt, seed in specs
        ]
    })


def _write_receipt_png(
    path: Path,
    *,
    width: int,
    height: int,
    color: tuple[int, int, int],
    recipe_sha256: str,
    seed: int,
    provider: str = "agy_cli",
    model_id: str | None = None,
) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), color).save(path, format="PNG")
    digest = sha256_file(path)
    receipt = {
        "recipe_sha256": recipe_sha256,
        "sha256": digest,
        "seed": seed,
        "provider": provider,
        "model_id": model_id if model_id is not None else illustration.CLI_SOURCES[provider][1],
    }
    path.with_suffix(".flux.json").write_text(json.dumps(receipt), encoding="utf-8")
    return digest


# ===========================================================================
# 1. Batch of 5 images interrupted after image 3 -> resume calls only 4 & 5
# ===========================================================================


def test_batch_of_5_interrupted_after_3_resumes_only_for_4_and_5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 3\ncandidates_per_image: 1\n",
    )
    project = tmp_path / "projects/demo"
    rev = project / "revisions/001"
    rev.mkdir(parents=True)
    write_yaml_atomic(project / "project.yaml", {
        "schema_version": "2.0",
        "slug": "demo",
        "active_revision": "001",
        "state": WorkflowState.PRODUCTION_IN_PROGRESS.value,
    })

    specs = [
        (f"assets/illustrations/img-{i}.png", f"Calm editorial still life number {i}, no text", 700 + i * 10)
        for i in range(1, 6)
    ]
    board = _make_board([(f"S0{i}", specs[i - 1][0]) for i in range(1, 6)])
    manifest = _make_manifest(specs)

    calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        calls.append(argv[2])
        Image.new("RGB", (128, 96), (20 * len(calls), 120, 140)).save(
            cwd / illustration.IMAGE_FILENAME, format="PNG",
        )
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    # Run 1: hits daily_limit after drawing images 1..3.
    with pytest.raises(incidents.RuntimeIncidentError) as stopped:
        visual_review.ensure_candidates(rev, board, manifest, provider=illustration.select_provider(repo))
    assert stopped.value.incident.code == incidents.ILLUSTRATION_DAILY_LIMIT_CODE
    assert len(calls) == 3
    assert _usage(repo) == {"agy_cli": 3}

    # Index already persisted incrementally for images 1..3; review is NOT pending/complete yet.
    partial = read_yaml(rev / visual_review.CANDIDATES)
    assert [len(a["candidates"]) for a in partial["assets"]] == [1, 1, 1, 0, 0]
    first_three_before = [
        (a["candidates"][0]["path"], a["candidates"][0]["sha256"]) for a in partial["assets"][:3]
    ]
    assert visual_review.review_pending(project) is False
    assert visual_review.review_complete(rev) is False

    # Run 2 (higher daily cap): draws ONLY images 4 and 5 (2 new calls, 5 total).
    (repo / "profiles/illustration.yaml").write_text(
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 10\ncandidates_per_image: 1\n",
        encoding="utf-8",
    )
    completed = visual_review.ensure_candidates(rev, board, manifest, provider=illustration.select_provider(repo))
    assert len(calls) == 5
    assert _usage(repo) == {"agy_cli": 5}
    assert all("number 4" in prompt or "number 5" in prompt for prompt in calls[3:])
    assert [len(a["candidates"]) for a in completed["assets"]] == [1, 1, 1, 1, 1]
    assert [
        (a["candidates"][0]["path"], a["candidates"][0]["sha256"]) for a in completed["assets"][:3]
    ] == first_three_before
    for path, sha in first_three_before:
        assert sha256_file(rev / path) == sha


# ===========================================================================
# 2. On-disk candidates with matching receipts missing from index -> 0 calls
# ===========================================================================


def test_on_disk_candidates_with_matching_receipt_missing_from_index_reused_zero_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 10\ncandidates_per_image: 1\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    provider = illustration.select_provider(repo)

    specs = [
        ("assets/illustrations/a1.png", "Warm bowl of brown rice on wooden desk, no text", 52005),
        ("assets/illustrations/a2.png", "Plain notebook beside teal pen, no text", 52027),
        ("assets/illustrations/a3.png", "Unmatched bad-receipt asset to draw fresh, no text", 52036),
    ]
    board = _make_board([(f"S0{i}", specs[i - 1][0]) for i in range(1, 4)])
    manifest = _make_manifest(specs)

    # Mirror PYH-001 rev 004: asset-20/round-0 has matching candidate-1 for a1 PLUS unrelated candidate-2/3.
    a1_recipe = provider.illustration_recipe_hash(specs[0][1], 1080, 1920, specs[0][2])
    a1_sha = _write_receipt_png(
        rev / "reviews/visual/asset-20/round-0/candidate-1.png",
        width=1080, height=1920, color=(24, 166, 166), recipe_sha256=a1_recipe, seed=52005,
    )
    unrelated_recipe = provider.illustration_recipe_hash("Unrelated older asset", 1080, 1920, 42012)
    unrelated_sha = _write_receipt_png(
        rev / "reviews/visual/asset-20/round-0/candidate-2.png",
        width=1080, height=1920, color=(200, 120, 40), recipe_sha256=unrelated_recipe, seed=42012,
    )

    # a2 is on disk at asset-21/round-0/candidate-1.png (drawn by fallback codex_cli).
    a2_recipe = provider.illustration_recipe_hash(specs[1][1], 1080, 1920, specs[1][2])
    a2_sha = _write_receipt_png(
        rev / "reviews/visual/asset-21/round-0/candidate-1.png",
        width=1080, height=1920, color=(18, 48, 74), recipe_sha256=a2_recipe, seed=52027,
        provider="codex_cli",
    )

    # Put invalid/mismatched files for a3 that MUST NOT be reused:
    # - wrong dimensions (64x64 instead of 1080x1920)
    a3_recipe = provider.illustration_recipe_hash(specs[2][1], 1080, 1920, specs[2][2])
    wrong_dim = rev / "reviews/visual/asset-22/round-0/candidate-1.png"
    wrong_dim_sha = _write_receipt_png(
        wrong_dim, width=64, height=64, color=(90, 90, 90), recipe_sha256=a3_recipe, seed=52036,
    )
    # - wrong provider/model in receipt
    wrong_prov = rev / "reviews/visual/asset-23/round-0/candidate-1.png"
    wrong_prov_sha = _write_receipt_png(
        wrong_prov, width=1080, height=1920, color=(90, 10, 90), recipe_sha256=a3_recipe, seed=52036,
        provider="agy_cli", model_id="wrong-model",
    )

    cli_calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        cli_calls.append(argv[2])
        Image.new("RGB", (128, 96), (244, 185, 66)).save(cwd / illustration.IMAGE_FILENAME, format="PNG")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    # First verify 0 calls when only a1 and a2 are in the board/manifest (no candidates.yaml at all!).
    board_two = _make_board([("S01", specs[0][0]), ("S02", specs[1][0])])
    manifest_two = _make_manifest(specs[:2])
    reused_only = visual_review.ensure_candidates(rev, board_two, manifest_two, provider=provider)
    assert cli_calls == []
    assert _usage(repo) == {}
    assert [c["path"] for c in reused_only["assets"][0]["candidates"]] == [
        "reviews/visual/asset-20/round-0/candidate-1.png"
    ]
    assert reused_only["assets"][0]["candidates"][0]["sha256"] == a1_sha
    assert reused_only["assets"][0]["candidates"][0]["provider"] == "agy_cli"
    assert [c["path"] for c in reused_only["assets"][1]["candidates"]] == [
        "reviews/visual/asset-21/round-0/candidate-1.png"
    ]
    assert reused_only["assets"][1]["candidates"][0]["sha256"] == a2_sha
    assert reused_only["assets"][1]["candidates"][0]["provider"] == "codex_cli"

    # Now delete candidates.yaml and run all 3: a1 & a2 reuse with 0 calls; ONLY a3 calls CLI once!
    (rev / visual_review.CANDIDATES).unlink()
    full = visual_review.ensure_candidates(rev, board, manifest, provider=provider)
    assert len(cli_calls) == 1
    assert "Unmatched bad-receipt asset" in cli_calls[0]
    assert _usage(repo) == {"agy_cli": 1}
    assert full["assets"][0]["candidates"][0]["sha256"] == a1_sha
    assert full["assets"][1]["candidates"][0]["sha256"] == a2_sha
    # Existing disk files (including unrelated candidate-2 and bad-receipt slots) were NEVER overwritten.
    assert sha256_file(rev / "reviews/visual/asset-20/round-0/candidate-2.png") == unrelated_sha
    assert sha256_file(wrong_dim) == wrong_dim_sha
    assert sha256_file(wrong_prov) == wrong_prov_sha


# ===========================================================================
# 3. Changing candidates_per_image 3 -> 1 never redraws or deletes existing
# ===========================================================================


def test_changing_candidates_per_image_3_to_1_keeps_existing_indexed_and_unindexed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 20\ncandidates_per_image: 3\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    specs = [
        ("assets/illustrations/tea.png", "Ceramic teacup on teal coaster, no text", 801),
        ("assets/illustrations/scale.png", "Classic navy balance scale on table, no text", 811),
    ]
    board = _make_board([("S01", specs[0][0]), ("S02", specs[1][0])])
    manifest = _make_manifest(specs)

    calls: list[str] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        calls.append(argv[2])
        Image.new("RGB", (128, 96), (25 * len(calls) % 255, 130, 160)).save(
            cwd / illustration.IMAGE_FILENAME, format="PNG",
        )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    provider_three = illustration.select_provider(repo)
    recipe_three = provider_three.illustration_recipe_hash(specs[0][1], 1080, 1920, specs[0][2])
    stamp_three = illustration.candidate_generation_stamp(provider_three)

    initial = visual_review.ensure_candidates(rev, board, manifest, provider=provider_three)
    assert len(calls) == 6
    assert [len(a["candidates"]) for a in initial["assets"]] == [3, 3]
    before_files = {c["path"]: c["sha256"] for a in initial["assets"] for c in a["candidates"]}

    # Switch candidates_per_image 3 -> 1: recipe hash and stamp stay identical!
    (repo / "profiles/illustration.yaml").write_text(
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 20\ncandidates_per_image: 1\n",
        encoding="utf-8",
    )
    provider_one = illustration.select_provider(repo)
    assert provider_one.illustration_recipe_hash(specs[0][1], 1080, 1920, specs[0][2]) == recipe_three
    assert illustration.candidate_generation_stamp(provider_one) == stamp_three

    # 3a. With candidates.yaml intact: 0 calls, all 3 candidates per asset kept untouched.
    after_switch = visual_review.ensure_candidates(rev, board, manifest, provider=provider_one)
    assert len(calls) == 6
    assert [len(a["candidates"]) for a in after_switch["assets"]] == [3, 3]
    assert {c["path"]: c["sha256"] for a in after_switch["assets"] for c in a["candidates"]} == before_files

    # 3b. Even if candidates.yaml was lost (interrupted before save) while 3 candidates sit on disk:
    #     recover all 3 candidates from receipts with 0 calls, deleting nothing and drawing nothing!
    (rev / visual_review.CANDIDATES).unlink()
    recovered = visual_review.ensure_candidates(rev, board, manifest, provider=provider_one)
    assert len(calls) == 6
    assert [len(a["candidates"]) for a in recovered["assets"]] == [3, 3]
    assert {c["path"]: c["sha256"] for a in recovered["assets"] for c in a["candidates"]} == before_files
    for rel, sha in before_files.items():
        assert (rev / rel).is_file() and sha256_file(rev / rel) == sha


def test_partial_multi_candidate_asset_recovers_existing_and_draws_only_missing_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli]\ndaily_limit: 2\ncandidates_per_image: 3\n",
    )
    rev = tmp_path / "rev"
    rev.mkdir()
    specs = [("assets/illustrations/soup.png", "Warm soup bowl on wooden tray, no text", 900)]
    board = _make_board([("S01", specs[0][0])])
    manifest = _make_manifest(specs)

    calls: list[int] = []

    def fake_cli(argv, *, cwd, **_kwargs):
        calls.append(len(calls) + 1)
        Image.new("RGB", (128, 96), (40 * len(calls), 100, 150)).save(
            cwd / illustration.IMAGE_FILENAME, format="PNG",
        )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    # Run 1 draws candidate-1 and candidate-2 then hits daily_limit on candidate-3.
    with pytest.raises(incidents.RuntimeIncidentError) as stopped:
        visual_review.ensure_candidates(rev, board, manifest, provider=illustration.select_provider(repo))
    assert stopped.value.incident.code == incidents.ILLUSTRATION_DAILY_LIMIT_CODE
    assert len(calls) == 2
    assert not (rev / visual_review.CANDIDATES).exists()

    # Clear the global CLI cache to prove recovery comes from the revision's on-disk receipts!
    for cached in (repo / "cache/illustration-cli").glob("*"):
        if cached.is_file():
            cached.unlink()

    (repo / "profiles/illustration.yaml").write_text(
        "illustration_provider: [agy_cli]\ndaily_limit: 10\ncandidates_per_image: 3\n",
        encoding="utf-8",
    )
    done = visual_review.ensure_candidates(rev, board, manifest, provider=illustration.select_provider(repo))
    assert len(calls) == 3  # Only 1 new call for candidate-3!
    assert [c["seed"] for c in done["assets"][0]["candidates"]] == [900, 901, 902]


# ===========================================================================
# 4. CLI exit 0 without PNG -> log tail + specific reason + content_quality incident
# ===========================================================================


def test_cli_exit_zero_missing_file_logs_sanitized_tail_and_routes_incident_to_storyboard_director(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 20\ncandidates_per_image: 1\n",
    )
    project = create_v2_project_fixture(
        repo / "projects",
        state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=NOW)
    manifest_meta = read_yaml(project / "project.yaml")
    manifest_meta["state"] = WorkflowState.PRODUCTION_IN_PROGRESS.value
    write_yaml_atomic(project / "project.yaml", manifest_meta)
    rev = project / "revisions/001"

    specs = [
        ("assets/illustrations/s01-ok.png", "Clean ceramic rice bowl on desk, no text", 601),
        ("assets/illustrations/s02-bad.png", "Porridge bowl that fails all sources, no text", 602),
        ("assets/illustrations/s03-later.png", "Medical folder on clean table, no text", 603),
    ]
    board = _make_board([("S01", specs[0][0]), ("S02", specs[1][0]), ("S03", specs[2][0])])
    manifest = _make_manifest(specs)

    env_secret = "SUPER_SECRET_ENV_VALUE_3D62_999999"
    monkeypatch.setenv("PYH_TEST_API_KEY", env_secret)

    def fake_cli(argv, *, cwd, **options):
        tool = Path(argv[0]).stem
        prompt = options["input"] if options.get("input") is not None else argv[2]
        if "s01-ok" in prompt or "Clean ceramic rice bowl" in prompt:
            Image.new("RGB", (128, 96), (20, 150, 140)).save(cwd / illustration.IMAGE_FILENAME, format="PNG")
            return subprocess.CompletedProcess(argv, 0, stdout="success-not-logged", stderr="")
        # For S02: BOTH agy_cli and codex_cli exit 0 without creating illustration.png!
        noisy_prefix = "filler-line-" * 600 + "\n"
        leaky_stdout = (
            noisy_prefix
            + "OPENAI_API_KEY=sk-proj-fakekey1234567890abcdef\n"
            + f"leaked={env_secret}\n"
            + "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\n"
            + f"{tool} final diagnostic: Windows denied writing illustration.png\n"
        )
        return subprocess.CompletedProcess(argv, 0, stdout=leaky_stdout, stderr=f"{tool} stderr detail")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    with pytest.raises(incidents.RuntimeIncidentError) as caught:
        visual_review.ensure_candidates(rev, board, manifest, provider=illustration.select_provider(repo))

    inc = caught.value.incident
    assert inc.code == illustration.ILLUSTRATION_INVALID_CODE
    assert inc.klass == "content_quality"
    assert inc.target == incidents.Target(file="assets/illustrations/s02-bad.png", scene="S02")
    assert inc.details is not None
    assert inc.details["asset"] == "assets/illustrations/s02-bad.png"
    assert inc.details["scenes"] == ["S02"]
    assert inc.details["missing"] == ["assets/illustrations/s02-bad.png"]
    assert len(inc.evidence) == 2

    # S01 was already persisted incrementally in candidates.yaml before S02 failed!
    saved_index = read_yaml(rev / visual_review.CANDIDATES)
    assert len(saved_index["assets"][0]["candidates"]) == 1
    assert saved_index["assets"][1]["candidates"] == []

    # Verify BOTH failure logs contain sanitized tail (<= 4 KB) + specific missing_file reason, and NO secrets.
    for rel_log in inc.evidence:
        log_text = (repo / rel_log).read_text(encoding="utf-8")
        assert "Exit code: 0" in log_text
        assert "Result: invalid_png" in log_text
        assert "Reason: missing_file:" in log_text
        assert "Output tail:" in log_text
        assert "Windows denied writing illustration.png" in log_text
        assert env_secret not in log_text
        assert "sk-proj-fakekey1234567890abcdef" not in log_text
        assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in log_text
        assert "OPENAI_API_KEY=sk-" not in log_text
        tail_body = log_text.split("Output tail:\n", 1)[1].rstrip("\n")
        assert len(tail_body.encode("utf-8")) <= illustration.CLI_LOG_TAIL_BYTES

    # Verify production_retry treats this as non-transient validation (never transient backoff loop)
    # and repair_service delegates S02 to storyboard_director.
    production_retry.record_failure(repo, project, WorkflowState.PRODUCTION_IN_PROGRESS, caught.value)
    status = production_retry.retry_status(repo, project, WorkflowState.PRODUCTION_IN_PROGRESS)
    assert status["kind"] == "validation"
    assert status["allowed"] is False

    logs = repo / "topics/logs" / project.name
    incidents.write_blocked(logs / "blocked.txt", str(caught.value), inc)
    monkeypatch.setattr(repair_service, "_active", lambda *_: False)
    monkeypatch.setattr(factory, "wake_background", lambda *_: None)
    outcome = repair_service.repair_once(
        repo, project.name, invoke=lambda *a, **kw: pytest.fail("must not invoke LLM diagnosis"),
    )
    assert outcome == "retry_requested"
    guidance = read_yaml(logs / "leader-guidance.yaml")
    assert guidance["role"] == "storyboard_director"
    assert guidance["step"] == "revise_product"
    assert guidance["scenes"] == ["S02"]
    assert "assets/illustrations/s02-bad.png" in guidance["missing_assets"]


def test_fit_cli_output_reports_specific_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fitted = tmp_path / "fitted.png"

    # 1. Empty workdir -> missing_file
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(empty_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and reason.startswith("missing_file:")

    # 2. Wrong filename in workdir -> missing_file listing actual file
    wrong_name_dir = tmp_path / "wrong-name"
    wrong_name_dir.mkdir()
    Image.new("RGB", (64, 64), "teal").save(wrong_name_dir / "other.png", format="PNG")
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(wrong_name_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and "missing_file:" in reason and "other.png" in reason

    # 3. Symlink -> symlink
    sym_dir = tmp_path / "sym"
    sym_dir.mkdir()
    sym_target = sym_dir / illustration.IMAGE_FILENAME
    sym_target.write_bytes(b"placeholder")
    orig_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == sym_target or orig_is_symlink(self))
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(sym_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and reason.startswith("symlink:")
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # 4. Wrong directory (resolved parent escapes workdir) -> wrong_dir
    escape_dir = tmp_path / "escape"
    escape_dir.mkdir()
    outside = tmp_path / "outside.png"
    Image.new("RGB", (64, 64), "teal").save(outside, format="PNG")
    target_path = escape_dir / illustration.IMAGE_FILENAME
    target_path.write_bytes(b"placeholder")
    orig_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **kw: outside if self == target_path else orig_resolve(self, *a, **kw))
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(escape_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and reason.startswith("wrong_dir:")
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    # 5. PIL error (JPEG saved as illustration.png and corrupt bytes) -> pil_error with message
    jpeg_dir = tmp_path / "jpeg"
    jpeg_dir.mkdir()
    Image.new("RGB", (64, 64), "teal").save(jpeg_dir / illustration.IMAGE_FILENAME, format="JPEG")
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(jpeg_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and reason.startswith("pil_error:") and "PNG" in reason

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / illustration.IMAGE_FILENAME).write_bytes(b"not-an-image")
    outcome, reason = illustration.IllustrationProvider._fit_cli_output(corrupt_dir, fitted, 64, 64)
    assert outcome is None and reason is not None and reason.startswith("pil_error:")


def test_mixed_quota_and_invalid_png_remains_transient_provider_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_cli_repo(
        tmp_path / "repo",
        "illustration_provider: [agy_cli, codex_cli]\ndaily_limit: 10\ncandidates_per_image: 1\n",
    )

    def fake_cli(argv, **_kwargs):
        if Path(argv[0]).stem == "agy":
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="429: quota exhausted")
        return subprocess.CompletedProcess(argv, 0, stdout="no file generated", stderr="")

    monkeypatch.setattr(illustration.shutil, "which", lambda cmd: str(repo / f"{cmd}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", fake_cli)

    provider = illustration.select_provider(repo)
    with pytest.raises(incidents.RuntimeIncidentError) as caught:
        provider.generate_illustration("Simple teacup", out=tmp_path / "out.png", width=64, height=64, seed=1)
    assert caught.value.incident.code == "illustration.provider_unavailable"
    assert caught.value.incident.klass == "transient"
