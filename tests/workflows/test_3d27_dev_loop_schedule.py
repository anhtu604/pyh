"""Regression tests for Item 5: periodic scheduled dev-loop in background factory."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from healthvideo import agents
from healthvideo.cli import app as cli_app
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import app_update, dev_loop, factory, incidents
from healthvideo.workflows.runner import RunReport

NOW = datetime(2026, 12, 6, 8, 0, 0, tzinfo=UTC)


def _seed_eligible_ticket(
    root: Path,
    *,
    ticket_id: str = "demo-topic-aabbccddeeff",
    slug: str = "demo-topic",
    revision: str = "001",
) -> None:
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
    key = "a" * 64
    diag_rel = f"topics/logs/{slug}/diag-{key[:24]}.yaml"
    write_yaml_atomic(
        root / diag_rel,
        {
            "action": "repair",
            "klass": "code_defect",
            "cause": "Sai nguong thoi luong shorts_plan.",
            "brief": "Sua nguong thoi luong trong shorts_plan.py.",
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
            "tests": ["tests/workflows/test_shorts_plan.py"],
        },
    )
    write_yaml_atomic(
        root / "topics/dev-tickets" / f"{ticket_id}.yaml",
        {
            "incident_key": key,
            "slug": slug,
            "revision": revision,
            "station": "shorts_plan",
            "code": "shorts.duration",
            "target": {"file": "posts/shorts-plan.yaml"},
            "input_hash": "hash-1234",
            "klass": "code_defect",
            "cause": "Sai nguong thoi luong shorts_plan.",
            "status": "open",
            "opened_at": "2026-12-06T07:00:00+00:00",
            "evidence": [diag_rel],
            "files": ["src/healthvideo/workflows/shorts_plan.py"],
        },
    )


def test_maybe_start_scheduled_spawns_once_and_updates_status(tmp_path: Path) -> None:
    _seed_eligible_ticket(tmp_path)
    spawned: list[tuple[list[str], Path, dict[str, str]]] = []

    def fake_spawner(cmd: list[str], cwd: Path, env: dict[str, str]) -> Any:
        spawned.append((list(cmd), cwd, dict(env)))
        return SimpleNamespace(pid=43210)

    res = dev_loop.maybe_start_scheduled(tmp_path, now=NOW, env={}, spawner=fake_spawner)
    assert res == {"started": True, "reason": "spawned", "pid": 43210, "runs_today": 1}
    assert len(spawned) == 1

    cmd, cwd, spawn_env = spawned[0]
    assert cwd == tmp_path.resolve()
    assert cmd[1:] == ["-m", "healthvideo.workflows.dev_loop", "--once", "--root", str(tmp_path.resolve())]
    expected_src = str(Path(dev_loop.__file__).resolve().parents[2])
    assert spawn_env["PYTHONPATH"].split(os.pathsep)[0] == expected_src

    sched = read_yaml(dev_loop.schedule_state_path(tmp_path))
    assert sched["runs_date"] == "2026-12-06"
    assert sched["runs_today"] == 1
    assert sched["last_pid"] == 43210
    assert sched["last_triggered_at"] == NOW.isoformat(timespec="seconds")

    status = dev_loop.get_status(tmp_path)
    assert status["schedule_enabled"] is True
    assert status["interval_minutes"] == dev_loop.DEFAULT_SCHEDULE_MINUTES
    assert status["max_runs_per_day"] == dev_loop.DEFAULT_MAX_RUNS_PER_DAY
    assert status["last_triggered_at"] == NOW.isoformat(timespec="seconds")
    assert "Lịch tự động:" in dev_loop.format_status(tmp_path)


def test_maybe_start_scheduled_runs_for_merged_pending_restart(tmp_path: Path) -> None:
    dev_loop.save_ledger(
        tmp_path,
        {
            "version": 1,
            "tickets": {
                "demo-111": {"status": "merged_pending_restart", "commit": "abc1234"},
            },
        },
        now=NOW,
    )
    spawned: list[int] = []

    res = dev_loop.maybe_start_scheduled(
        tmp_path,
        now=NOW,
        env={},
        spawner=lambda cmd, cwd, env: spawned.append(1) or SimpleNamespace(pid=5555),
    )
    assert res["started"] is True
    assert spawned == [1]


def test_maybe_start_scheduled_skips_when_no_eligible_ticket(tmp_path: Path) -> None:
    spawned: list[int] = []
    res = dev_loop.maybe_start_scheduled(
        tmp_path,
        now=NOW,
        env={},
        spawner=lambda *a: spawned.append(1) or SimpleNamespace(pid=1),
    )
    assert res == {"started": False, "reason": "no_eligible_ticket"}
    assert spawned == []


def test_maybe_start_scheduled_blocks_when_lock_is_live(tmp_path: Path) -> None:
    _seed_eligible_ticket(tmp_path)
    with dev_loop.DevLoopLock(tmp_path):
        res = dev_loop.maybe_start_scheduled(
            tmp_path,
            now=NOW,
            env={},
            spawner=lambda *a: pytest.fail("spawner must not run while lock is held"),
        )
    assert res == {"started": False, "reason": "already_running"}


def test_maybe_start_scheduled_enforces_cooldown_daily_cap_and_day_rollover(tmp_path: Path) -> None:
    _seed_eligible_ticket(tmp_path)
    write_yaml_atomic(
        dev_loop.config_path(tmp_path),
        {"enabled": True, "interval_minutes": 30, "max_runs_per_day": 2},
    )
    calls: list[int] = []

    def fake_spawner(*_a: Any) -> Any:
        calls.append(len(calls) + 1)
        return SimpleNamespace(pid=1000 + len(calls))

    r1 = dev_loop.maybe_start_scheduled(tmp_path, now=NOW, env={}, spawner=fake_spawner)
    assert r1["started"] is True
    assert r1["runs_today"] == 1

    # Within 30m cooldown -> blocked.
    r2 = dev_loop.maybe_start_scheduled(
        tmp_path, now=NOW + timedelta(minutes=29), env={}, spawner=fake_spawner
    )
    assert r2 == {"started": False, "reason": "cooldown"}

    # Env override reduces interval to 15m -> allowed at +29m.
    r3 = dev_loop.maybe_start_scheduled(
        tmp_path,
        now=NOW + timedelta(minutes=29),
        env={dev_loop.DEV_LOOP_INTERVAL_ENV: "15"},
        spawner=fake_spawner,
    )
    assert r3["started"] is True
    assert r3["runs_today"] == 2

    # Daily cap (max_runs_per_day=2) reached -> blocked even after interval.
    r4 = dev_loop.maybe_start_scheduled(
        tmp_path,
        now=NOW + timedelta(minutes=90),
        env={},
        spawner=fake_spawner,
    )
    assert r4 == {"started": False, "reason": "daily_limit"}

    # Next day resets runs_today counter.
    next_day = NOW + timedelta(days=1)
    r5 = dev_loop.maybe_start_scheduled(tmp_path, now=next_day, env={}, spawner=fake_spawner)
    assert r5["started"] is True
    assert r5["runs_today"] == 1
    assert len(calls) == 3


def test_maybe_start_scheduled_respects_config_env_paused_and_update_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_eligible_ticket(tmp_path)

    # Disabled in config.yaml
    write_yaml_atomic(dev_loop.config_path(tmp_path), {"enabled": False})
    assert dev_loop.maybe_start_scheduled(tmp_path, now=NOW, env={}) == {
        "started": False,
        "reason": "disabled_or_paused",
    }

    # Re-enabled by env override, then disabled by env override
    assert dev_loop.is_schedule_enabled(tmp_path, env={dev_loop.DEV_LOOP_ENABLED_ENV: "1"}) is True
    write_yaml_atomic(dev_loop.config_path(tmp_path), {"enabled": True})
    assert dev_loop.maybe_start_scheduled(
        tmp_path, now=NOW, env={dev_loop.DEV_LOOP_ENABLED_ENV: "0"}
    ) == {"started": False, "reason": "disabled_or_paused"}

    # Paused via paused.yaml
    write_yaml_atomic(dev_loop.paused_path(tmp_path), {"paused_at": NOW.isoformat()})
    assert dev_loop.maybe_start_scheduled(tmp_path, now=NOW, env={}) == {
        "started": False,
        "reason": "disabled_or_paused",
    }
    dev_loop.paused_path(tmp_path).unlink()

    # Update pending
    monkeypatch.setattr(app_update, "update_pending", lambda _root: True)
    assert dev_loop.maybe_start_scheduled(tmp_path, now=NOW, env={}) == {
        "started": False,
        "reason": "update_pending",
    }


def test_run_factory_calls_dev_loop_trigger_and_isolates_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(factory, "run_queue", lambda *a, **k: RunReport())
    seen: list[Path] = []

    # once=True with enable_dev_loop=None does NOT trigger by default.
    factory.run_factory(
        tmp_path,
        object(),
        once=True,
        notify=lambda *a: None,
        echo=lambda *a: None,
        dev_loop_trigger=lambda root: seen.append(root) or {"started": False},
    )
    assert seen == []

    # enable_dev_loop=True invokes trigger and logs spawned PID.
    factory.run_factory(
        tmp_path,
        object(),
        once=True,
        notify=lambda *a: None,
        echo=lambda *a: None,
        enable_dev_loop=True,
        dev_loop_trigger=lambda root: seen.append(root) or {"started": True, "pid": 999, "runs_today": 1},
    )
    assert seen == [tmp_path]
    log_text = (tmp_path / "topics/logs/xuong.log").read_text(encoding="utf-8")
    assert "PID 999" in log_text

    # Exceptions inside dev_loop_trigger are logged as warnings without crashing run_factory.
    def boom(_root: Path) -> Any:
        raise RuntimeError("trigger exploded")

    factory.run_factory(
        tmp_path,
        object(),
        once=True,
        notify=lambda *a: None,
        echo=lambda *a: None,
        enable_dev_loop=True,
        dev_loop_trigger=boom,
    )
    log_text = (tmp_path / "topics/logs/xuong.log").read_text(encoding="utf-8")
    assert "trigger exploded" in log_text


# ---------------------------------------------------------------------------
# Round 2 (fix-3d27-r2.md Bug 2): dev_loop & cli handle close_ticket ValueError
# ---------------------------------------------------------------------------


def _git_cmd(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def _init_docs_only_commit_repo(root: Path, *, ticket_id: str = "demo-topic-aabbccddeeff") -> str:
    _git_cmd(root, "init")
    _git_cmd(root, "config", "user.email", "test@example.com")
    _git_cmd(root, "config", "user.name", "Test User")
    _git_cmd(root, "checkout", "-b", "master")
    (root / "src/healthvideo").mkdir(parents=True, exist_ok=True)
    (root / "src/healthvideo/mod.py").write_text("X = 1\n", encoding="utf-8")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs/progress.yaml").write_text("step: 1\n", encoding="utf-8")
    _git_cmd(root, "add", "src/healthvideo/mod.py", "docs/progress.yaml")
    _git_cmd(root, "commit", "-m", "initial")

    _seed_eligible_ticket(root, ticket_id=ticket_id)

    # Create a docs-only commit that incidents.close_ticket must reject.
    (root / "docs/progress.yaml").write_text("step: 2\n", encoding="utf-8")
    _git_cmd(root, "add", "docs/progress.yaml")
    _git_cmd(root, "commit", "-m", "chore: progress")
    return _git_cmd(root, "rev-parse", "--short=7", "HEAD").stdout.strip()


def test_dev_loop_pending_restart_catches_close_ticket_rejection(tmp_path: Path) -> None:
    ticket_id = "demo-topic-aabbccddeeff"
    bad_sha = _init_docs_only_commit_repo(tmp_path, ticket_id=ticket_id)
    dev_loop.save_ledger(
        tmp_path,
        {
            "version": 1,
            "pending_restart": {
                "ticket_id": ticket_id,
                "slug": "demo-topic",
                "revision": "001",
                "commit": bad_sha,
                "at": NOW.isoformat(timespec="seconds"),
            },
            "tickets": {
                ticket_id: {
                    "ticket_id": ticket_id,
                    "slug": "demo-topic",
                    "revision": "001",
                    "status": "merged_pending_restart",
                    "commit": bad_sha,
                }
            },
        },
        now=NOW,
    )

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(minutes=5),
        idle_fn=lambda _r: (True, None),
        restart_fn=lambda _r: (True, "restarted"),
        audit_fn=lambda _r, _n: (None, {}),
    )
    assert outcome.action == "needs_lead"
    assert outcome.ticket_id == ticket_id
    assert "tài liệu hoặc test" in outcome.reason

    ledger = dev_loop.load_ledger(tmp_path)
    assert ledger["pending_restart"] is None
    entry = ledger["tickets"][ticket_id]
    assert entry["status"] == "needs_lead"
    assert "tài liệu hoặc test" in entry["last_error"]
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"

    events = [
        json.loads(line)
        for line in (tmp_path / agents.ACTIVITY_FILE).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(ev.get("event") == "dev_loop_close_rejected" and ev.get("ticket_id") == ticket_id for ev in events)

    # Subsequent run_once is unblocked and does not loop on merged_pending_restart.
    follow_up = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW + timedelta(minutes=6),
        idle_fn=lambda _r: (True, None),
        restart_fn=lambda _r: (True, "restarted"),
        audit_fn=lambda _r, _n: (None, {}),
    )
    assert follow_up.action == "idle"


def test_dev_loop_immediate_merge_catches_close_ticket_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket_id = "demo-topic-aabbccddeeff"
    bad_sha = _init_docs_only_commit_repo(tmp_path, ticket_id=ticket_id)

    monkeypatch.setattr(dev_loop, "find_conflicting_manual_worktrees", lambda *a, **k: [])
    monkeypatch.setattr(dev_loop, "check_main_checkout_clean", lambda *a, **k: (True, []))
    monkeypatch.setattr(
        dev_loop,
        "run_codex",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="ok", stderr="", log_path=tmp_path / "codex.log"),
    )
    monkeypatch.setattr(dev_loop, "_collect_worktree_changed_files", lambda *a, **k: ["src/healthvideo/workflows/shorts_plan.py"])
    monkeypatch.setattr(dev_loop, "check_diff_scope", lambda *a, **k: ([], []))
    monkeypatch.setattr(dev_loop, "_check_test_integrity_gates", lambda *a, **k: None)
    monkeypatch.setattr(dev_loop, "master_has_advanced", lambda *a, **k: False)
    monkeypatch.setattr(dev_loop, "squash_merge_to_master", lambda *a, **k: bad_sha)
    monkeypatch.setattr(dev_loop, "cleanup_worktree", lambda *a, **k: None)
    monkeypatch.setattr(dev_loop, "upsert_auto_progress", lambda *a, **k: None)
    monkeypatch.setattr(
        dev_loop,
        "_run_subprocess",
        lambda _runner, argv, **_kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    outcome = dev_loop.run_once(
        tmp_path,
        now=lambda: NOW,
        verify_fn=lambda *_a, **_k: (True, "ok"),
        idle_fn=lambda _r: (True, None),
        restart_fn=lambda _r: (True, "restarted"),
        audit_fn=lambda _r, _n: (None, {}),
        shadow_fn=lambda _r, _w: SimpleNamespace(ok=True, new_violations=()),
    )
    assert outcome.action == "needs_lead"
    assert outcome.ticket_id == ticket_id
    assert "tài liệu hoặc test" in outcome.reason

    ledger = dev_loop.load_ledger(tmp_path)
    assert ledger["pending_restart"] is None
    assert ledger["tickets"][ticket_id]["status"] == "needs_lead"
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"


def test_cli_ticket_close_reports_clean_error_without_traceback(tmp_path: Path) -> None:
    ticket_id = "demo-topic-aabbccddeeff"
    bad_sha = _init_docs_only_commit_repo(tmp_path, ticket_id=ticket_id)

    res = CliRunner().invoke(
        cli_app,
        ["ticket", "close", ticket_id, "--commit", bad_sha, "--root", str(tmp_path)],
    )
    assert res.exit_code == 1
    assert "tài liệu hoặc test" in res.output
    assert "Traceback" not in res.output
    assert incidents.read_ticket(tmp_path, ticket_id)["status"] == "open"
