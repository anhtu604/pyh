"""Regression tests for Item 6: block content agents from editing shared code."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from healthvideo import agents
from healthvideo.company import ModelSlot
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import factory_deps, incidents, runner

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures/3d27_item5_item6/code_review_sample.yaml"
NOW = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)
SLOT_A = ModelSlot(cli="codex", model="gpt-6.1-sol")
SLOT_B = ModelSlot(cli="agy", model="gemini-pro-orchestrator")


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


def _init_shared_repo(root: Path, slug: str = "fixture-topic-a") -> Path:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")

    files = {
        "video/src/anatomy/library.json": '{"items": ["liver"]}\n',
        "video/src/scalezoom/levels.ts": "export const LEVELS = [1, 2, 4];\n",
        "src/healthvideo/sample.py": "VALUE = 1\n",
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    project_dir = root / "projects" / slug
    rev_dir = project_dir / "revisions/001/storyboard"
    rev_dir.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(
        project_dir / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": slug,
            "language": "vi",
            "content_profile": "explain_first_v1",
            "state": "evidence_ready",
            "active_revision": "001",
        },
    )
    (rev_dir / "storyboard.yaml").write_text("scenes: []\n", encoding="utf-8")
    _git(root, "add", "video/src/anatomy/library.json", "video/src/scalezoom/levels.ts", "src/healthvideo/sample.py")
    _git(root, "commit", "-m", "initial shared code")
    return project_dir


def test_content_role_shared_code_write_reverted_patched_and_ticketed(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    project_dir = _init_shared_repo(tmp_path, slug=slug)
    sample_entries = read_yaml(FIXTURE_PATH)["entries"]
    fixture_paths = [row["path"] for row in sample_entries]
    assert fixture_paths == [
        "video/src/anatomy/library.json",
        "video/src/scalezoom/levels.ts",
        "video/src/anatomy/SkinBarrierCrossSection.test.tsx",
    ]

    prompts_seen: list[str] = []
    cli_calls: list[str] = []
    board_path = project_dir / "revisions/001/storyboard/storyboard.yaml"

    def bad_content_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cli_calls.append(argv[0])
        prompts_seen.append(str(kwargs.get("input") or ""))
        (tmp_path / "video/src/anatomy/library.json").write_text('{"items": ["hacked"]}\n', encoding="utf-8")
        (tmp_path / "video/src/scalezoom/levels.ts").write_text("export const LEVELS = [99];\n", encoding="utf-8")
        (tmp_path / "video/src/anatomy/SkinBarrierCrossSection.test.tsx").write_text(
            "test('bad', () => {});\n", encoding="utf-8"
        )
        board_path.write_text("scenes:\n- id: S01\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    log_dir = tmp_path / "topics/logs" / slug
    result = agents.invoke_with_failover(
        [SLOT_A, SLOT_B],
        "Thiết kế phân cảnh.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="storyboard_director",
        slug=slug,
        step="storyboard_design",
        runner=bad_content_runner,
        now=lambda: NOW,
    )

    assert len(cli_calls) == 1
    assert Path(cli_calls[0]).stem.lower() == "codex"
    assert agents.CONTENT_SCOPE_RULE in prompts_seen[0]
    assert result.ok is False
    assert result.failure_kind == "shared_code_violation"

    # Shared-code edits reverted, while revision storyboard edit remains untouched.
    assert (tmp_path / "video/src/anatomy/library.json").read_text(encoding="utf-8") == '{"items": ["liver"]}\n'
    assert (tmp_path / "video/src/scalezoom/levels.ts").read_text(encoding="utf-8") == "export const LEVELS = [1, 2, 4];\n"
    assert not (tmp_path / "video/src/anatomy/SkinBarrierCrossSection.test.tsx").exists()
    assert board_path.read_text(encoding="utf-8") == "scenes:\n- id: S01\n"

    patches = list(log_dir.glob("*-shared-code-violation.patch"))
    assert len(patches) == 1
    patch_text = patches[0].read_text(encoding="utf-8")
    for rel in fixture_paths:
        assert rel in patch_text

    open_list = incidents.open_tickets(tmp_path)
    assert len(open_list) == 1
    ticket = open_list[0]
    assert ticket["klass"] == "code_defect"
    assert ticket["code"] == "agent.shared_code_write"
    assert ticket["revision"] == "001"
    assert sorted(ticket["files"]) == sorted(fixture_paths)
    assert any(item.endswith("-shared-code-violation.patch") for item in ticket["evidence"])

    events = [
        json.loads(line)
        for line in (tmp_path / agents.ACTIVITY_FILE).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    viol_events = [row for row in events if row.get("event") == "shared_code_violation"]
    assert len(viol_events) == 1
    assert viol_events[0]["paths"] == sorted(fixture_paths)
    assert viol_events[0]["ticket_id"] == ticket["id"]


def test_preexisting_dirty_shared_edits_preserved_on_revert(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"
    preexisting_untracked = tmp_path / "tests/preexisting_temp.py"
    preexisting_untracked.parent.mkdir(parents=True, exist_ok=True)
    sample_py.write_text("VALUE = 42  # preexisting dirty edit\n", encoding="utf-8")
    preexisting_untracked.write_text("assert True\n", encoding="utf-8")

    def dirty_clobber_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sample_py.write_text("VALUE = 999  # overwritten by content agent\n", encoding="utf-8")
        new_bad = tmp_path / "tests/nested/agent_bad_test.py"
        new_bad.parent.mkdir(parents=True, exist_ok=True)
        new_bad.write_text("assert False\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    result = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa kịch bản.",
        cwd=tmp_path,
        log_dir=tmp_path / "topics/logs" / slug,
        role="writer",
        slug=slug,
        step="draft",
        runner=dirty_clobber_runner,
        now=lambda: NOW,
    )

    assert result.ok is False
    assert result.failure_kind == "shared_code_violation"
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 42  # preexisting dirty edit\n"
    assert preexisting_untracked.read_text(encoding="utf-8") == "assert True\n"
    assert not (tmp_path / "tests/nested/agent_bad_test.py").exists()
    assert not (tmp_path / "tests/nested").exists()


def test_guard_runs_in_finally_when_invoke_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"

    def crashing_invoke(*_args: Any, **_kwargs: Any) -> agents.AgentResult:
        sample_py.write_text("VALUE = -1\n", encoding="utf-8")
        raise RuntimeError("cli crashed after dirtying shared code")

    monkeypatch.setattr(agents, "invoke", crashing_invoke)
    log_dir = tmp_path / "topics/logs" / slug
    with pytest.raises(RuntimeError, match="cli crashed"):
        agents.invoke_with_failover(
            [SLOT_A],
            "Kiểm tra.",
            cwd=tmp_path,
            log_dir=log_dir,
            role="editor",
            slug=slug,
            step="revise_product",
            now=lambda: NOW,
        )

    assert sample_py.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert len(list(log_dir.glob("*-shared-code-violation.patch"))) == 1
    tickets = incidents.open_tickets(tmp_path)
    assert len(tickets) == 1
    assert tickets[0]["code"] == "agent.shared_code_write"


def test_repair_engineer_is_allowed_to_edit_shared_code(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"
    prompts_seen: list[str] = []

    def repair_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        prompts_seen.append(str(kwargs.get("input") or ""))
        sample_py.write_text("VALUE = 2\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "fixed", "")

    log_dir = tmp_path / "topics/logs" / slug
    result = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa code.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="repair_engineer",
        slug=slug,
        step="repair",
        runner=repair_runner,
        now=lambda: NOW,
    )

    assert result.ok is True
    assert result.failure_kind is None
    assert agents.CONTENT_SCOPE_RULE not in prompts_seen[0]
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert list(log_dir.glob("*-shared-code-violation.patch")) == []
    assert incidents.open_tickets(tmp_path) == []


def test_runner_maps_shared_code_violation_and_avoids_duplicate_ticket(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    add_to_queue(tmp_path, QueueEntry(slug=slug, title="Fixture", question="Q?", added="2026-12-06"))
    project_dir = _init_shared_repo(tmp_path, slug=slug)
    (project_dir / "revisions/001/evidence").mkdir(parents=True, exist_ok=True)
    (project_dir / "revisions/001/evidence/expert-brief.md").write_text("# Brief\n", encoding="utf-8")
    (project_dir / "revisions/001/evidence/ledger.yaml").write_text(
        "schema_version: '1.0'\nclaims: []\nrecords: []\n", encoding="utf-8"
    )

    # Unit check on _failure_incident_from_result
    inc = runner._failure_incident_from_result(
        project_dir,
        "draft",
        "fp-1",
        agents.AgentResult("codex", False, False, tmp_path / "a.log", failure_kind="shared_code_violation"),
    )
    assert inc.klass == "code_defect"
    assert inc.code == "agent.shared_code_write"

    # Integration with runner.run_queue + invoke_with_failover in real git repo
    def bad_draft_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        (tmp_path / "src/healthvideo/sample.py").write_text("VALUE = 999\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "wrote code", "")

    def fake_invoke(slots: Any, prompt: str, *, cwd: Path, log_dir: Path, role: str, slug: str, step: str, **_kw: Any):
        return agents.invoke_with_failover(
            [SLOT_A],
            prompt,
            cwd=cwd,
            log_dir=log_dir,
            role=role,
            slug=slug,
            step=step,
            runner=bad_draft_runner,
            now=lambda: NOW,
        )

    defaults = factory_deps.default_run_deps(tmp_path)
    deps = replace(
        defaults,
        invoke=fake_invoke,
        expert_brief_ready=lambda _p: True,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert report.blocked == [slug]
    assert (tmp_path / "src/healthvideo/sample.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    tickets = incidents.open_tickets(tmp_path)
    assert len(tickets) == 1


# ---------------------------------------------------------------------------
# Round 2 (fix-3d27-r2.md Bug 1): concurrency & git index / op safety
# ---------------------------------------------------------------------------


def test_overlapping_code_writer_skips_revert_and_notes_parallel_turn(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"
    log_dir = tmp_path / "topics/logs" / slug

    # Case 1: repair_engineer is actively running during the content agent's turn.
    def content_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sample_py.write_text("VALUE = 777  # written by concurrent repair_engineer\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    with agents.track_agent_turn(tmp_path, role="repair_engineer", slug="other-slug", step="repair"):
        result = agents.invoke_with_failover(
            [SLOT_A],
            "Thiết kế phân cảnh.",
            cwd=tmp_path,
            log_dir=log_dir,
            role="storyboard_director",
            slug=slug,
            step="storyboard_design",
            runner=content_runner,
            now=lambda: NOW,
        )

    assert result.ok is True
    assert result.failure_kind is None
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 777  # written by concurrent repair_engineer\n"
    patches = list(log_dir.glob("*-shared-code-violation.patch"))
    assert len(patches) == 1
    tickets = incidents.open_tickets(tmp_path)
    assert len(tickets) == 1
    assert "có thể do lượt song song" in tickets[0]["cause"]
    assert "repair_engineer" in tickets[0]["cause"]

    # Case 2: repair_engineer started and finished inside the content agent's window.
    _git(tmp_path, "checkout", "--", "src/healthvideo/sample.py")
    tickets_dir = tmp_path / "topics/dev-tickets"
    for p in tickets_dir.glob("*.yaml"):
        p.unlink()

    def overlapping_cw_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        with agents.track_agent_turn(tmp_path, role="repair_engineer", slug="other-slug-2", step="repair"):
            sample_py.write_text("VALUE = 888  # finished mid-turn\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    result2 = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa hậu kỳ.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="editor",
        slug=slug,
        step="revise_product",
        runner=overlapping_cw_runner,
        now=lambda: NOW,
    )
    assert result2.ok is True
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 888  # finished mid-turn\n"


def test_dead_pid_code_writer_marker_expires_and_allows_normal_revert(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"

    turns_dir = tmp_path / agents.AGENT_TURNS_DIR
    turns_dir.mkdir(parents=True, exist_ok=True)
    dead_marker = turns_dir / "turn-deaddead.json"
    dead_marker.write_text(
        json.dumps({
            "turn_id": "deaddead",
            "pid": 999999,
            "process_token": "bogus-dead-token",
            "role": "repair_engineer",
            "slug": "crashed-slug",
            "step": "repair",
            "is_code_writer": True,
            "started_at": NOW.isoformat(),
        }),
        encoding="utf-8",
    )

    def solo_bad_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sample_py.write_text("VALUE = 321\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    result = agents.invoke_with_failover(
        [SLOT_A],
        "Viết kịch bản.",
        cwd=tmp_path,
        log_dir=tmp_path / "topics/logs" / slug,
        role="writer",
        slug=slug,
        step="draft",
        runner=solo_bad_runner,
        now=lambda: NOW,
    )
    assert result.ok is False
    assert result.failure_kind == "shared_code_violation"
    assert not dead_marker.exists()
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_staged_changes_and_git_merge_markers_are_never_reverted(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    lib_json = tmp_path / "video/src/anatomy/library.json"
    levels_ts = tmp_path / "video/src/scalezoom/levels.ts"
    log_dir = tmp_path / "topics/logs" / slug

    # Case 1: Staged change in index (e.g. dev lead staging squash merge) must NOT be reset or checked out.
    def staging_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        lib_json.write_text('{"items": ["staged"]}\n', encoding="utf-8")
        _git(tmp_path, "add", "video/src/anatomy/library.json")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    result = agents.invoke_with_failover(
        [SLOT_A],
        "Sửa hậu kỳ.",
        cwd=tmp_path,
        log_dir=log_dir,
        role="editor",
        slug=slug,
        step="revise_product",
        runner=staging_runner,
        now=lambda: NOW,
    )
    assert result.ok is False
    assert result.failure_kind == "shared_code_violation"
    assert lib_json.read_text(encoding="utf-8") == '{"items": ["staged"]}\n'
    staged_diff = _git(tmp_path, "diff", "--cached", "--", "video/src/anatomy/library.json").stdout
    assert '"staged"' in staged_diff
    assert len(list(log_dir.glob("*-shared-code-violation.patch"))) == 1

    # Case 2: Active .git/MERGE_HEAD (or index.lock / CHERRY_PICK_HEAD / REBASE_HEAD) blocks all reverts.
    _git(tmp_path, "reset", "-q", "HEAD", "--", "video/src/anatomy/library.json")
    _git(tmp_path, "checkout", "--", "video/src/anatomy/library.json")
    merge_head = tmp_path / ".git/MERGE_HEAD"
    merge_head.write_text("0" * 40 + "\n", encoding="utf-8")
    try:
        def during_merge_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            levels_ts.write_text("export const LEVELS = [10, 20];\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "done", "")

        result2 = agents.invoke_with_failover(
            [SLOT_A],
            "Thiết kế phân cảnh.",
            cwd=tmp_path,
            log_dir=log_dir,
            role="storyboard_director",
            slug=slug,
            step="storyboard_design",
            runner=during_merge_runner,
            now=lambda: NOW,
        )
    finally:
        merge_head.unlink(missing_ok=True)

    assert result2.ok is True
    assert levels_ts.read_text(encoding="utf-8") == "export const LEVELS = [10, 20];\n"


def test_parallel_content_turns_list_roles_in_ticket(tmp_path: Path) -> None:
    slug = "fixture-topic-a"
    _init_shared_repo(tmp_path, slug=slug)
    sample_py = tmp_path / "src/healthvideo/sample.py"

    def bad_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        sample_py.write_text("VALUE = 555\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "done", "")

    with agents.track_agent_turn(tmp_path, role="writer", slug="other-topic", step="draft"):
        result = agents.invoke_with_failover(
            [SLOT_A],
            "Sửa hậu kỳ.",
            cwd=tmp_path,
            log_dir=tmp_path / "topics/logs" / slug,
            role="editor",
            slug=slug,
            step="revise_product",
            runner=bad_runner,
            now=lambda: NOW,
        )

    assert result.ok is False
    assert result.failure_kind == "shared_code_violation"
    assert sample_py.read_text(encoding="utf-8") == "VALUE = 1\n"
    ticket, = incidents.open_tickets(tmp_path)
    assert "có thể do lượt song song" in ticket["cause"]
    assert "editor" in ticket["cause"]
    assert "writer" in ticket["cause"]
    assert ticket["code"] == "agent.shared_code_write"
