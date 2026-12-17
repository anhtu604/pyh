"""Regression tests for FX.33: early truncated-prompt blocking, posts recheck, and revise_product routing."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.posts import (
    PostSet,
    validate_posts_yaml_source,
    validate_thumbnail_background_prompt,
)
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.workflows import (
    factory_deps,
    gate_review,
    product_review,
    review_budget,
    runner,
)
from tests.helpers import create_v2_project_fixture, write_posts_fixture
from tests.workflows.test_3d50_video_qa_before_gate import _setup_production_in_progress

NOW = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
REVIEWER = "BS Nguyễn Văn An"
REV = Path("revisions/001")

PB_N01_UNQUOTED_PROMPT = (
    "Flat 2D matte editorial illustration on a clean solid off-white #F7F4EC background; pill bottle"
)


def _append_raw_thumbnail(posts_path: Path, raw_thumbnail_block: str) -> None:
    base = posts_path.read_text(encoding="utf-8").rstrip() + "\n"
    posts_path.write_text(base + raw_thumbnail_block, encoding="utf-8")


def _medically_approved_project(tmp_path: Path) -> tuple[Path, Path]:
    project = create_v2_project_fixture(
        tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer=REVIEWER, now=NOW)
    rev = project / REV
    write_posts_fixture(rev)
    return project, rev


def _write_render(rev: Path, version: int) -> str:
    manifest = rev / product_review.RENDER_MANIFEST
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "provider": "silent",
                "frames": 225,
                "version": version,
                "renderer_identity": {
                    "name": "fixture",
                    "source_sha256": f"{version:064x}",
                },
            }
        ),
        encoding="utf-8",
    )
    (rev / "renders/video.mp4").write_bytes(f"synthetic-mp4-{version}".encode())
    return sha256_file(manifest)


def _write_report(rev: Path, *, scores: dict[str, int], issues: list[dict], summary: str = "Fixture review") -> Path:
    report = rev / product_review.REPORT
    write_yaml_atomic(
        report,
        {
            "scores": scores,
            "summary": summary,
            "issues": issues,
        },
    )
    return report


def _setup_r5_product_project(tmp_path: Path, *, with_thumbnail: bool = True) -> tuple[Path, Path]:
    project = _setup_production_in_progress(tmp_path / "projects")
    rev = project / REV
    (rev / product_review.LOG).unlink(missing_ok=True)
    write_yaml_atomic(rev / review_budget.LEDGER, {"version": 1, "stages": {}})
    write_posts_fixture(rev)
    if with_thumbnail:
        (rev / "posts/thumbnail.png").write_bytes(b"png-v1")
    return project, rev


def _posts_issue(
    *,
    issue_id: str = "PR-POSTS-01",
    problem: str = "Thumbnail sai chủ đề vì background_prompt bị cụt.",
    fix: str = "Bọc background_prompt trong nháy và dựng lại thumbnail.",
) -> dict:
    return {
        "at": "posts",
        "criterion": "bai_dang",
        "kind": "defect",
        "issue_id": issue_id,
        "problem": problem,
        "fix": fix,
        "fixable": True,
    }


def _record_budgeted_round(
    project: Path,
    event_id: str,
    *,
    scores: dict[str, int],
    issues: list[dict],
) -> dict:
    rev = project / REV
    review_budget.consume_review_budget(rev, "product", event_id)
    report = _write_report(rev, scores=scores, issues=issues)
    review_budget.finish_attempt(
        rev, "product", event_id, outcome="reported", detail="fixture", report=report
    )
    return product_review.record_review(
        project, product_review.render_hash(project), event_id=event_id
    )


def _exhaust_three_rounds_with_posts_issue(
    tmp_path: Path,
    *,
    extra_nonfixable_issue: bool = False,
) -> tuple[Path, Path, str]:
    project, rev = _setup_r5_product_project(tmp_path)
    render_sha = _write_render(rev, 1)
    failing_scores = {**dict.fromkeys(product_review.CRITERIA, 8), "bai_dang": 5}
    for idx in range(1, 4):
        if idx > 1:
            product_review.mark_submitted(rev)
        render_sha = _write_render(rev, idx)
        issues = [_posts_issue(issue_id=f"PR{idx}-POSTS")]
        if extra_nonfixable_issue:
            issues.append(
                {
                    "at": "S02@00:10",
                    "criterion": "hinh_ro",
                    "kind": "defect",
                    "issue_id": f"PR{idx}-S02",
                    "problem": "Ghi chú bố cục nhẹ không nằm trong phạm vi sửa.",
                    "fix": "Ghi nhận cho cổng video.",
                    "fixable": False,
                }
            )
        _record_budgeted_round(project, f"round-{idx}", scores=failing_scores, issues=issues)
    status = review_budget.review_budget_status(rev, "product")
    assert status["used"] == 3
    assert status["limit"] == 3
    assert status["exhausted"] is True
    return project, rev, render_sha


# ---------------------------------------------------------------------------
# 1. Early blocking of truncated / unquoted-# background_prompt
# ---------------------------------------------------------------------------


def test_unquoted_yaml_hash_background_prompt_blocked_and_quoted_passes(tmp_path: Path) -> None:
    """PB-N01 real data: bare YAML ` #F7F4EC` truncates background_prompt -> blocked with quote hint."""
    project, rev = _medically_approved_project(tmp_path)
    posts_path = rev / "posts/posts.yaml"
    cli = CliRunner()

    # Bare YAML scalar with ` #F7F4EC` gets truncated to "... clean solid off-white" by PyYAML.
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            f"  background_prompt: {PB_N01_UNQUOTED_PROMPT}\n"
            "  seed: 42\n"
        ),
    )

    raw_errors = validate_posts_yaml_source(posts_path.read_text(encoding="utf-8"))
    assert raw_errors
    assert any("nháy" in err for err in raw_errors)

    check_errors = gate_review.check_revision_posts(rev)
    assert any("nháy" in err for err in check_errors)
    assert factory_deps.posts_ready(project) is False
    runner_err = runner._posts_validation_problem(project)
    assert runner_err is not None and "nháy" in runner_err

    cli_fail = cli.invoke(app, ["step", "posts-check", str(project)])
    assert cli_fail.exit_code == 1
    assert "nháy" in cli_fail.stdout

    # Double-quoted version preserves the full prompt and passes all checks.
    write_posts_fixture(rev)
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            f'  background_prompt: "{PB_N01_UNQUOTED_PROMPT}"\n'
            "  seed: 42\n"
        ),
    )
    assert validate_posts_yaml_source(posts_path.read_text(encoding="utf-8")) == []
    assert gate_review.check_revision_posts(rev) == []
    assert factory_deps.posts_ready(project) is True
    assert runner._posts_validation_problem(project) is None

    cli_ok = cli.invoke(app, ["step", "posts-check", str(project)])
    assert cli_ok.exit_code == 0, cli_ok.output

    # Single-quoted, block scalar (>-), and parenthesized (#F7F4EC) also pass cleanly.
    for variant in (
        f"  background_prompt: '{PB_N01_UNQUOTED_PROMPT}'\n",
        (
            "  background_prompt: >-\n"
            "    Flat 2D matte editorial illustration on a clean solid off-white\n"
            "    #F7F4EC background; pill bottle\n"
        ),
        (
            "  background_prompt: Flat 2D matte editorial illustration on a clean solid "
            "off-white (#F7F4EC) background; pill bottle\n"
        ),
    ):
        write_posts_fixture(rev)
        _append_raw_thumbnail(
            posts_path,
            'thumbnail:\n  headline: "Than giải độc?"\n' + variant + "  seed: 42\n",
        )
        assert gate_review.check_revision_posts(rev) == []


def test_truncated_or_too_short_background_prompt_blocked_without_breaking_legacy_schema(
    tmp_path: Path,
) -> None:
    """Parsed prompt checks catch short or mid-phrase truncation while keeping saved PostSet schema intact."""
    _project, rev = _medically_approved_project(tmp_path)
    posts_path = rev / "posts/posts.yaml"

    # Quoted mid-phrase truncation (exact PB-N01 parsed result) & short prompt are caught.
    assert validate_thumbnail_background_prompt("Flat 2D matte")
    assert validate_thumbnail_background_prompt(
        "Flat 2D matte editorial illustration on a clean solid off-white"
    )
    assert validate_thumbnail_background_prompt(
        "Flat 2D matte editorial illustration on a clean solid background,"
    )
    assert validate_thumbnail_background_prompt(
        "Flat 2D matte editorial illustration on warm off-white (#F7F4EC"
    )
    assert validate_thumbnail_background_prompt(PB_N01_UNQUOTED_PROMPT) == []

    # Unquoted value starting directly with `#` (YAML parses as None) still reports the quote hint.
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            "  background_prompt: #F7F4EC background; pill bottle\n"
            "  seed: 42\n"
        ),
    )
    null_errors = gate_review.check_revision_posts(rev)
    assert any("nháy" in err for err in null_errors)

    # Multi-line bare scalar with ` #` on continuation line is also blocked.
    write_posts_fixture(rev)
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            "  background_prompt: Flat 2D matte editorial illustration on a clean solid\n"
            "    off-white #F7F4EC background; pill bottle\n"
            "  seed: 42\n"
        ),
    )
    multi_errors = gate_review.check_revision_posts(rev)
    assert any("nháy" in err for err in multi_errors)

    # Legacy saved PostSet schema with short prompt still deserializes and passes gate check_thumbnail_prompt=False.
    write_posts_fixture(rev)
    data = read_yaml(posts_path)
    data["thumbnail"] = {
        "headline": "Than giải độc?",
        "background_prompt": "Flat illustration",
        "seed": 7,
    }
    write_yaml_atomic(posts_path, data)
    loaded = PostSet.model_validate(read_yaml(posts_path))
    assert loaded.thumbnail is not None and loaded.thumbnail.background_prompt == "Flat illustration"
    assert gate_review.check_revision_posts(rev, check_thumbnail_prompt=False) == []
    assert gate_review.check_revision_posts(rev, check_thumbnail_prompt=True) != []


# ---------------------------------------------------------------------------
# 2. One-shot Station 12 posts recheck after 3/3 budget exhaustion
# ---------------------------------------------------------------------------


def test_exhausted_3_of_3_edited_posts_gets_exactly_one_recheck_and_unchanged_keeps_warning_submit(
    tmp_path: Path,
) -> None:
    """3/3 exhausted, last round fixable posts issue, same render-manifest:
    - posts unchanged -> submit_video (warning when eligible)
    - posts edited -> product_review + 1 bounded consume_review_budget slot (idempotent, no 2nd slot)
    - regular render_hash stays render-manifest sha256 only.
    """
    project, rev, render_sha = _exhaust_three_rounds_with_posts_issue(tmp_path)
    posts_path = rev / "posts/posts.yaml"
    assert product_review.render_hash(project) == render_sha

    # 1. Posts unchanged -> old behavior: submit_video with presentation warning, no extra budget.
    assert product_review.next_product_action(project, create_question=False) == "submit_video"
    eligible, warnings = product_review.exhausted_presentation_warnings_eligible(project)
    assert eligible is True
    assert [w["issue_id"] for w in warnings] == ["PR3-POSTS"]
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "unchanged-posts")

    # 2. Edit posts/posts.yaml (render-manifest unchanged!).
    old_posts_bytes = posts_path.read_bytes()
    updated_posts = read_yaml(posts_path)
    updated_posts["thumbnail"] = {
        "headline": "Than giải độc?",
        "background_prompt": PB_N01_UNQUOTED_PROMPT,
        "seed": 42,
    }
    write_yaml_atomic(posts_path, updated_posts)
    assert product_review.render_hash(project) == render_sha

    # New posts must be reviewed, not silently submitted under stale warnings.
    assert product_review.exhausted_presentation_warnings_eligible(project) == (False, [])
    assert product_review.dispatch_review_block_reason(project) is None
    assert product_review.incremental_context(project) == ""
    assert product_review.next_product_action(project, create_question=False) == "product_review"

    # consume_review_budget grants exactly one slot for this posts hash (idempotent for same event_id).
    ordinal = review_budget.consume_review_budget(rev, "product", "posts-recheck-1")
    assert ordinal == 4
    assert review_budget.consume_review_budget(rev, "product", "posts-recheck-1") == ordinal

    # Second reservation with same posts fails immediately (no 2nd round for same hash).
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "posts-recheck-2")

    # Complete the one recheck and verify it stays outside regular count (still 3/3) and passes cleanly.
    report = _write_report(rev, scores=dict.fromkeys(product_review.CRITERIA, 8), issues=[])
    review_budget.finish_attempt(
        rev, "product", "posts-recheck-1", outcome="reported", detail="rechecked", report=report
    )
    entry = product_review.record_review(
        project, product_review.render_hash(project), event_id="posts-recheck-1"
    )
    assert entry["passed"] is True
    status_after = review_budget.review_budget_status(rev, "product")
    assert status_after["used"] == 3
    assert status_after["exhausted"] is True

    # Calling consume_review_budget again with the same posts still raises ReviewBudgetExhausted.
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "posts-recheck-3")
    assert product_review.next_product_action(project, create_question=False) == "submit_video"
    product_review.require_passed_review(project)

    # Reverting posts back to an already-reviewed hash never reopens another recheck.
    posts_path.write_bytes(old_posts_bytes)
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "posts-recheck-old-hash")


def test_exhausted_thumbnail_regeneration_only_and_mixed_pbn01_issues_get_one_recheck(
    tmp_path: Path,
) -> None:
    """Regenerating posts/thumbnail.png alone (with mixed PB-N01 fixable posts + non-fixable other issues)
    triggers exactly one recheck; failed technical attempt can retry once; failed verdict does not re-open."""
    project, rev, render_sha = _exhaust_three_rounds_with_posts_issue(
        tmp_path, extra_nonfixable_issue=True
    )
    thumb_path = rev / "posts/thumbnail.png"
    thumb_path.write_bytes(b"png-v2-regenerated")
    assert product_review.render_hash(project) == render_sha

    assert product_review.next_product_action(project, create_question=False) == "product_review"

    # Technical failure on the recheck attempt does not burn the one-shot slot.
    review_budget.consume_review_budget(rev, "product", "thumb-recheck-timeout")
    review_budget.finish_attempt(
        rev, "product", "thumb-recheck-timeout", outcome="failed", detail="CLI timeout"
    )
    assert product_review.next_product_action(project, create_question=False) == "product_review"

    # Successful retry consumes the one slot and records a presentation-only failed verdict.
    review_budget.consume_review_budget(rev, "product", "thumb-recheck-ok")
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "thumb-recheck-dup")

    report = _write_report(
        rev,
        scores={**dict.fromkeys(product_review.CRITERIA, 8), "hinh_ro": 6},
        issues=[
            {
                "at": "S02@00:10",
                "criterion": "hinh_ro",
                "kind": "defect",
                "issue_id": "PR4-S02",
                "problem": "Ghi chú bố cục nhẹ.",
                "fix": "Ghi nhận cho cổng video.",
                "fixable": False,
            }
        ],
    )
    review_budget.finish_attempt(
        rev, "product", "thumb-recheck-ok", outcome="reported", detail="rechecked", report=report
    )
    product_review.record_review(
        project, product_review.render_hash(project), event_id="thumb-recheck-ok"
    )

    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "thumb-recheck-after")
    assert product_review.next_product_action(project, create_question=False) == "submit_video"
    eligible, warnings = product_review.exhausted_presentation_warnings_eligible(project)
    assert eligible is True
    assert [w["issue_id"] for w in warnings] == ["PR4-S02"]


# ---------------------------------------------------------------------------
# 3. Same render + unfixed fixable posts issue + budget available -> revise_product
# ---------------------------------------------------------------------------


def test_same_render_unfixed_posts_issue_with_budget_routes_to_revise_product(
    tmp_path: Path,
) -> None:
    """When budget remains and the current render still has an unfixed fixable posts issue,
    next_product_action routes to revise_product (both on round 1 and after a rebuild repeat),
    and once posts is edited routes to product_review."""
    project, rev = _setup_r5_product_project(tmp_path)
    failing_scores = {**dict.fromkeys(product_review.CRITERIA, 8), "bai_dang": 5}
    posts_path = rev / "posts/posts.yaml"

    # Round 1 (1/3 budget): same render, unfixed posts issue -> revise_product.
    _write_render(rev, 1)
    _record_budgeted_round(
        project,
        "r1",
        scores=failing_scores,
        issues=[_posts_issue(issue_id="PR-POSTS-SAME")],
    )
    assert review_budget.review_budget_status(rev, "product")["used"] == 1
    assert product_review.next_product_action(project, create_question=False) == "revise_product"

    # PB-N01 pattern: Round 2 grades a rebuilt render while posts was NEVER touched (2/3 budget).
    # Repeated issue across untouched rebuild must still route to revise_product, NOT submit_video warning.
    _write_render(rev, 2)
    _record_budgeted_round(
        project,
        "r2",
        scores=failing_scores,
        issues=[_posts_issue(issue_id="PR-POSTS-SAME")],
    )
    status = review_budget.review_budget_status(rev, "product")
    assert status["used"] == 2
    assert status["limit"] == 3
    assert status["exhausted"] is False
    assert product_review.next_product_action(project, create_question=False) == "revise_product"

    # Verify posts/posts.yaml is editable within revise_product scope and rejects unquoted `#`.
    before = product_review.repair_files(project)
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            f"  background_prompt: {PB_N01_UNQUOTED_PROMPT}\n"
            "  seed: 42\n"
        ),
    )
    with pytest.raises(ValueError, match="nháy"):
        product_review.check_repair(project, before)

    # Valid quoted fix passes check_repair, and even if fix_attempted=1 with same render-manifest,
    # next_product_action routes to product_review (treating edited posts as new input).
    write_posts_fixture(rev)
    _append_raw_thumbnail(
        posts_path,
        (
            "thumbnail:\n"
            '  headline: "Than giải độc?"\n'
            f'  background_prompt: "{PB_N01_UNQUOTED_PROMPT}"\n'
            "  seed: 42\n"
        ),
    )
    product_review.check_repair(project, before)
    product_review.mark_fix_attempted(project)
    assert product_review.next_product_action(project, create_question=False) == "product_review"


def test_pbn01_four_rounds_after_render_recheck_still_gets_one_posts_recheck(
    tmp_path: Path,
) -> None:
    """Exact PB-N01 2026-12-17 timeline: 3/3 regular rounds + 4th render-recheck round all had
    fixable posts issue; then posts + thumbnail fixed without changing render-manifest -> 1 posts recheck."""
    project, rev, _render3 = _exhaust_three_rounds_with_posts_issue(
        tmp_path, extra_nonfixable_issue=True
    )
    # Round 4: rebuilt render graded via product_recheck_hash, still failing on posts.
    render4 = _write_render(rev, 4)
    assert product_review.next_product_action(project, create_question=False) == "product_review"
    _record_budgeted_round(
        project,
        "round-4-render-recheck",
        scores={**dict.fromkeys(product_review.CRITERIA, 8), "bai_dang": 5},
        issues=[
            _posts_issue(issue_id="PR4-POSTS"),
            {
                "at": "S05@00:30",
                "criterion": "hinh_ro",
                "kind": "defect",
                "issue_id": "PR4-S05",
                "problem": "Ghi chú bố cục nhẹ.",
                "fix": "Ghi nhận.",
                "fixable": False,
            },
        ],
    )
    assert review_budget.review_budget_status(rev, "product")["used"] == 3
    assert product_review.render_hash(project) == render4

    # Before fixing posts -> submit_video warning (old behavior).
    assert product_review.next_product_action(project, create_question=False) == "submit_video"

    # Now posts.yaml is fixed and thumbnail regenerated (render-manifest unchanged).
    posts_path = rev / "posts/posts.yaml"
    updated = read_yaml(posts_path)
    updated["thumbnail"] = {
        "headline": "Than giải độc?",
        "background_prompt": PB_N01_UNQUOTED_PROMPT,
        "seed": 42,
    }
    write_yaml_atomic(posts_path, updated)
    (rev / "posts/thumbnail.png").write_bytes(b"png-pbn01-fixed")
    assert product_review.render_hash(project) == render4

    # Gets exactly one recheck slot for the fixed posts/thumbnail.
    assert product_review.next_product_action(project, create_question=False) == "product_review"
    review_budget.consume_review_budget(rev, "product", "round-5-posts-recheck")
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        review_budget.consume_review_budget(rev, "product", "round-5-posts-recheck-dup")

