"""Replay persisted factory inputs in a disposable, offline workspace."""

from __future__ import annotations

import json
import lzma
import os
import re
import shutil
import socket
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path, PureWindowsPath

import pytest
import yaml

from healthvideo.agents import AgentResult
from healthvideo.company import load_company
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage import files
from healthvideo.storage.queue import load_queue
from healthvideo.tts import pronunciation
from healthvideo.workflows import (
    app_update,
    auto_publish,
    doctor_questions,
    factory,
    factory_deps,
    incidents,
    production_retry,
    repair_service,
    review_budget,
    runner,
    standards,
)
from healthvideo.workflows import (
    produce as production,
)

REPO = Path(__file__).resolve().parents[2]
CASES = Path(__file__).with_name("cases")
MAX_TICKS = 6
FINISHED = {
    WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL,
    WorkflowState.TOPIC_REJECTED,
}
BASELINE = {
    "hiv": "storyboard_design dừng ở hold cũ do CreditCard S89 (S89_SH01) thiếu metadata asset.",
    "released-ticket-old-hold": "Phiếu produce đã có lượt chạy lại nhưng agent-retry cũ chặn điều phối.",
}


class ReplayStall(AssertionError):
    """Only observed stalls may be covered by the strict baseline marks."""


def _windows_path(path: Path) -> Path:
    if os.name == "nt" and len(str(path)) >= 240:
        return Path("\\\\?\\" + str(path))
    return path


