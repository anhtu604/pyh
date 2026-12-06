"""Regression tests for 3D.27 Items 3 & 4 (L1 release consumption and non-code ticket closure)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import app_update, audit, holds, incidents

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures/3d27_item3_item4"


def _seed_project(root: Path, slug: str, *, revision: str = "001") -> Path:
    project_dir = root / "projects" / slug
    (project_dir / "revisions" / revision / "script").mkdir(parents=True, exist_ok=True)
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
    return project_dir


def _incident_from_fixture(row: dict[str, Any]) -> incidents.Incident:
    target_data = row.get("target") or {}
    return incidents.Incident(
        revision=str(row["revision"]),
        station=str(row["station"]),
        code=str(row["code"]),
        target=incidents.Target(
            file=target_data.get("file"),
            scene=target_data.get("scene"),
            shot=target_data.get("shot"),
            clip=target_data.get("clip"),
            field=target_data.get("field"),
        ),
        input_hash=str(row.get("input_hash") or ""),
        klass=row.get("klass") or "code_defect",
        message=str(row.get("cause") or ""),
    )


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    return result.stdout.strip()


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(
        repo,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "-m", message,
    )
    return _git(repo, "rev-parse", "HEAD")


def _l1_ticket_rows() -> list[dict[str, Any]]:
    return list(read_yaml(FIXTURES_DIR / "l1_tickets.yaml")["tickets"])


@pytest.mark.parametrize("fixture_row", _l1_ticket_rows(), ids=lambda r: str(r["id"]))
def test_item3_l1_fixture_reproduces_pre_fix_violation(tmp_path: Path, fixture_row: dict[str, Any]) -> None:
    slug = str(fixture_row["slug"])
    revision = str(fixture_row["revision"])
    _seed_project(tmp_path, slug, revision=revision)

    inc = _incident_from_fixture(fixture_row)
    ticket_path = tmp_path / "topics/dev-tickets" / f"{fixture_row['id']}.yaml"
    write_yaml_atomic(
        ticket_path,
        {
            "incident_key": inc.key(),
            "slug": slug,
            "revision": revision,
            "station": fixture_row["station"],
            "code": fixture_row["code"],
            "target": dict(fixture_row["target"]),
            "input_hash": fixture_row.get("input_hash") or "",
            "klass": fixture_row.get("klass") or "code_defect",
            "cause": fixture_row["cause"],
            "code_version": fixture_row.get("code_version"),
            "status": "fixed",
            "opened_at": "2026-12-01T10:00:00+00:00",
            "fixed_at": fixture_row["live_release"]["at"],
            "fixed_by": fixture_row.get("fixed_by") or "abc1234",
            "previous_fixes": [],
            "evidence": [],
            "files": list(fixture_row.get("files") or ()),
        },
    )
    with holds.edit(holds.path_for(tmp_path, slug)) as ledger:
        ledger.setdefault("journal", {})["incidents"] = [
            {
                "key": inc.key(),
                "incident": {
                    "revision": revision,
                    "station": fixture_row["station"],
                    "code": fixture_row["code"],
                    "target": dict(fixture_row["target"]),
                    "input_hash": fixture_row.get("input_hash") or "",
                    "klass": fixture_row.get("klass") or "code_defect",
                    "message": fixture_row["cause"],
                    "evidence": [],
                },
                "attempts": list(fixture_row.get("live_attempts") or ()),
                "releases": [
                    {
                        **dict(fixture_row["live_release"]),
                        "source": f"{fixture_row['id']}:{fixture_row['live_release']['at']}",
                    }
                ],
                "decision": None,
            }
        ]

    projects = audit._discover_projects(tmp_path)
    tickets = audit._read_all_tickets(tmp_path)
    violations = audit._check_l1_closed_ticket_release(tmp_path, projects, tickets)
    assert len(violations) == 1
    assert violations[0].code == audit.CODE_L1_RELEASE_CONSUMED
    assert violations[0].details["ticket_id"] == fixture_row["id"]


@pytest.mark.parametrize("fixture_row", _l1_ticket_rows(), ids=lambda r: str(r["id"]))
def test_item3_decide_and_preview_never_consume_ticket_fixed_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture_row: dict[str, Any],
) -> None:
    slug = str(fixture_row["slug"])
    revision = str(fixture_row["revision"])
    _seed_project(tmp_path, slug, revision=revision)

    old_ver = str(fixture_row.get("code_version") or "1111111")
    new_ver = str(fixture_row.get("fixed_by") or "2222222")
    if new_ver == old_ver:
        new_ver = "fedcba9"
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": old_ver, "date": None})

    inc = _incident_from_fixture(fixture_row)
    ticket_path = incidents.open_ticket(
        tmp_path, slug, inc, cause=str(fixture_row["cause"]), files=list(fixture_row.get("files") or ()),
    )
    incidents.close_ticket(tmp_path, ticket_path.stem, commit=new_ver)

    # Calling preview_decision and non-dispatch decide repeatedly MUST NOT stamp used_at.
    for _ in range(3):
        assert incidents.preview_decision(tmp_path, slug, inc).action == "run"
        assert incidents.decide(tmp_path, slug, inc).action == "run"

    journal_before = holds.read(holds.path_for(tmp_path, slug), "journal")
    releases_before = [
        rel
        for row in journal_before["incidents"]
        for rel in row.get("releases", ())
        if rel.get("why") == "ticket_fixed"
    ]
    assert len(releases_before) == 1
    assert "used_at" not in releases_before[0]
    assert "dispatched_at" not in releases_before[0]

    projects = audit._discover_projects(tmp_path)
    tickets = audit._read_all_tickets(tmp_path)
    assert audit._check_l1_closed_ticket_release(tmp_path, projects, tickets) == []

    # Actual dispatch sets BOTH used_at and dispatched_at atomically; audit remains clean.
    assert incidents.dispatch_decide(tmp_path, slug, inc).action == "run"
    journal_after = holds.read(holds.path_for(tmp_path, slug), "journal")
    releases_after = [
        rel
        for row in journal_after["incidents"]
        for rel in row.get("releases", ())
        if rel.get("why") == "ticket_fixed"
    ]
    assert len(releases_after) == 1
    assert releases_after[0].get("used_at")
    assert releases_after[0].get("dispatched_at") == releases_after[0]["used_at"]
    assert audit._check_l1_closed_ticket_release(tmp_path, projects, tickets) == []


def test_item4_reopened_groups_fixture_reproduces_audit_violation(tmp_path: Path) -> None:
    groups = read_yaml(FIXTURES_DIR / "reopened_groups.yaml")["groups"]
    assert len(groups) == 3

    for idx, group in enumerate(groups):
        group_root = tmp_path / f"group_{idx}"
        slug = str(group["slug"])
        revision = str(group["revision"])
        _seed_project(group_root, slug, revision=revision)
        for t_idx, t in enumerate(group["tickets"]):
            write_yaml_atomic(
                group_root / "topics/dev-tickets" / f"{t['id']}.yaml",
                {
                    "incident_key": f"{t_idx + 1}" * 64,
                    "slug": slug,
                    "revision": revision,
                    "station": group["station"],
                    "code": group["code"],
                    "target": dict(group["target"]),
                    "input_hash": t["input_hash"],
                    "klass": t["klass"],
                    "cause": t["cause"],
                    "code_version": t.get("code_version"),
                    "status": "fixed",
                    "opened_at": f"2026-12-05T0{t_idx + 1}:00:00+00:00",
                    "fixed_at": f"2026-12-05T0{t_idx + 1}:30:00+00:00",
                    "fixed_by": t["fixed_by"],
                    "previous_fixes": list(t.get("previous_fixes") or ()),
                    "evidence": [],
                    "files": list(t.get("files") or ()),
                },
            )
        projects = audit._discover_projects(group_root)
        tickets = audit._read_all_tickets(group_root)
        violations = audit._check_reopened_tickets(projects, tickets)
        assert len(violations) == 1, f"Expected reopened violation for {group['name']}"
        assert violations[0].code == audit.CODE_TICKET_REOPENED


def test_item4_close_ticket_rejects_docs_test_empty_and_accepts_runtime_code_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "fixture@example.test")

    initial_sha = _commit_file(
        tmp_path,
        "src/healthvideo/workflows/shorts_plan.py",
        "def run():\n    return 1\n",
        "feat: initial shorts_plan",
    )
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": initial_sha, "date": None})

    slug = "an-gao-lut-muoi-me-de-bo-doi-ung-thu-tu-chua-lanh-hay-tu-day"
    _seed_project(tmp_path, slug, revision="004")
    inc = incidents.Incident(
        revision="004",
        station="shorts_plan",
        code="dispatch",
        target=incidents.Target(file="posts/shorts-plan.yaml"),
        input_hash="h1",
        klass="deterministic_data",
    )
    ticket_path = incidents.open_ticket(
        tmp_path,
        slug,
        inc,
        cause="Đã hết ngân sách xử lý kỹ thuật cho đích này.",
        files=["src/healthvideo/workflows/shorts_plan.py"],
    )
    ticket_id = ticket_path.stem

    # 1. chore: progress touching only docs/progress.yaml MUST be rejected.
    docs_sha = _commit_file(tmp_path, "docs/progress.yaml", "step: 1\n", "chore: progress")
    with pytest.raises(ValueError, match="tài liệu hoặc test"):
        incidents.close_ticket(tmp_path, ticket_id, commit=docs_sha)
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"

    # 2. Test-only commit touching only tests/ MUST be rejected.
    test_sha = _commit_file(tmp_path, "tests/test_example.py", "def test_ok():\n    assert True\n", "test: example")
    with pytest.raises(ValueError, match="tài liệu hoặc test"):
        incidents.close_ticket(tmp_path, ticket_id, commit=test_sha)
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"

    # 3. Empty commit MUST be rejected.
    _git(
        tmp_path,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "--allow-empty", "-m", "chore: empty",
    )
    empty_sha = _git(tmp_path, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="tài liệu hoặc test"):
        incidents.close_ticket(tmp_path, ticket_id, commit=empty_sha)
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"

    # 4. Runtime code-fix commit succeeds, dispatch_decide consumes atomically, audit passes.
    fix_sha = _commit_file(
        tmp_path,
        "src/healthvideo/workflows/shorts_plan.py",
        "def run():\n    return 2\n",
        "fix(shorts_plan): fix dispatch",
    )
    incidents.close_ticket(tmp_path, ticket_id, commit=fix_sha)
    closed = incidents.read_ticket(tmp_path, ticket_id)
    assert closed["status"] == "fixed"
    assert closed["fixed_by"] == fix_sha

    assert incidents.dispatch_decide(tmp_path, slug, inc).action == "run"
    journal = holds.read(holds.path_for(tmp_path, slug), "journal")
    releases = [
        rel
        for row in journal["incidents"]
        for rel in row.get("releases", ())
        if rel.get("why") == "ticket_fixed"
    ]
    assert len(releases) == 1
    assert releases[0].get("used_at")
    assert releases[0].get("dispatched_at") == releases[0]["used_at"]

    projects = audit._discover_projects(tmp_path)
    tickets = audit._read_all_tickets(tmp_path)
    assert audit._check_l1_closed_ticket_release(tmp_path, projects, tickets) == []
    assert audit._check_reopened_tickets(projects, tickets) == []


def test_item4_commit_changed_files_handles_merge_commits(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "fixture@example.test")

    _commit_file(tmp_path, "src/healthvideo/sample.py", "X = 1\n", "init")
    base_branch = _git(tmp_path, "rev-parse", "--abbrev-ref", "HEAD")

    _git(tmp_path, "checkout", "-b", "feat-code")
    _commit_file(tmp_path, "src/healthvideo/sample.py", "X = 2\n", "fix code")
    _git(tmp_path, "checkout", base_branch)
    _git(
        tmp_path,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "merge", "--no-ff", "feat-code", "-m", "merge feat-code",
    )
    merge_sha = _git(tmp_path, "rev-parse", "HEAD")
    changed = incidents._commit_changed_files(tmp_path, merge_sha)
    assert changed == ["src/healthvideo/sample.py"]
