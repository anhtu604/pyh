"""Offline unit and integration tests for ``healthvideo.workflows.dev_loop`` and CLI ``dev-loop``."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.process import process_token
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    app_update,
    chat,
    dashboard,
    dev_loop,
    factory,
    incidents,
    repair_service,
)

NOW = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
VALID_SHA = "cafe1234beef"


def _seed_project(root: Path, slug: str = "men-gan", revision: str = "001") -> Path:
    project_dir = root / "projects" / slug
    (project_dir / "revisions" / revision).mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": "production_in_progress",
            "active_revision": revision,
        },
    )
    (root / "topics/logs" / slug).mkdir(parents=True, exist_ok=True)
    return project_dir


def _seed_ticket(
    root: Path,
    *,
    ticket_id: str = "men-gan-aabbccddeeff",
    slug: str = "men-gan",
    revision: str = "001",
    opened_at: str = "2026-12-05T08:00:00+00:00",
    status: str = "open",
    ticket_klass: str = "deterministic_data",
    diag_klass: str | None = "code_defect",
    action: str | None = "repair",
    brief: str | None = "Sua loi thoi luong shorts_plan cho beat-split 3D.",
    requires_doctor: Any = None,
    files: list[str] | None = None,
    diag_evidence_only: bool = False,
    code: str = "shorts.duration",
    cause: str = "Beat-split 3D vuot nguong 180s.",
    incident_key: str | None = None,
    project_revision: str | None = None,
) -> tuple[Path, Path, str]:
    _seed_project(root, slug=slug, revision=project_revision or revision)
    key = incident_key or ("a" * 64 if ticket_id == "men-gan-aabbccddeeff" else f"{ticket_id.encode().hex():0<64}"[:64])
    diag_filename = f"diag-{key[:24]}.yaml" if not diag_evidence_only else "diag-alt-evidence.yaml"
    diag_rel = f"topics/logs/{slug}/{diag_filename}"
    diag_path = root / diag_rel

    ticket_payload: dict[str, Any] = {
        "incident_key": key,
        "slug": slug,
        "revision": revision,
        "station": "shorts_plan",
        "code": code,
        "target": {"file": "posts/shorts-plan.yaml"},
        "input_hash": "hash-" + key[:8],
        "klass": ticket_klass,
        "cause": cause,
        "code_version": "05fe0fd",
        "status": status,
        "opened_at": opened_at,
        "fixed_at": None,
        "fixed_by": None,
        "evidence": [diag_rel],
        "files": ["src/healthvideo/workflows/shorts_plan.py"] if files is None else files,
    }
    ticket_path = root / "topics/dev-tickets" / f"{ticket_id}.yaml"
    write_yaml_atomic(ticket_path, ticket_payload)

    diag_payload: dict[str, Any] = {
        "action": action,
        "cause": cause,
        "brief": brief,
        "requires_doctor": requires_doctor,
        "files": ["src/healthvideo/workflows/shorts_plan.py"] if files is None else files,
        "tests": ["tests/workflows/test_shorts_plan.py"],
        "evidence": ["topics/logs/men-gan/blocked.txt"],
    }
    if diag_klass is not None:
        diag_payload["klass"] = diag_klass
    write_yaml_atomic(diag_path, diag_payload)
    return ticket_path, diag_path, key


class FakeGitRecorder:
    """Offline git/subprocess recorder supporting worktree add/status/commit/merge/rebase/cleanup."""

    def __init__(
        self,
        *,
        branch: str = "master",
        dirty_main_status: str = "",
        worktree_changed: list[str] | None = None,
        commit_sha: str = VALID_SHA,
        deleted_renamed_tests: list[str] | None = None,
        master_test_count: int = 100,
        worktree_test_count: int = 100,
        master_advanced: bool = False,
        rebase_fails: bool = False,
        merge_fails: bool = False,
        merge_commit_fails: bool = False,
        progress_commit_fails: bool = False,
        manual_worktree_changes: dict[str, list[str]] | None = None,
    ) -> None:
        self.branch = branch
        self.dirty_main_status = dirty_main_status
        self.worktree_changed = list(worktree_changed or ["src/healthvideo/workflows/shorts_plan.py"])
        self.commit_sha = commit_sha
        self.deleted_renamed_tests = list(deleted_renamed_tests or [])
        self.master_test_count = master_test_count
        self.worktree_test_count = worktree_test_count
        self.master_advanced = master_advanced
        self.rebase_fails = rebase_fails
        self.merge_fails = merge_fails
        self.merge_commit_fails = merge_commit_fails
        self.progress_commit_fails = progress_commit_fails
        self.manual_worktree_changes = dict(manual_worktree_changes or {})
        self.calls: list[tuple[Path | None, list[str]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cwd = Path(kwargs["cwd"]) if kwargs.get("cwd") is not None else None
        self.calls.append((cwd, list(argv)))

        if "--collect-only" in argv:
            is_auto_wt = cwd is not None and cwd.name.startswith("auto-")
            count = self.worktree_test_count if is_auto_wt else self.master_test_count
            return subprocess.CompletedProcess(argv, 0, f"{count} tests collected in 0.1s\n", "")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return subprocess.CompletedProcess(argv, 0, f"{self.branch}\n", "")
        if argv[:3] == ["git", "rev-parse", "--short"]:
            return subprocess.CompletedProcess(argv, 0, f"{self.commit_sha}\n", "")
        if argv[:4] == ["git", "status", "--porcelain", "--"]:
            return subprocess.CompletedProcess(argv, 0, self.dirty_main_status, "")
        if argv[:4] == ["git", "-c", "core.quotePath=false", "status"]:
            if cwd is not None and cwd.name in self.manual_worktree_changes:
                lines = "".join(f" M {path}\n" for path in self.manual_worktree_changes[cwd.name])
                return subprocess.CompletedProcess(argv, 0, lines, "")
            lines = "".join(f" M {path}\n" for path in self.worktree_changed)
            return subprocess.CompletedProcess(argv, 0, lines, "")
        if argv[:4] == ["git", "-c", "core.quotePath=false", "diff"]:
            out = "".join(f"{path}\n" for path in self.deleted_renamed_tests)
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv[:3] == ["git", "merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(argv, 1 if self.master_advanced else 0, "", "")
        if argv[:3] == ["git", "rebase", "master"]:
            if self.rebase_fails:
                return subprocess.CompletedProcess(argv, 1, "", "CONFLICT (content): Merge conflict")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["git", "rebase", "--abort"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["git", "merge", "--squash"]:
            if self.merge_fails:
                return subprocess.CompletedProcess(argv, 1, "", "Automatic merge failed; fix conflicts")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["git", "commit", "-m"]:
            is_root_merge = cwd is not None and not cwd.name.startswith("auto-")
            if is_root_merge and argv[3] == "chore: progress" and self.progress_commit_fails:
                return subprocess.CompletedProcess(argv, 1, "", "pre-commit hook failed on progress")
            if is_root_merge and argv[3].startswith("fix(auto):") and self.merge_commit_fails:
                return subprocess.CompletedProcess(argv, 1, "", "pre-commit hook rejected commit")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["git", "worktree", "add"]:
            wt_path = Path(argv[5])
            wt_path.mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["git", "worktree", "remove"]:
            wt_path = Path(argv[4])
            shutil.rmtree(wt_path, ignore_errors=True)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["git", "push"]:
            raise AssertionError("dev_loop must NEVER call git push")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def git_argvs(self) -> list[list[str]]:
        return [argv for _, argv in self.calls]


# ---------------------------------------------------------------------------
# 1. Ticket selection
# ---------------------------------------------------------------------------


def test_select_next_ticket_picks_oldest_and_supports_3d19_shape(tmp_path: Path) -> None:
    _seed_ticket(
        tmp_path,
        ticket_id="men-gan-newer0000001",
        opened_at="2026-12-05T09:00:00+00:00",
        incident_key="b" * 64,
    )
    _seed_ticket(
        tmp_path,
        ticket_id="men-gan-older0000001",
        opened_at="2026-12-05T07:30:00+00:00",
        ticket_klass="deterministic_data",
        diag_klass="code_defect",
        action="repair",
        brief="Fix 3D.19 shorts_plan duration guard.",
        requires_doctor=None,
        diag_evidence_only=True,
        incident_key="c" * 64,
    )

    picked = dev_loop.select_next_ticket(tmp_path, {"tickets": {}}, now=NOW)
    assert picked is not None
    ticket, diag = picked
    assert ticket["id"] == "men-gan-older0000001"
    assert ticket["klass"] == "deterministic_data"
    assert diag["klass"] == "code_defect"
    assert diag["action"] == "repair"


def test_select_next_ticket_filters_ineligible_and_respects_retry_after(tmp_path: Path) -> None:
    cases = [
        ("t-fixed", {"status": "fixed"}, {}),
        ("t-needs-lead", {}, {"status": "needs_lead"}),
        ("t-done", {}, {"status": "done"}),
        ("t-pending", {}, {"status": "merged_pending_restart"}),
        ("t-max-fail", {}, {"failures": 2}),
        ("t-retry-future", {}, {"retry_after": (NOW + timedelta(minutes=30)).isoformat()}),
        ("t-req-doctor", {"requires_doctor": True}, {}),
        ("t-empty-brief", {"brief": "   "}, {}),
        ("t-not-repair", {"action": "delegate"}, {}),
        ("t-stale-rev", {"revision": "001", "project_revision": "002"}, {}),
        ("t-non-code-defect", {"ticket_klass": "deterministic_data", "diag_klass": "deterministic_data"}, {}),
        ("t-empty-files", {"files": []}, {}),
    ]
    ledger_tickets: dict[str, Any] = {}
    for idx, (tid, ticket_kw, entry_kw) in enumerate(cases):
        _seed_ticket(
            tmp_path,
            ticket_id=tid,
            slug=f"slug-{idx}",
            opened_at=f"2026-12-05T0{idx % 9}:00:00+00:00",
            incident_key=f"{idx:064x}",
            **ticket_kw,
        )
        if entry_kw:
            ledger_tickets[tid] = entry_kw

    assert dev_loop.select_next_ticket(tmp_path, {"tickets": ledger_tickets}, now=NOW) is None

    # Once now >= retry_after, the ticket becomes eligible again.
    later = NOW + timedelta(minutes=30)
    picked = dev_loop.select_next_ticket(tmp_path, {"tickets": ledger_tickets}, now=later)
    assert picked is not None
    assert picked[0]["id"] == "t-retry-future"


# ---------------------------------------------------------------------------
# 2. Forbidden zone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "gate_review.py",
        "domain/gate_review.py",
        "src/healthvideo/domain/gate_review.py",
        "approver_pin.py",
        "review-pin.yaml",
        "medical-approval.yaml",
        "video-approval.yaml",
        "auto_publish.py",
        "publish_helper.py",
        "channel_connections.py",
        "youtube_sync.py",
        "tiktok_browser.py",
        "src/healthvideo/storage/files.py",
        "storage/legacy.py",
        "src/healthvideo/domain/invalidation.py",
        "src/healthvideo/domain/project_v2.py",
        "src/healthvideo/domain/state_graph.py",
        "profiles/doctor-feedback.yaml",
        "profiles/factory-standards.yaml",
        "profiles/factory-playbook.yaml",
        ".env",
        ".env.local",
        "install/install.ps1",
        "src/healthvideo/workflows/dev_loop.py",
        "/etc/passwd",
        r"C:\Windows\System32\drivers\etc\hosts",
        "../outside.py",
        "src/../../secret.py",
    ],
)
def test_is_forbidden_path_blocks_all_sensitive_zones(path: str) -> None:
    assert dev_loop.is_forbidden_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "src/healthvideo/workflows/shorts_plan.py",
        "src/healthvideo/workflows/incidents.py",
        "src/healthvideo/workflows/repair_service.py",
        "tests/workflows/test_shorts_plan.py",
        "src/healthvideo/render/clipping.py",
    ],
)
def test_is_forbidden_path_allows_normal_code_and_test_paths(path: str) -> None:
    assert dev_loop.is_forbidden_path(path) is False


def test_find_forbidden_paths_normalizes_deduplicates_and_sorts() -> None:
    found = dev_loop.find_forbidden_paths(
        [
            r".\src\healthvideo\workflows\shorts_plan.py",
            r".\storage\legacy.py",
            "storage/legacy.py",
            "gate_review.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    assert found == ["gate_review.py", "storage/legacy.py"]


def test_run_once_diag_files_forbidden_marks_needs_lead_without_worktree_or_codex(
    tmp_path: Path,
) -> None:
    ticket_path, _, _ = _seed_ticket(
        tmp_path,
        files=["src/healthvideo/workflows/gate_review.py"],
    )
    git = FakeGitRecorder()
    codex_calls: list[list[str]] = []

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        codex_calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex)
    assert outcome.action == "needs_lead"
    assert git.calls == []
    assert codex_calls == []
    assert read_yaml(ticket_path)["status"] == "open"

    ledger = dev_loop.load_ledger(tmp_path)
    entry = ledger["tickets"]["men-gan-aabbccddeeff"]
    assert entry["status"] == "needs_lead"
    assert entry["notified_statuses"] == ["needs_lead"]

    notices = [m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]
    assert len(notices) == 1

    # Duplicate notice / second run is skipped cleanly.
    dev_loop._post_notice_once(
        tmp_path,
        entry,
        slug="men-gan",
        status="needs_lead",
        text="duplicate",
        context={"slug": "men-gan", "revision": "001"},
    )
    assert dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex).action == "idle"
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


def test_run_once_diff_forbidden_marks_needs_lead_and_keeps_worktree(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "src/healthvideo/approver_pin.py",
        ]
    )

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "edited files", "")

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex)
    assert outcome.action == "needs_lead"
    assert "vùng cấm" in outcome.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())
    assert (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


# ---------------------------------------------------------------------------
# 3. Diff out-of-scope
# ---------------------------------------------------------------------------


def test_run_once_diff_out_of_scope_marks_needs_lead_and_keeps_worktree(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "src/healthvideo/workflows/draft.py",
        ]
    )

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "done", "")

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex)
    assert outcome.action == "needs_lead"
    assert "ngoài phạm vi" in outcome.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())
    assert (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


def test_run_once_allows_diag_files_tests_and_ignores_report_auto(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    changed = [
        "src/healthvideo/workflows/shorts_plan.py",
        "tests/workflows/test_foo.py",
        "report-auto.md",
    ]
    assert dev_loop.check_diff_scope(changed, ["src/healthvideo/workflows/shorts_plan.py"]) == ([], [])

    git = FakeGitRecorder(worktree_changed=changed)

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=codex,
        verify_fn=lambda root, wt, files: (True, "passed"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "restarted"),
    )
    assert outcome.action == "merged_and_closed"

    add_calls = [argv for argv in git.git_argvs() if argv[:3] == ["git", "add", "--"]]
    assert add_calls[0] == [
        "git",
        "add",
        "--",
        "src/healthvideo/workflows/shorts_plan.py",
        "tests/workflows/test_foo.py",
    ]
    assert all("report-auto.md" not in argv for argv in add_calls)


# ---------------------------------------------------------------------------
# 4. Verification failure -> 1 retry -> failure & persistence
# ---------------------------------------------------------------------------


def test_verification_failure_retries_once_persists_failures_and_escalates_on_second_run(
    tmp_path: Path,
) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder()
    briefs: list[str] = []

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        prompt = kwargs.get("input") or (argv[argv.index("-p") + 1] if "-p" in argv else "")
        briefs.append(prompt)
        return subprocess.CompletedProcess(argv, 0, "patched", "")

    verify_err = "FAILED tests/workflows/test_shorts_plan.py::test_cap - AssertionError: 195 > 180"
    verify_calls = 0

    def fail_verify(root: Path, wt: Path, files: list[str]) -> tuple[bool, str]:
        nonlocal verify_calls
        verify_calls += 1
        return False, f"{verify_err} (round {verify_calls})"

    # Turn 1: round 1 fails -> round 2 invoked with full error -> round 2 fails -> failures == 1
    out1 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=codex,
        verify_fn=fail_verify,
    )
    assert out1.action == "failed"
    assert len(briefs) == 2
    assert f"{verify_err} (round 1)" in briefs[1]

    wt_path = tmp_path / ".worktrees/auto-aaaaaaaaaaaa"
    assert wt_path.exists()
    remove_after_add = [
        idx
        for idx, argv in enumerate(git.git_argvs())
        if argv[:3] == ["git", "worktree", "remove"]
    ]
    add_indices = [
        idx
        for idx, argv in enumerate(git.git_argvs())
        if argv[:3] == ["git", "worktree", "add"]
    ]
    assert len(add_indices) == 1
    assert all(r < add_indices[0] for r in remove_after_add)

    ledger1 = dev_loop.load_ledger(tmp_path)
    assert ledger1["tickets"]["men-gan-aabbccddeeff"]["failures"] == 1
    assert ledger1["tickets"]["men-gan-aabbccddeeff"]["status"] == "failed"
    assert ledger1["tickets"]["men-gan-aabbccddeeff"]["notified_statuses"] == ["failed"]
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1

    # Turn 2: fails 2 rounds again -> failures == 2, status == needs_lead, notice posted once
    out2 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(hours=1),
        runner=git,
        codex_runner=codex,
        verify_fn=fail_verify,
    )
    assert out2.action == "needs_lead"
    ledger2 = dev_loop.load_ledger(tmp_path)
    assert ledger2["tickets"]["men-gan-aabbccddeeff"]["failures"] == 2
    assert ledger2["tickets"]["men-gan-aabbccddeeff"]["status"] == "needs_lead"
    assert ledger2["tickets"]["men-gan-aabbccddeeff"]["notified_statuses"] == ["failed", "needs_lead"]
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 2

    # Turn 3: skipped as idle without calling codex again
    calls_before = len(briefs)
    out3 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(hours=2),
        runner=git,
        codex_runner=codex,
        verify_fn=fail_verify,
    )
    assert out3.action == "idle"
    assert len(briefs) == calls_before


def test_verification_recovery_on_second_round_merges_cleanly(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder()
    briefs: list[str] = []

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        prompt = kwargs.get("input") or (argv[argv.index("-p") + 1] if "-p" in argv else "")
        briefs.append(prompt)
        return subprocess.CompletedProcess(argv, 0, "fixed", "")

    rounds = 0

    def verify_then_pass(root: Path, wt: Path, files: list[str]) -> tuple[bool, str]:
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            return False, "ruff: F401 unused import"
        return True, "all green"

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=codex,
        verify_fn=verify_then_pass,
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert outcome.action == "merged_and_closed"
    assert rounds == 2
    assert len(briefs) == 2
    assert "ruff: F401 unused import" in briefs[1]


# ---------------------------------------------------------------------------
# 5. Codex quota exhaustion & configurable command
# ---------------------------------------------------------------------------


def test_resolve_codex_argv_default_model_and_cmd_overrides() -> None:
    assert dev_loop.resolve_codex_argv({}) == [
        "codex",
        "exec",
        "-m",
        "gpt-6.2-sol",
        "--dangerously-bypass-approvals-and-sandbox",
        "-",
    ]
    assert dev_loop.resolve_codex_argv({"HEALTHVIDEO_DEV_LOOP_CODEX_MODEL": "gpt-6.2-mini"}) == [
        "codex",
        "exec",
        "-m",
        "gpt-6.2-mini",
        "--dangerously-bypass-approvals-and-sandbox",
        "-",
    ]
    assert dev_loop.resolve_codex_argv(
        {"HEALTHVIDEO_DEV_LOOP_CODEX_CMD": 'codex exec -m custom-sol --full-auto "-"'}
    ) == ["codex", "exec", "-m", "custom-sol", "--full-auto", "-"]
    assert dev_loop.resolve_codex_argv(
        {"HEALTHVIDEO_DEV_LOOP_CODEX_CMD": json.dumps(["my-codex", "--model", "x", "-"])}
    ) == ["my-codex", "--model", "x", "-"]


@pytest.mark.parametrize(
    "quota_msg",
    [
        "You've hit your usage limit · resets 5pm",
        "Error: usage limit reached for this account",
    ],
)
def test_run_once_codex_quota_sets_retry_after_without_incrementing_failures(
    tmp_path: Path,
    quota_msg: str,
) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder()

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", quota_msg)

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex)
    assert outcome.action == "retry_after"
    assert outcome.log_path is not None
    assert outcome.log_path.is_file()
    assert outcome.log_path.parent == tmp_path / "topics/logs/dev-loop"
    assert outcome.log_path.name.startswith("men-gan-aabbccddeeff-")
    assert quota_msg in outcome.log_path.read_text(encoding="utf-8")

    ledger = dev_loop.load_ledger(tmp_path)
    entry = ledger["tickets"]["men-gan-aabbccddeeff"]
    assert entry["status"] == "retry_after"
    assert entry["failures"] == 0
    retry_dt = datetime.fromisoformat(entry["retry_after"])
    assert retry_dt > NOW

    assert not (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()
    assert any(argv[:3] == ["git", "worktree", "remove"] for argv in git.git_argvs())


# ---------------------------------------------------------------------------
# 6. Dirty main checkout
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scenario", ["fallback", "both_quota", "resting", "timeout", "no_change"])
def test_run_once_agy_quota_fallback(tmp_path: Path, scenario: str) -> None:
    write_yaml_atomic(dev_loop.config_path(tmp_path), {"executors": ["codex", "agy"]})
    source = "src/healthvideo/workflows/shorts_plan.py"
    _seed_ticket(tmp_path, files=[source])
    ticket_id = "men-gan-aabbccddeeff"
    retry_at = (NOW + dev_loop.DEFAULT_QUOTA_REST).isoformat(timespec="seconds")
    if scenario == "resting":
        dev_loop.save_ledger(tmp_path, {"tickets": {ticket_id: {
            "status": "retry_after", "retry_after": retry_at,
        }}})
    git = FakeGitRecorder()
    calls = []
    received = {}

    def codex(argv, **kwargs):
        calls.append("codex")
        received.update(kwargs)
        assert scenario != "resting"
        return subprocess.CompletedProcess(argv, 1, "", "You've hit your usage limit")

    def agy(argv, **kwargs):
        calls.append("agy")
        worktree = tmp_path / ".worktrees/auto-aaaaaaaaaaaa"
        assert kwargs["cwd"] == worktree
        assert kwargs["timeout"] == 42
        assert kwargs["creationflags"] == dev_loop._no_window_flags()
        assert argv[argv.index("--model") + 1] == "gemini-pro-orchestrator"
        brief = argv[argv.index("-p") + 1]
        assert brief == received.get("input", brief)
        assert ticket_id in brief
        waiting = dev_loop.load_ledger(tmp_path)["tickets"][ticket_id]
        assert waiting["status"] == "retry_after"
        assert waiting["retry_after"] == retry_at
        if scenario == "both_quota":
            return subprocess.CompletedProcess(argv, 1, "", "RESOURCE_EXHAUSTED")
        if scenario == "timeout":
            raise subprocess.TimeoutExpired(argv, 42)
        if scenario == "no_change":
            git.worktree_changed = []
        else:
            # An edit outside the brief must reach the same diff scope check.
            git.worktree_changed = ["src/healthvideo/workflows/unrelated.py"]
        return subprocess.CompletedProcess(argv, 0, "agy output", "")

    result = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex,
                               agy_runner=agy, codex_timeout_s=42)
    assert calls == (["agy"] if scenario == "resting" else ["codex", "agy"])
    entry = dev_loop.load_ledger(tmp_path)["tickets"][ticket_id]
    assert entry["executor"] == "agy"
    log = result.log_path.read_text(encoding="utf-8")
    assert "executor: agy" in log
    if scenario != "resting":
        assert "You've hit your usage limit" in log
    if scenario in {"fallback", "resting"}:
        assert result.action == "needs_lead"
        assert "unrelated.py" in result.reason
    else:
        assert result.action == entry["status"] == "retry_after"
        assert entry["retry_after"] == retry_at
        assert entry["failures"] == 0
        assert dev_loop.select_next_ticket(tmp_path, dev_loop.load_ledger(tmp_path), now=NOW) is None


@pytest.mark.parametrize(
    ("branch", "dirty_status"),
    [
        ("feat/other", ""),
        ("master", " M src/healthvideo/workflows/draft.py\n"),
    ],
)
def test_run_once_dirty_or_non_master_main_checkout_marks_needs_lead(
    tmp_path: Path,
    branch: str,
    dirty_status: str,
) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(branch=branch, dirty_main_status=dirty_status)
    codex_called = False

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal codex_called
        codex_called = True
        return subprocess.CompletedProcess(argv, 0, "", "")

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git, codex_runner=codex)
    assert outcome.action == "needs_lead"
    assert not codex_called
    assert not any(argv[:3] == ["git", "worktree", "add"] for argv in git.git_argvs())
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


# ---------------------------------------------------------------------------
# 7. Squash merge, docs/progress.yaml, no push, video junction verification
# ---------------------------------------------------------------------------


def test_run_once_squash_merges_updates_progress_yaml_never_pushes_and_cleans_up(
    tmp_path: Path,
) -> None:
    write_yaml_atomic(
        tmp_path / "docs/progress.yaml",
        {
            "version": 1,
            "updated": "2026-12-04",
            "phases": [
                {
                    "id": "3D",
                    "title": "3D pipeline",
                    "tasks": [{"id": "3D.19", "title": "Shorts plan", "status": "done"}],
                }
            ],
        },
    )
    _seed_ticket(
        tmp_path,
        code="shorts.duration",
        cause="Beat-split 3D vuot nguong 180s.",
        files=["src/healthvideo/workflows/shorts_plan.py"],
    )
    git = FakeGitRecorder(
        worktree_changed=["src/healthvideo/workflows/shorts_plan.py"],
        commit_sha=VALID_SHA,
    )

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert outcome.action == "merged_and_closed"
    assert outcome.commit == VALID_SHA

    argvs = git.git_argvs()
    assert not any(argv[:2] == ["git", "push"] for argv in argvs)
    add_calls = [argv for argv in argvs if argv[:2] == ["git", "add"]]
    assert all("-A" not in argv and "." not in argv for argv in add_calls)
    assert ["git", "add", "--", "src/healthvideo/workflows/shorts_plan.py"] in add_calls
    assert ["git", "add", "--", "docs/progress.yaml"] in add_calls

    assert ["git", "merge", "--squash", "auto/aaaaaaaaaaaa"] in argvs
    fix_commits = [
        argv for argv in argvs
        if argv[:3] == ["git", "commit", "-m"] and argv[3].startswith("fix(auto): shorts.duration (men-gan-aabbccddeeff)")
    ]
    assert len(fix_commits) == 2  # once in worktree, once on master
    assert "Cause: Beat-split 3D vuot nguong 180s." in fix_commits[1][5]
    assert ["git", "commit", "-m", "chore: progress"] in argvs
    assert ["git", "branch", "-D", "auto/aaaaaaaaaaaa"] in argvs
    assert not (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()

    progress = read_yaml(tmp_path / "docs/progress.yaml")
    assert progress["phases"][0]["id"] == "3D"
    assert progress["phases"][0]["tasks"][0]["id"] == "3D.19"
    auto_phase = next(p for p in progress["phases"] if p["id"] == "AUTO")
    auto_task = next(t for t in auto_phase["tasks"] if t["id"] == "AUTO-aaaaaaaaaaaa")
    assert auto_task["status"] == "done"
    assert auto_task["owner"] == "codex (auto)"
    assert VALID_SHA in auto_task["note"]


def test_verify_worktree_video_changes_run_sequentially_with_rmdir_junction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "video/node_modules").mkdir(parents=True)
    (tmp_path / "video/package.json").write_text('{"name":"video"}', encoding="utf-8")
    worktree = tmp_path / ".worktrees/auto-test"
    (worktree / "video").mkdir(parents=True)

    monkeypatch.setattr(dev_loop, "resolve_pnpm_argv", lambda args: ["pnpm", *args])
    monkeypatch.setattr(
        shutil,
        "rmtree",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("shutil.rmtree must not be used")),
    )

    executed: list[list[str]] = []
    in_flight = 0

    def seq_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal in_flight
        assert in_flight == 0, "verify_worktree commands must run sequentially"
        in_flight += 1
        try:
            executed.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "ok", "")
        finally:
            in_flight -= 1

    ok, _log = dev_loop.verify_worktree(
        tmp_path,
        worktree,
        ["video/src/foo.tsx"],
        runner=seq_runner,
    )
    assert ok is True

    # Identify exact step ordering: pytest -> ruff -> mklink/symlink -> pnpm test -> pnpm typecheck -> rmdir
    step_labels: list[str] = []
    for argv in executed:
        if argv[1:3] == ["-m", "pytest"] or (len(argv) > 1 and Path(argv[1]).name == dev_loop.PYTEST_HELPER_NAME):
            step_labels.append("pytest")
        elif argv[1:3] == ["-m", "ruff"]:
            step_labels.append("ruff")
        elif "mklink" in argv:
            step_labels.append("mklink")
        elif argv[0] == "pnpm" and argv[-1] == "test":
            step_labels.append("pnpm_test")
        elif argv[0] == "pnpm" and argv[-1] == "typecheck":
            step_labels.append("pnpm_typecheck")
        elif "rmdir" in argv:
            step_labels.append("rmdir")

    assert step_labels == ["pytest", "ruff", "mklink", "pnpm_test", "pnpm_typecheck", "rmdir"]


# ---------------------------------------------------------------------------
# 8. Busy factory -> merged_pending_restart -> restart & close ticket
# ---------------------------------------------------------------------------


def test_busy_factory_defers_restart_protects_other_tickets_and_closes_when_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket1_path, _, _ = _seed_ticket(
        tmp_path,
        ticket_id="men-gan-first0000001",
        slug="men-gan",
        opened_at="2026-12-05T07:00:00+00:00",
        incident_key="1" * 64,
    )
    ticket2_path, _, _ = _seed_ticket(
        tmp_path,
        ticket_id="gao-lut-second000001",
        slug="gao-lut",
        opened_at="2026-12-05T08:00:00+00:00",
        incident_key="2" * 64,
    )
    git = FakeGitRecorder(commit_sha=VALID_SHA)
    codex_count = 0
    restart_calls: list[Path] = []

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal codex_count
        codex_count += 1
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    def restart(root: Path) -> tuple[bool, str]:
        restart_calls.append(root)
        return True, "restarted cleanly"

    # Turn 1: merges cleanly, factory is busy -> merged_pending_restart, ticket stays open
    out1 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=codex,
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (False, "render running"),
        restart_fn=restart,
    )
    assert out1.action == "merged_pending_restart"
    assert out1.commit == VALID_SHA
    assert codex_count == 1
    assert restart_calls == []
    assert read_yaml(ticket1_path)["status"] == "open"
    ledger1 = dev_loop.load_ledger(tmp_path)
    assert ledger1["pending_restart"]["ticket_id"] == "men-gan-first0000001"
    assert ledger1["pending_restart"]["commit"] == VALID_SHA

    # Turn 2: still busy while another open ticket exists -> waiting_idle, does NOT touch ticket2
    out2 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(minutes=10),
        runner=git,
        codex_runner=codex,
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (False, "render still running"),
        restart_fn=restart,
    )
    assert out2.action == "waiting_idle"
    assert codex_count == 1
    assert restart_calls == []
    assert read_yaml(ticket2_path)["status"] == "open"
    assert "gao-lut-second000001" not in dev_loop.load_ledger(tmp_path)["tickets"]

    # Turn 3: now idle -> restarts factory, closes ticket1 with commit SHA, clears pending_restart
    closed_calls: list[tuple[str, str | None]] = []
    real_close = incidents.close_ticket

    def spy_close(root: Path, ticket_id: str, **kwargs: Any) -> None:
        closed_calls.append((ticket_id, kwargs.get("commit")))
        real_close(root, ticket_id, **kwargs)

    monkeypatch.setattr(incidents, "close_ticket", spy_close)
    out3 = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(minutes=20),
        runner=git,
        codex_runner=codex,
        idle_fn=lambda root: (True, None),
        restart_fn=restart,
    )
    assert out3.action == "restarted_and_closed"
    assert len(restart_calls) == 1
    assert closed_calls == [("men-gan-first0000001", VALID_SHA)]
    closed_ticket1 = read_yaml(ticket1_path)
    assert closed_ticket1["status"] == "fixed"
    assert closed_ticket1["fixed_by"] == VALID_SHA

    ledger3 = dev_loop.load_ledger(tmp_path)
    assert ledger3["pending_restart"] is None
    assert ledger3["tickets"]["men-gan-first0000001"]["status"] == "done"
    assert ledger3["tickets"]["men-gan-first0000001"]["notified_statuses"] == ["done"]
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


def test_restart_factory_reuses_hooks_http_and_fallback_start_background(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    running_state = {"running": True}

    monkeypatch.setattr(
        factory,
        "running_pid",
        lambda root: 4321 if running_state["running"] else None,
    )

    def fake_stop(root: Path) -> int:
        events.append("factory.stop_background")
        running_state["running"] = False
        return 4321

    def fake_start(root: Path) -> int:
        events.append("factory.start_background")
        running_state["running"] = True
        return 9876

    monkeypatch.setattr(factory, "stop_background", fake_stop)
    monkeypatch.setattr(factory, "start_background", fake_start)
    monkeypatch.setattr(
        repair_service,
        "_mark_factory_restarting",
        lambda root, **kw: events.append("repair._mark_factory_restarting"),
    )
    monkeypatch.setattr(
        repair_service,
        "_clear_factory_restarting",
        lambda root: events.append("repair._clear_factory_restarting"),
    )
    monkeypatch.setattr(
        repair_service,
        "stop_background",
        lambda root: events.append("repair.stop_background"),
    )
    monkeypatch.setattr(
        repair_service,
        "ensure_background",
        lambda root: events.append("repair.ensure_background"),
    )

    # Path A: HTTP restart succeeds
    token_file = tmp_path / app_update.TOKEN_FILE
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("secret-token", encoding="utf-8")
    monkeypatch.setattr(
        dashboard,
        "read_server_state",
        lambda root: {"port": 8765, "pid": None, "process_token": None},
    )

    def fake_http_restart(root: Path, port: int, **kw: Any) -> tuple[bool, str]:
        events.append(f"app_update._restart_factory_via_http:{port}")
        running_state["running"] = True
        return True, "ok"

    monkeypatch.setattr(app_update, "_restart_factory_via_http", fake_http_restart)
    ok_http, detail_http = dev_loop.restart_factory(tmp_path, sleep=lambda _: None)
    assert ok_http is True
    assert "app_update HTTP restart" in detail_http
    assert events == [
        "repair._mark_factory_restarting",
        "factory.stop_background",
        "repair.stop_background",
        "app_update._restart_factory_via_http:8765",
        "repair.ensure_background",
        "repair._clear_factory_restarting",
    ]

    # Path B: HTTP restart fails -> falls back to factory.start_background
    events.clear()
    running_state["running"] = True
    monkeypatch.setattr(
        app_update,
        "_restart_factory_via_http",
        lambda root, port, **kw: (False, "HTTP 503"),
    )
    ok_fb, detail_fb = dev_loop.restart_factory(tmp_path, sleep=lambda _: None)
    assert ok_fb is True
    assert "9876" in detail_fb
    assert "factory.start_background" in events
    assert "repair._clear_factory_restarting" in events


def test_is_factory_idle_detects_agent_markers_and_busy_processes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.setattr(app_update, "update_pending", lambda root: False)
    monkeypatch.setattr(repair_service, "_maintenance_or_restarting", lambda root: False)
    monkeypatch.setattr(repair_service, "_active", lambda root: False)
    monkeypatch.setattr(dashboard, "_active_work_blocker", lambda root: None)

    assert dev_loop.is_factory_idle(tmp_path, process_lister=lambda: ["python.exe"]) == (True, None)

    live_meta = json.dumps({"pid": os.getpid(), "process_token": process_token(os.getpid())})
    marker_content = f"draft\n1\n{live_meta}\n"

    # 1) Live .agent-running under projects/
    proj_marker = tmp_path / "projects/men-gan/.agent-running"
    proj_marker.parent.mkdir(parents=True)
    proj_marker.write_text(marker_content, encoding="utf-8")
    idle, reason = dev_loop.is_factory_idle(tmp_path, process_lister=list)
    assert idle is False
    assert reason and "men-gan" in reason
    proj_marker.unlink()

    # 2) Live .agent-running under topics/logs/
    log_marker = tmp_path / "topics/logs/gao-lut/.agent-running"
    log_marker.parent.mkdir(parents=True)
    log_marker.write_text(marker_content, encoding="utf-8")
    idle, reason = dev_loop.is_factory_idle(tmp_path, process_lister=list)
    assert idle is False
    assert reason and "gao-lut" in reason
    log_marker.unlink()

    # 3) Busy process tokens in process_lister
    for proc_name in ("blender.exe", "remotion-cli", "flux-generate.exe"):
        idle, reason = dev_loop.is_factory_idle(tmp_path, process_lister=lambda p=proc_name: [p])
        assert idle is False
        assert reason and proc_name in reason


# ---------------------------------------------------------------------------
# 9. Concurrency lock & paused.yaml
# ---------------------------------------------------------------------------


def test_dev_loop_lock_blocks_concurrent_lock_and_run_once(tmp_path: Path) -> None:
    with dev_loop.DevLoopLock(tmp_path):
        with pytest.raises(dev_loop.DevLoopAlreadyRunning), dev_loop.DevLoopLock(tmp_path):
            pass
        with pytest.raises(dev_loop.DevLoopAlreadyRunning):
            dev_loop.run_once(tmp_path)


def test_run_once_respects_paused_yaml_without_touching_tickets_or_git(tmp_path: Path) -> None:
    _seed_ticket(tmp_path)
    write_yaml_atomic(dev_loop.paused_path(tmp_path), {"paused_at": NOW.isoformat()})
    git = FakeGitRecorder()

    outcome = dev_loop.run_once(tmp_path, now=lambda: NOW, runner=git)
    assert outcome.action == "paused"
    assert git.calls == []


# ---------------------------------------------------------------------------
# 10. Task Scheduler command builder & CLI (dev-loop)
# ---------------------------------------------------------------------------


def test_schedule_argv_builders_and_wrappers(tmp_path: Path) -> None:
    venv_pythonw = tmp_path / ".venv/Scripts/pythonw.exe"
    venv_pythonw.parent.mkdir(parents=True)
    venv_pythonw.write_bytes(b"")
    (tmp_path / ".venv/Scripts/python.exe").write_bytes(b"")

    install_argv = dev_loop.build_install_schedule_argv(tmp_path)
    assert install_argv[:4] == ["schtasks", "/Create", "/TN", dev_loop.DEFAULT_TASK_NAME]
    assert "/TR" in install_argv
    tr_cmd = install_argv[install_argv.index("/TR") + 1]
    assert "pythonw.exe" in tr_cmd
    assert "healthvideo.workflows.dev_loop" in tr_cmd
    assert "--once" in tr_cmd
    assert "--root" in tr_cmd
    assert str(tmp_path.resolve()) in tr_cmd
    assert install_argv[-5:] == ["/SC", "MINUTE", "/MO", "60", "/F"]

    uninstall_argv = dev_loop.build_uninstall_schedule_argv()
    assert uninstall_argv == ["schtasks", "/Delete", "/TN", dev_loop.DEFAULT_TASK_NAME, "/F"]

    seen: list[list[str]] = []
    captured_xml: list[str] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        if argv[1] == "/Create" and "/XML" in argv:
            xml_file = Path(argv[argv.index("/XML") + 1])
            captured_xml.append(xml_file.read_text(encoding="utf-16"))
            return subprocess.CompletedProcess(argv, 0, "SUCCESS", "")
        if argv[1] == "/Query" and "/XML" in argv:
            return subprocess.CompletedProcess(argv, 0, captured_xml[-1], "")
        return subprocess.CompletedProcess(argv, 0, "SUCCESS", "")

    inst_res = dev_loop.install_schedule(tmp_path, python_exe=venv_pythonw, runner=fake_run)
    uninst_res = dev_loop.uninstall_schedule(runner=fake_run)
    assert inst_res["ok"] is True
    assert inst_res["verified"] is True
    assert uninst_res["ok"] is True
    assert seen[0][0] == "schtasks" and seen[0][1] == "/Create" and "/XML" in seen[0]
    assert seen[1][0] == "schtasks" and seen[1][1] == "/Query" and "/XML" in seen[1]
    assert seen[2][0] == "schtasks" and seen[2][1] == "/Delete"


def test_cli_dev_loop_commands_and_invalid_flag_combinations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = CliRunner()

    res_status = cli.invoke(app, ["dev-loop", "--status", "--root", str(tmp_path)])
    assert res_status.exit_code == 0, res_status.stdout
    assert "Dev-loop:" in res_status.stdout

    monkeypatch.setattr(
        dev_loop,
        "run_once",
        lambda root: dev_loop.DevLoopOutcome(
            action="idle",
            reason="Khong co phieu",
        ),
    )
    res_once = cli.invoke(app, ["dev-loop", "--once", "--root", str(tmp_path)])
    assert res_once.exit_code == 0, res_once.stdout
    assert "idle:" in res_once.stdout

    monkeypatch.setattr(
        dev_loop,
        "install_schedule",
        lambda root: {
            "ok": True,
            "task_name": dev_loop.DEFAULT_TASK_NAME,
            "stdout": "Created task",
            "stderr": "",
            "returncode": 0,
        },
    )
    res_inst = cli.invoke(app, ["dev-loop", "--install-schedule", "--root", str(tmp_path)])
    assert res_inst.exit_code == 0, res_inst.stdout
    assert "Created task" in res_inst.stdout

    monkeypatch.setattr(
        dev_loop,
        "uninstall_schedule",
        lambda: {
            "ok": True,
            "task_name": dev_loop.DEFAULT_TASK_NAME,
            "stdout": "Deleted task",
            "stderr": "",
            "returncode": 0,
        },
    )
    res_uninst = cli.invoke(app, ["dev-loop", "--uninstall-schedule"])
    assert res_uninst.exit_code == 0, res_uninst.stdout
    assert "Deleted task" in res_uninst.stdout

    # Invalid flag combinations: 0 flags or >1 flags
    for bad_args in (
        ["dev-loop"],
        ["dev-loop", "--once", "--status"],
        ["dev-loop", "--install-schedule", "--uninstall-schedule"],
    ):
        bad_res = cli.invoke(app, bad_args)
        assert bad_res.exit_code != 0


# ---------------------------------------------------------------------------
# 11. Fix-1 safeguards: test integrity, flaky rerun, rebase/rollback, manual worktrees
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "tests/workflows/test_gate_review.py",
        "tests/workflows/test_gate_review_extra.py",
        "tests/workflows/test_auto_publish.py",
        "tests/workflows/test_package.py",
        "tests/e2e/test_long_form_package.py",
        "tests/workflows/test_dev_loop.py",
        "tests/storage/test_files.py",
        "tests/storage/new_test.py",
    ],
)
def test_is_forbidden_path_blocks_tests_for_forbidden_modules(path: str) -> None:
    assert dev_loop.is_forbidden_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_preview_cli.py",
        "tests/workflows/test_shorts_plan.py",
        "tests/workflows/test_incidents.py",
        "tests/workflows/test_repair_service.py",
    ],
)
def test_is_forbidden_path_allows_normal_test_paths(path: str) -> None:
    assert dev_loop.is_forbidden_path(path) is False


def test_run_once_blocks_forbidden_test_file_in_diff(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_gate_review.py",
        ]
    )

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
    )
    assert outcome.action == "needs_lead"
    assert "vùng cấm" in outcome.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())


def test_run_once_blocks_deleted_or_renamed_tests_as_needs_lead(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(
        deleted_renamed_tests=["tests/workflows/test_shorts_plan.py"],
    )

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
    )
    assert outcome.action == "needs_lead"
    assert "xóa hoặc đổi tên tệp test" in outcome.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())
    assert (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()


def test_run_once_blocks_decreased_collected_test_count_as_needs_lead(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(master_test_count=200, worktree_test_count=198)

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
    )
    assert outcome.action == "needs_lead"
    assert "giảm so với master" in outcome.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git.git_argvs())
    assert (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()


def test_build_pytest_argv_prefers_temp_helper_and_falls_back(tmp_path: Path) -> None:
    helper = tmp_path / dev_loop.PYTEST_HELPER_NAME
    helper.write_text("# helper\n", encoding="utf-8")

    with_helper = dev_loop.build_pytest_argv(tmp_path, ["-q"], temp_dir=tmp_path)
    assert with_helper[1:] == [str(helper), "-q"]

    without_helper = dev_loop.build_pytest_argv(
        tmp_path,
        ["--collect-only", "-q"],
        temp_dir=tmp_path / "missing-dir",
    )
    assert without_helper[1:] == ["-m", "pytest", "--collect-only", "-q"]


def test_flaky_test_passes_on_rerun_without_codex_retry_and_logs_flaky(tmp_path: Path) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    flaky_node = (
        "tests/workflows/test_parallel_company.py::"
        "test_submit_script_draft_then_parallel_storyboard_and_voice_prep_before_critic[True]"
    )
    base_git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    codex_calls = 0
    pytest_calls: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "-m" in argv and "pytest" in argv and "--collect-only" not in argv:
            pytest_calls.append(list(argv))
            if len(pytest_calls) == 1:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    f"FAILED {flaky_node} - AssertionError: assert 1 == 2\n1 failed, 10 passed\n",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "1 passed\n", "")
        if len(argv) > 1 and Path(argv[1]).name == dev_loop.PYTEST_HELPER_NAME and "--collect-only" not in argv:
            pytest_calls.append(list(argv))
            if len(pytest_calls) == 1:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    f"FAILED {flaky_node} - AssertionError: assert 1 == 2\n1 failed, 10 passed\n",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "1 passed\n", "")
        if argv[1:3] == ["-m", "ruff"]:
            return subprocess.CompletedProcess(argv, 0, "All checks passed!\n", "")
        return base_git(argv, **kwargs)

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal codex_calls
        codex_calls += 1
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=runner,
        codex_runner=codex,
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert outcome.action == "merged_and_closed"
    assert codex_calls == 1
    assert len(pytest_calls) == 2
    assert flaky_node in pytest_calls[1]

    ledger = dev_loop.load_ledger(tmp_path)
    assert ledger["tickets"]["men-gan-aabbccddeeff"]["flaky_tests"] == [flaky_node]
    assert outcome.log_path is not None
    assert flaky_node in outcome.log_path.read_text(encoding="utf-8")


def test_flaky_plus_real_failure_passes_only_persistent_failure_to_codex_retry(
    tmp_path: Path,
) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    flaky_node = "tests/workflows/test_parallel_company.py::test_flaky_case"
    real_node = "tests/workflows/test_shorts_plan.py::test_real_bug"
    base_git = FakeGitRecorder(
        worktree_changed=[
            "src/healthvideo/workflows/shorts_plan.py",
            "tests/workflows/test_shorts_plan.py",
        ]
    )
    briefs: list[str] = []
    pytest_calls: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        is_pytest = (
            (argv[1:3] == ["-m", "pytest"] or (len(argv) > 1 and Path(argv[1]).name == dev_loop.PYTEST_HELPER_NAME))
            and "--collect-only" not in argv
        )
        if is_pytest:
            pytest_calls.append(list(argv))
            call_no = len(pytest_calls)
            if call_no == 1:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    f"FAILED {flaky_node} - flaky\nFAILED {real_node} - real\n2 failed\n",
                    "",
                )
            if call_no == 2:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    f"FAILED {real_node} - real\n1 failed, 1 passed\n",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "10 passed\n", "")
        if argv[1:3] == ["-m", "ruff"]:
            return subprocess.CompletedProcess(argv, 0, "All checks passed!\n", "")
        return base_git(argv, **kwargs)

    def codex(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        prompt = kwargs.get("input") or (argv[argv.index("-p") + 1] if "-p" in argv else "")
        briefs.append(prompt)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=runner,
        codex_runner=codex,
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert outcome.action == "merged_and_closed"
    assert len(briefs) == 2
    assert real_node in briefs[1]
    assert flaky_node not in briefs[1]
    ledger = dev_loop.load_ledger(tmp_path)
    assert ledger["tickets"]["men-gan-aabbccddeeff"]["flaky_tests"] == [flaky_node]


def test_rebase_onto_advanced_master_success_and_conflict_abort(tmp_path: Path) -> None:
    # Case A: master advanced -> rebase succeeds -> re-verify runs -> merge succeeds
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git_ok = FakeGitRecorder(master_advanced=True)
    verify_calls = 0

    def verify_ok(root: Path, wt: Path, files: list[str]) -> tuple[bool, str]:
        nonlocal verify_calls
        verify_calls += 1
        return True, "ok"

    out_ok = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git_ok,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=verify_ok,
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert out_ok.action == "merged_and_closed"
    assert verify_calls == 2
    assert ["git", "rebase", "master"] in git_ok.git_argvs()
    assert ["git", "merge", "--squash", "auto/aaaaaaaaaaaa"] in git_ok.git_argvs()

    # Case B: rebase conflicts -> git rebase --abort -> needs_lead, worktree kept
    root2 = tmp_path / "case_b"
    root2.mkdir()
    _seed_ticket(root2, files=["src/healthvideo/workflows/shorts_plan.py"])
    git_conflict = FakeGitRecorder(master_advanced=True, rebase_fails=True)

    out_conflict = dev_loop.run_once(
        root2,
        now=lambda: NOW,
        runner=git_conflict,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
    )
    assert out_conflict.action == "needs_lead"
    assert "Rebase theo master xung đột" in out_conflict.reason
    assert ["git", "rebase", "--abort"] in git_conflict.git_argvs()
    assert not any(argv[:2] == ["git", "merge"] for argv in git_conflict.git_argvs())
    assert (root2 / ".worktrees/auto-aaaaaaaaaaaa").exists()


@pytest.mark.parametrize(
    "fail_kw",
    [
        {"merge_fails": True},
        {"merge_commit_fails": True},
        {"progress_commit_fails": True},
    ],
)
def test_squash_merge_failure_runs_git_reset_merge_and_returns_needs_lead(
    tmp_path: Path,
    fail_kw: dict[str, bool],
) -> None:
    _seed_ticket(tmp_path, files=["src/healthvideo/workflows/shorts_plan.py"])
    git = FakeGitRecorder(**fail_kw)

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        runner=git,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
    )
    assert outcome.action == "needs_lead"
    assert "git reset --merge" in outcome.reason
    assert (tmp_path, ["git", "reset", "--merge"]) in git.calls
    assert (tmp_path / ".worktrees/auto-aaaaaaaaaaaa").exists()
    assert len([m for m in chat.load(tmp_path, "men-gan") if m["who"] == "coordinator"]) == 1


def test_manual_worktree_overlap_blocks_merge_while_non_overlapping_proceeds(
    tmp_path: Path,
) -> None:
    # Case A: manual worktree .worktrees/3d21 modifies overlapping file -> needs_lead
    root_a = tmp_path / "overlap"
    root_a.mkdir()
    _seed_ticket(root_a, files=["src/healthvideo/workflows/shorts_plan.py"])
    manual_wt = root_a / ".worktrees/3d21"
    manual_wt.mkdir(parents=True)
    (manual_wt / ".git").write_text("gitdir: ../../.git/worktrees/3d21\n", encoding="utf-8")

    git_a = FakeGitRecorder(
        manual_worktree_changes={"3d21": ["src/healthvideo/workflows/shorts_plan.py"]},
    )
    out_a = dev_loop.run_once(
        root_a,
        now=lambda: NOW,
        runner=git_a,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
    )
    assert out_a.action == "needs_lead"
    assert "3d21" in out_a.reason
    assert not any(argv[:2] == ["git", "merge"] for argv in git_a.git_argvs())
    assert (root_a / ".worktrees/auto-aaaaaaaaaaaa").exists()

    # Case B: manual worktree touches unrelated file -> merge proceeds normally
    root_b = tmp_path / "disjoint"
    root_b.mkdir()
    _seed_ticket(root_b, files=["src/healthvideo/workflows/shorts_plan.py"])
    manual_wt_b = root_b / ".worktrees/3d21"
    manual_wt_b.mkdir(parents=True)
    (manual_wt_b / ".git").write_text("gitdir: ../../.git/worktrees/3d21\n", encoding="utf-8")

    git_b = FakeGitRecorder(
        manual_worktree_changes={"3d21": ["src/healthvideo/workflows/draft.py"]},
    )
    out_b = dev_loop.run_once(
        root_b,
        now=lambda: NOW,
        runner=git_b,
        codex_runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "ok", ""),
        verify_fn=lambda root, wt, files: (True, "ok"),
        idle_fn=lambda root: (True, None),
        restart_fn=lambda root: (True, "ok"),
    )
    assert out_b.action == "merged_and_closed"