def _restore(case: Path, root: Path) -> tuple[dict, dict[Path, tuple[str, int]]]:
    metadata = json.loads((case / "replay.json").read_bytes())
    # Older render manifests compare local renderer source. Storyboard
    # preflight also resolves the versioned MedAnim catalog's asset files.
    for source in ("video/src", "library/medanim"):
        shutil.copytree(REPO / source, root / source)
    stubs = {}
    for key, mtime in metadata["mtimes_ns"].items():
        target = _windows_path(root / key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if key in metadata["stubs"]:
            target.write_bytes(b"")
            digest = metadata["stubs"][key]
            os.utime(target, ns=(mtime, mtime))
            stubs[root / key] = (digest, target.stat().st_mtime_ns)
        else:
            source = case / metadata["stored_as"].get(key, key)
            packed = source.with_suffix(source.suffix + ".xz")
            if packed.is_file():
                target.write_bytes(lzma.decompress(packed.read_bytes()))
            else:
                shutil.copyfile(source, target)
            os.utime(target, ns=(mtime, mtime))
    return metadata, stubs


def _offline(monkeypatch, root: Path, stubs: dict[Path, tuple[str, int]]) -> list[str]:
    sha256_file = files.sha256_file
    safety_errors = []

    def forbidden(*_args, **_kwargs):
        safety_errors.append("Replay attempted a real subprocess or network call")
        raise RuntimeError(safety_errors[-1])

    def sha_with_stubs(path: Path) -> str:
        stub = stubs.get(path)
        if stub is not None:
            stat = _windows_path(path).stat()
            if stat.st_size == 0 and stat.st_mtime_ns == stub[1]:
                return stub[0]
        return sha256_file(path)

    # Most workflow modules import the helper directly. Keep their normal checks
    # and substitute the measured hash only for the exact untouched replay stub.
    for name, module in list(sys.modules.items()):
        if name.startswith("healthvideo.") and getattr(module, "sha256_file", None) is sha256_file:
            monkeypatch.setattr(module, "sha256_file", sha_with_stubs)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    # Equivalent safe YAML schema with faster parsing and writing of captured ledgers.
    monkeypatch.setattr(yaml, "SafeLoader", yaml.CSafeLoader)
    monkeypatch.setattr(yaml, "SafeDumper", yaml.CSafeDumper)
    monkeypatch.chdir(root)
    return safety_errors


def _capture_context(case: Path, metadata: dict) -> tuple[datetime, str]:
    stamp = metadata.get("captured_at")
    version = metadata.get("code_version")
    if not (stamp and version):
        snapshot = case / "SNAPSHOT.md"
        if snapshot.is_file():
            line = re.search(
                r"^- .*?`([^`]+)`, commit `([^`]+)`", snapshot.read_text(encoding="utf-8"), re.MULTILINE,
            )
            if line:
                stamp = stamp or line[1]
                version = version or line[2]
    if stamp:
        captured_at = datetime.fromisoformat(stamp)
        if captured_at.tzinfo is None:
            raise ValueError(f"{case.name}: captured_at must include a time zone")
    else:
        # Checkout mtimes change on every clone. Only the stored source mtimes are useful.
        captured_at = datetime.fromtimestamp(max(metadata["mtimes_ns"].values()) / 1e9, UTC)
    if not version:
        raise ValueError(f"{case.name}: missing captured code version")
    return captured_at.astimezone(UTC), version


def _pin_runtime(monkeypatch, captured_at: datetime, version: str, *, release: bool) -> None:
    class ReplayDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return captured_at.astimezone().replace(tzinfo=None)
            return captured_at.astimezone(tz)

    for module in (runner, repair_service, doctor_questions, review_budget, standards, factory_deps):
        monkeypatch.setattr(module, "datetime", ReplayDateTime)
    for module in (incidents, production_retry, auto_publish):
        monkeypatch.setattr(module, "_now", lambda: captured_at)

    if release:
        # A valid synthetic commit for the real auto-release comparison, including legacy tickets.
        version = sha256(f"replay-fix:{version}".encode()).hexdigest()[:40]
        commit_date = (captured_at + timedelta(seconds=1)).isoformat()
    else:
        commit_date = None
        monkeypatch.setattr(repair_service, "_should_auto_release_ticket", lambda *_: None)
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": version, "date": commit_date})


def _fingerprint_code_input(key: str, *, include_agent_inputs: bool) -> bool:
    # Match production_retry._walk_code_files against the inventory at capture.
    if set(Path(key).parts[:-1]) & production_retry._SKIP_CODE_WALK_DIRS:
        return False
    suffix = Path(key).suffix
    for folder, suffixes in production_retry._CODE_SUFFIXES.items():
        if key.startswith(folder + "/"):
            return suffix in suffixes
    if key.startswith("src/healthvideo/"):
        return suffix == ".py" or (
            include_agent_inputs and key.startswith("src/healthvideo/prompts/") and suffix == ".md"
        )
    return include_agent_inputs and key.startswith(".agents/skills/") and key.endswith("/SKILL.md")


def _relocate_fingerprints(monkeypatch, root: Path, metadata: dict) -> None:
    original_hash = production_retry.canonical_json_hash
    source_root = metadata["source_root"]
    source = PureWindowsPath(source_root) if PureWindowsPath(source_root).drive else Path(source_root)
    code_inputs = {
        agent: {
            str(source / key): raw
            for key, (raw, _) in metadata.get("code_digests", {}).items()
            if _fingerprint_code_input(key, include_agent_inputs=agent)
        }
        for agent in (False, True)
    }

    def collect(payload, _root, _project_dir, *, include_agent_inputs):
        # A checkout change must not silently spend a retry budget. The runner
        # still executes current code and hashes the project's actual inputs.
        payload.update(code_inputs[include_agent_inputs])

    def relocated(payload):
        if isinstance(payload, dict) and {"state", "step"} & payload.keys() and "files" in payload:
            remapped = {}
            for name, value in payload["files"].items():
                path = Path(name)
                key = str(source / path.relative_to(root)) if path.is_relative_to(root) else name
                remapped[key] = value
            payload = {**payload, "files": remapped}
        return original_hash(payload)

    monkeypatch.setattr(production_retry, "_collect_code_hashes", collect)
    monkeypatch.setattr(production_retry, "canonical_json_hash", relocated)


def _failure_hashes(root: Path, slug: str, revision: str) -> dict[str, set[str]]:
    logs = root / "topics/logs" / slug
    failures: dict[str, set[str]] = {}
    for step, record in production_retry._agent_records(logs / "agent-retry.yaml").items():
        if record.get("revision", revision) == revision:
            failures.setdefault(step, set()).add(record["fingerprint"])
    journal = incidents._read_journal(logs / "incidents.yaml")
    for row in journal["incidents"]:
        if row.get("incident") and any(item["outcome"] == "failed" for item in row["attempts"]):
            incident = incidents.incident_from_data(row["incident"])
            if incident.revision == revision and incident.input_hash:
                failures.setdefault(incident.station, set()).add(incident.input_hash)
    retry_path = logs / "production-retry.yaml"
    if retry_path.is_file():
        record = production_retry._read_retry_record(retry_path)
        if record.get("incident", {}).get("revision", revision) == revision:
            digest = record.get("observed_hash") if "incident" in record else record["fingerprint"]
            if digest is not None:
                failures.setdefault("produce", set()).add(digest)
    return failures


def _reason(root: Path, slug: str, initial: str) -> str:
    path = root / "topics/logs" / slug / "blocked.txt"
    if path.is_file():
        current = path.read_text(encoding="utf-8").strip()
        if current:
            return current if current == initial else f"{current} (ảnh chụp: {initial})"
    return initial


def _station(state: WorkflowState, reason: str, calls: Counter) -> str:
    match = re.search(r"\bbước (\w+)", reason)
    if match:
        return match[1]
    if calls:
        return calls.most_common(1)[0][0][0]
    return runner.next_step(state) or state.value


def _exit(root, slug, project, layout, calls, previous, now) -> str | None:
    if any(digest not in previous.get(step, ()) for step, digest in calls):
        return "đã giao việc với đầu vào mới"
    question = doctor_questions.open_question(root, slug)
    if question and question.get("options"):
        return "đang chờ câu trả lời bác sĩ"
    if any(ticket.get("slug") == slug and str(ticket.get("revision") or layout.active_revision)
           == layout.active_revision for ticket in incidents.open_tickets(root)):
        return "đang chờ phiếu dev mở"
    deadline = runner.waiting_until(root, slug)
    if deadline is not None and deadline > now:
        return "đang chờ quota có hạn"
    if layout.state in FINISHED or factory.gate_for_project(project, layout):
        return "đã xong hoặc đang chờ cổng duyệt"
    return None


def _params():
    for case in sorted(CASES.iterdir()):
        if not (case / "replay.json").is_file():
            continue
        reason = BASELINE.get(case.name)
        marks = pytest.mark.xfail(strict=True, raises=ReplayStall, reason=reason) if reason else ()
        yield pytest.param(case, id=case.name, marks=marks)


def _prepare_synthetic(case, root, project, brief):
    """Materialize inputs whose keys depend on the runtime root or code."""
    slug = project.name
    logs = root / "topics/logs" / slug
    if case.name == "released-ticket-old-hold":
        incident = production_retry.production_incident(root, slug, project_dir=project)
        assert incident is not None
        assert incidents.production_ticket_retry_pending(root, slug, incident.key())
        fingerprint = production_retry.agent_fingerprint(root, project, "produce", brief)
        production_retry.record_agent_failure(
            root, project, "produce", fingerprint, "validation", ValueError("old input hold"),
        )
    elif case.name == "diagnosis-needs-asset":
        layout = runner.resolve_project_layout(project)
        detail = (logs / "blocked.txt").read_text(encoding="utf-8")
        failure = repair_service._blocked_incident(root, slug, layout, detail)
        diagnosis = files.read_yaml(case / "diagnosis.yaml")
        files.write_yaml_atomic(repair_service._diagnosis_cache(logs, failure), diagnosis)


def _replay(case, root, monkeypatch):
    metadata, stubs = _restore(case, root)
    captured_at, version = _capture_context(case, metadata)
    release = metadata.get("release_with_new_code", False)
    if type(release) is not bool:
        raise ValueError(f"{case.name}: release_with_new_code must be a boolean")
    _pin_runtime(monkeypatch, captured_at, version, release=release)
    entry, = load_queue(root)
    slug = entry.slug
    project = root / "projects" / slug
    blocked = root / "topics/logs" / slug / "blocked.txt"
    initial = blocked.read_text(encoding="utf-8").strip() if blocked.is_file() else ""
    initial = initial or "blocked.txt không có nội dung"
    manifest = runner.resolve_project_layout(project).manifest
    brief = json.dumps({"title": entry.title, "question": entry.question,
                        "doctor_note": entry.doctor_note}, sort_keys=True)
    calls: Counter[tuple[str, str]] = Counter()
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)
    _prepare_synthetic(case, root, project, brief)
    previous = _failure_hashes(root, slug, manifest.active_revision)
    profile = root / "profiles/pronunciation.vi.yaml"
    if profile.is_file():
        monkeypatch.setattr(pronunciation, "PRONUNCIATION_PROFILE_PATH", profile)

    def invoke(slots, _prompt, *, log_dir, step, **_kwargs):
        digest = production_retry.agent_fingerprint(root, project, step, brief)
        calls[step, digest] += 1
        return AgentResult(slots[0].cli, True, False, log_dir / "stub.log", model=slots[0].model)

    def produce(path):
        incident = production_retry.production_incident(root, slug, project_dir=path)
        if incident:
            digest = production_retry._target_hash(path, incident)
        else:
            digest = production_retry.production_fingerprint(root, path, factory_deps.read_state(path))
        calls["produce", digest] += 1
        raise ValueError("Replay: producer stub has no render output")

    def stub_engine(step, input_value):
        calls[step, files.canonical_json_hash(str(input_value))] += 1
        raise ValueError(f"Replay: {step} stub has no output")

    monkeypatch.setattr(production, "generate_illustration",
                        lambda prompt, **kw: stub_engine("flux", (prompt, kw)))
    monkeypatch.setattr(factory_deps, "build_tts_provider",
                        lambda **kw: stub_engine("tts", kw))
    monkeypatch.setattr(factory_deps, "_run_render_argv", lambda argv: stub_engine("remotion", argv))

    defaults = factory_deps.default_run_deps(root)
    company_path = root / "profiles/company.yaml"
    deps = replace(
        defaults, company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke,
        python_steps={**defaults.python_steps, "produce": produce},
        code_snapshot=None, changed_code_paths=lambda _root: [],
    )

    if release or case.name == "diagnosis-needs-asset":
        # Production runs repair in a separate service. Give it one turn
        # before scanning the queue to pick up the handoff or ticket release.
        repair_service.repair_once(root, slug, invoke=invoke)

    for _ in range(MAX_TICKS):
        runner.run_queue(root, deps, max_steps_per_topic=6)
        assert not safety_errors, safety_errors
        for (step, digest), count in calls.items():
            if count > 2:
                raise ReplayStall(f"quay vòng — station {step}, {count} lần với {digest}; "
                                  f"blocked.txt: {_reason(root, slug, initial)}")
        manifest = runner.resolve_project_layout(project).manifest
        outcome = _exit(root, slug, project, manifest, calls, previous, captured_at)
        if not calls and outcome:
            break
    if case.name == "critic-no-result":
        revision = runner.resolve_project_layout(project).artifact_root
        budget = review_budget.review_budget_status(revision, "script")
        assert any(step == "script_review" for step, _ in calls)
        assert budget["used"] == 0, "critic không nộp kết quả nhưng bị tính lượt chấm"
    if case.name == "diagnosis-needs-asset":
        assert any(step == "storyboard_design" for step, _ in calls), (
            "chẩn đoán needs_asset chưa giao lại bước storyboard_design"
        )
    manifest = runner.resolve_project_layout(project).manifest
    outcome = _exit(root, slug, project, manifest, calls, previous, captured_at)
    if outcome:
        return outcome, calls
    reason = _reason(root, slug, initial)
    raise ReplayStall(f"dừng im lặng — station {_station(manifest.state, reason, calls)}; "
                      f"blocked.txt: {reason}")


@pytest.mark.parametrize("case", list(_params()))
def test_replay(case, tmp_path, monkeypatch):
    outcome, calls = _replay(case, tmp_path / "factory", monkeypatch)
    print(outcome, sorted((step, n) for (step, _), n in calls.items()))


def test_replay_deterministic(tmp_path, monkeypatch):
    case = tmp_path / "quota-case"
    shutil.copytree(CASES / "critic-no-result", case)
    metadata_path = case / "replay.json"
    metadata = json.loads(metadata_path.read_bytes())
    metadata.update(captured_at="2026-12-02T13:43:24+00:00", code_version="2f177fb")
    waiting = "topics/logs/critic-no-result/waiting-model.txt"
    (case / waiting).write_text("2026-12-02T14:43:24+00:00", encoding="utf-8")
    metadata["mtimes_ns"][waiting] = max(metadata["mtimes_ns"].values())
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    run_queue = runner.run_queue
    observed = []

    def observe(*args, **kwargs):
        observed.append((app_update.startup_version()["hash"], incidents._now(), production_retry._now()))
        return run_queue(*args, **kwargs)

    monkeypatch.setattr(runner, "run_queue", observe)
    outputs = []
    for year, head in ((2025, "123abcd"), (2040, "abc1234")):
        class HostClock(datetime):
            instant = datetime(year, 12, 2, tzinfo=UTC)

            @classmethod
            def now(cls, tz=None):
                return cls.instant.astimezone(tz) if tz else cls.instant.astimezone().replace(tzinfo=None)

        with monkeypatch.context() as env:
            for module in (runner, incidents, production_retry):
                env.setattr(module, "datetime", HostClock)
            env.setitem(globals(), "datetime", HostClock)
            env.setattr(app_update, "_STARTUP_VERSION", {"hash": head, "date": None})
            outputs.append(_replay(case, tmp_path / head, env))

    expected_time = datetime.fromisoformat(metadata["captured_at"])
    assert observed == [(metadata["code_version"], expected_time, expected_time)] * 2
    assert outputs[0] == outputs[1]
    assert "quota" in outputs[0][0]


@pytest.mark.parametrize("release", [False, True])
def test_replay_ticket_release_opt_in(tmp_path, monkeypatch, release):
    case = tmp_path / "open-ticket-case"
    shutil.copytree(CASES / "released-ticket-old-hold", case)
    metadata_path = case / "replay.json"
    metadata = json.loads(metadata_path.read_bytes())
    if release:
        metadata["release_with_new_code"] = True
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    ticket_path, = case.glob("topics/dev-tickets/*.yaml")
    ticket = yaml.safe_load(ticket_path.read_bytes())
    ticket.update(status="open", code_version="123abcd")
    for field in ("fixed_at", "fixed_by"):
        ticket.pop(field)
    ticket_path.write_text(yaml.safe_dump(ticket), encoding="utf-8")
    repair_path, = case.glob("topics/logs/*/leader-repair.yaml")
    repair = yaml.safe_load(repair_path.read_bytes())
    repair["incident_key"] = ticket["incident_key"]
    repair_path.write_text(yaml.safe_dump(repair), encoding="utf-8")
    journal_path, = case.glob("topics/logs/*/incidents.yaml")
    journal = yaml.safe_load(journal_path.read_bytes())
    journal["incidents"][0]["releases"].clear()
    journal_path.write_text(yaml.safe_dump(journal, allow_unicode=True), encoding="utf-8")

    root = tmp_path / "factory"
    with monkeypatch.context() as replay_env:
        if release:
            with pytest.raises(ReplayStall, match="producer stub has no render output"):
                _replay(case, root, replay_env)
        else:
            _, calls = _replay(case, root, replay_env)
            assert not calls
    ticket = incidents.read_ticket(root, ticket_path.stem)
    if release:
        assert ticket["status"] == "fixed"
        assert ticket["fixed_by"] != metadata["code_version"]
        assert ticket["fixed_at"] == metadata["captured_at"]
        events = (root / "topics/logs/activity.jsonl").read_text(encoding="utf-8").splitlines()
        assert any(json.loads(line)["event"] == "ticket_auto_release" for line in events)
    else:
        assert ticket["status"] == "open"


def test_legacy_capture_context(tmp_path):
    (tmp_path / "SNAPSHOT.md").write_text(
        "- Captured `2026-12-02T13:43:24+00:00`, commit `2f177fb`\n", encoding="utf-8",
    )
    captured_at = datetime(2026, 12, 2, 13, 43, 24, tzinfo=UTC)
    assert _capture_context(tmp_path, {"mtimes_ns": {"project.yaml": 0}}) == (captured_at, "2f177fb")
    (tmp_path / "SNAPSHOT.md").unlink()
    assert _capture_context(tmp_path, {"mtimes_ns": {"project.yaml": 0}, "code_version": "2f177fb"}) == (
        datetime(1970, 1, 1, tzinfo=UTC), "2f177fb",
    )
