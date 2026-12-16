"""Replay persisted factory inputs in a disposable, offline workspace."""

from __future__ import annotations

import datetime as dt_module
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
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest
import yaml

from healthvideo import agents, company
from healthvideo import env as hv_env
from healthvideo.agents import AgentResult
from healthvideo.company import load_company
from healthvideo.domain import (
    brand as brand_domain,
)
from healthvideo.domain import (
    script as script_domain,
)
from healthvideo.domain import (
    storyboard as storyboard_domain,
)
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.render import remotion, timing
from healthvideo.storage import files
from healthvideo.storage.queue import load_queue
from healthvideo.tts import pronunciation, vibi
from healthvideo.visuals import anatomy_library
from healthvideo.workflows import (
    app_update,
    auto_publish,
    decision,
    doctor_questions,
    factory,
    factory_deps,
    incidents,
    product_review,
    production_retry,
    repair_service,
    review_budget,
    runner,
    standards,
    storyboard_parts,
    visual_assets,
)
from healthvideo.workflows import (
    produce as production,
)

REPO = Path(__file__).resolve().parents[2]
CASES = Path(__file__).with_name("cases")
MAX_TICKS = 6
LIVE4_ASSET_CASE = 'vitamin-c-existing-asset-live4'
LIVE5_CONFERENCE_CASE = 'gaolut-conference-blank'
LIVE7_CASES = ('live7-fishbone', 'live7-vitamin-c', 'live7-hiv')
LIVE8_CASE = 'live8-vitamin-c'
LIVE9_HIV_CASE = 'live9-hiv'
LIVE9_VITAMIN_C_CASE = 'live9-vitamin-c'
LIVE9_CASES = (LIVE9_HIV_CASE, LIVE9_VITAMIN_C_CASE)
LIVE10_FISHBONE_CASE = 'live10-fishbone'
LIVE3_TICKETS = {
    "xuong-ca-produce-loop-ticket": "6f647c6fb6da",
    "hiv-credit-card-ticket": "604b61dd80c4",
    "vitamin-c-revise-product-ticket": "560108d2c7bc",
}
FINISHED = {
    WorkflowState.VIDEO_APPROVED, WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL,
    WorkflowState.TOPIC_REJECTED,
}



_AMBIENT_ENV_PREFIXES = (
    "PYH_",
    "HEALTHVIDEO_",
    "AUTOTOK_",
    "OMNIROUTE_",
    "VIBI_",
    "ELEVENLABS_",
    "TELEGRAM_",
    "YOUTUBE_",
    "NCBI_",
    "ELSEVIER_",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_",
    "CODEX_",
    "CLAUDE_",
)


class ReplayStall(AssertionError):
    """Only observed stalls may be covered by the strict baseline marks."""


def _clean_path(path: Path) -> Path:
    raw = str(path)
    if os.name == "nt" and raw.startswith("\\\\?\\"):
        return Path(raw[4:])
    return path


def _windows_path(path: Path) -> Path:
    clean = _clean_path(path)
    if os.name == "nt" and len(str(clean)) >= 240:
        return Path("\\\\?\\" + str(clean))
    return clean


def _exact_member_bytes(case: Path, key: str, raw: bytes, expected: str | None) -> bytes:
    if expected is None or sha256(raw).hexdigest() == expected:
        return raw
    lf = raw.replace(b"\r\n", b"\n")
    if sha256(lf).hexdigest() == expected:
        return lf
    crlf = lf.replace(b"\n", b"\r\n")
    if sha256(crlf).hexdigest() == expected:
        return crlf
    raise ValueError(f"{case.name}: digest mismatch for {key}")


def _restore(case: Path, root: Path) -> tuple[dict, dict[Path, tuple[str, int]]]:
    metadata = json.loads((case / "replay.json").read_bytes())
    digests = metadata.get("digests", {})
    # Older render manifests compare local renderer source. Storyboard
    # preflight also resolves the versioned MedAnim catalog's asset files.
    for source in ("video/src", "library/medanim"):
        shutil.copytree(REPO / source, _windows_path(root / source))
    stubs = {}
    for key, mtime in metadata["mtimes_ns"].items():
        target = _windows_path(root / key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if key in metadata["stubs"]:
            target.write_bytes(b"")
            digest = metadata["stubs"][key]
            os.utime(target, ns=(mtime, mtime))
            canonical = _clean_path(target.resolve())
            stubs[canonical] = (digest, target.stat().st_mtime_ns)
        else:
            source = case / metadata["stored_as"].get(key, key)
            packed = source.with_suffix(source.suffix + ".xz")
            if packed.is_file():
                raw = lzma.decompress(packed.read_bytes())
            else:
                raw = source.read_bytes()
            raw = _exact_member_bytes(case, key, raw, digests.get(key))
            target.write_bytes(raw)
            os.utime(target, ns=(mtime, mtime))
    return metadata, stubs


def _offline(monkeypatch, root: Path, stubs: dict[Path, tuple[str, int]]) -> list[str]:
    sha256_file = files.sha256_file
    safety_errors = []

    def forbidden(*_args, **_kwargs):
        safety_errors.append("Replay attempted a real subprocess or network call")
        raise RuntimeError(safety_errors[-1])

    def sha_with_stubs(path: Path) -> str:
        win_path = _windows_path(path)
        stub = stubs.get(_clean_path(win_path.resolve()))
        if stub is not None:
            stat = win_path.stat()
            if stat.st_size == 0 and stat.st_mtime_ns == stub[1]:
                return stub[0]
        return sha256_file(win_path)

    # Most workflow modules import the helper directly. Keep their normal checks
    # and substitute the measured hash only for the exact untouched replay stub.
    for name, module in list(sys.modules.items()):
        if name.startswith("healthvideo.") and getattr(module, "sha256_file", None) is sha256_file:
            monkeypatch.setattr(module, "sha256_file", sha_with_stubs)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(factory, "wake_background", lambda *_: None)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    # Equivalent safe YAML schema with faster parsing and writing of captured ledgers.
    monkeypatch.setattr(yaml, "SafeLoader", yaml.CSafeLoader)
    monkeypatch.setattr(yaml, "SafeDumper", yaml.CSafeDumper)
    monkeypatch.chdir(root)
    return safety_errors


def _hermetic_environment(monkeypatch, root: Path, metadata: dict) -> None:
    """Seal ambient HOME, env vars, caches, quota and checkout-anchored paths."""
    home = _clean_path(_windows_path(root.parent / f".replay-home-{root.name}").resolve())
    shutil.rmtree(_windows_path(home), ignore_errors=True)
    for subdir in ("AppData/Roaming", "AppData/Local", ".config", ".local/share", ".cache", ".codex"):
        _windows_path(home / subdir).mkdir(parents=True, exist_ok=True)
    for key in list(os.environ):
        upper = key.upper()
        if upper.startswith(_AMBIENT_ENV_PREFIXES) or upper in {"TZ", "HOMEDRIVE", "HOMEPATH"}:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData/Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData/Local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    monkeypatch.setattr(hv_env, "load_dotenv", lambda _path: {})

    monkeypatch.setattr(production_retry, "_CODE_HASH_CACHE", {})
    monkeypatch.setattr(agents, "REPO_ROOT", root)
    monkeypatch.setattr(agents.QuotaBook.__init__, "__defaults__", (root / agents.QUOTA_FILE,))
    monkeypatch.setattr(company, "REPO_ROOT", root)
    if (root / "profiles/company.yaml").is_file():
        monkeypatch.setattr(company, "COMPANY_PATH", root / "profiles/company.yaml")
    monkeypatch.setattr(brand_domain, "REPO_ROOT", root)
    monkeypatch.setattr(factory_deps, "REPO_ROOT", root)
    monkeypatch.setattr(product_review, "_REPO_ROOT", root)

    voice_profile = root / "profiles/voice.yaml"
    if voice_profile.is_file():
        for module in (script_domain, timing, vibi, factory_deps):
            monkeypatch.setattr(module, "VOICE_PROFILE_PATH", voice_profile)
    pron_profile = root / "profiles/pronunciation.vi.yaml"
    if pron_profile.is_file():
        monkeypatch.setattr(pronunciation, "PRONUNCIATION_PROFILE_PATH", pron_profile)
    brand_profile = root / "profiles/brand.vi.yaml"
    if brand_profile.is_file():
        for module in (visual_assets, production):
            monkeypatch.setattr(module, "BRAND_PROFILE_PATH", brand_profile)
    author_profile = root / "profiles/author-voice.vi.yaml"
    if author_profile.is_file():
        monkeypatch.setattr(production, "AUTHOR_PROFILE_PATH", author_profile)

    orig_load_library = anatomy_library.load_library
    orig_cue_actions = anatomy_library.cue_actions
    monkeypatch.setattr(
        storyboard_domain,
        "load_library",
        lambda repo: orig_load_library(root if _clean_path(Path(repo).resolve()) == REPO else repo),
    )
    monkeypatch.setattr(
        anatomy_library,
        "cue_actions",
        lambda repo, subject: orig_cue_actions(
            root if _clean_path(Path(repo).resolve()) == REPO else repo, subject,
        ),
    )

    video_hashes = {
        key.removeprefix("video/src/"): raw
        for key, (raw, _) in metadata.get("code_digests", {}).items()
        if key.startswith("video/src/")
    }
    if video_hashes:
        for anim_id, assets_dir, asset in remotion._iter_medanim_assets(root):
            rel_asset = asset.relative_to(assets_dir).as_posix()
            video_hashes[f"medanim/{anim_id}/{rel_asset}"] = files.sha256_file(_windows_path(asset))
        pinned_source_sha = files.canonical_json_hash(video_hashes)
        monkeypatch.setattr(
            remotion,
            "renderer_identity",
            lambda s=pinned_source_sha: {
                "name": "remotion",
                "package_version": "4.0.522",
                "source_sha256": s,
                "fonts_sha256": "",
            },
        )


def _capture_context(case: Path, metadata: dict) -> tuple[dt_module.datetime, str]:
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
        captured_at = dt_module.datetime.fromisoformat(stamp)
        if captured_at.tzinfo is None:
            raise ValueError(f"{case.name}: captured_at must include a time zone")
    else:
        # Checkout mtimes change on every clone. Only the stored source mtimes are useful.
        captured_at = dt_module.datetime.fromtimestamp(max(metadata["mtimes_ns"].values()) / 1e9, UTC)
    if not version:
        raise ValueError(f"{case.name}: missing captured code version")
    return captured_at.astimezone(UTC), version


def _pin_runtime(monkeypatch, captured_at: dt_module.datetime, version: str, *, release: bool) -> None:
    real_datetime = dt_module.datetime

    class ReplayDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return cls.fromtimestamp(captured_at.timestamp(), UTC).replace(tzinfo=None)
            return captured_at.astimezone(tz)

        def astimezone(self, tz=None):
            aware = self.replace(tzinfo=UTC) if self.tzinfo is None else self
            return real_datetime.astimezone(aware, UTC if tz is None else tz)

    for name, module in list(sys.modules.items()):
        attr = getattr(module, "datetime", None)
        if name.startswith("healthvideo.") and isinstance(attr, type) and issubclass(attr, real_datetime):
            monkeypatch.setattr(module, "datetime", ReplayDateTime)
    for module in (runner, repair_service, doctor_questions, review_budget, standards, factory_deps):
        monkeypatch.setattr(module, "datetime", ReplayDateTime)
    for module in (incidents, production_retry, auto_publish):
        monkeypatch.setattr(module, "_now", lambda: captured_at)

    if release:
        monkeypatch.setattr(repair_service, "_ticket_code_changed", lambda *_: True)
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
    is_win_source = bool(PureWindowsPath(source_root).drive)
    source = PureWindowsPath(source_root) if is_win_source else PurePosixPath(source_root)
    code_inputs = {
        agent: {
            str(source / key): raw
            for key, (raw, _) in metadata.get("code_digests", {}).items()
            if _fingerprint_code_input(key, include_agent_inputs=agent)
        }
        for agent in (False, True)
    }

    def collect(payload, _root, _project_dir, *, include_agent_inputs, station="produce"):
        # A checkout change must not silently spend a retry budget. The runner
        # still executes current code and hashes the project's actual inputs.
        payload.update(code_inputs[include_agent_inputs])

    def relocated(payload):
        if isinstance(payload, dict) and {"state", "step"} & payload.keys() and "files" in payload:
            remapped = {}
            for name, value in payload["files"].items():
                path = _clean_path(Path(name))
                if path.is_absolute():
                    path = _clean_path(_windows_path(path).resolve())
                if path.is_relative_to(root):
                    key = str(source / path.relative_to(root).as_posix())
                else:
                    key = name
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
        if case.name in {LIVE4_ASSET_CASE, LIVE5_CONFERENCE_CASE, *LIVE7_CASES, LIVE8_CASE, *LIVE9_CASES, LIVE10_FISHBONE_CASE} or not (case / "replay.json").is_file():
            continue
        yield pytest.param(case, id=case.name)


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
    _windows_path(root).mkdir(parents=True, exist_ok=True)
    clean_root = _clean_path(_windows_path(root).resolve())
    metadata, stubs = _restore(case, clean_root)
    captured_at, version = _capture_context(case, metadata)
    release = metadata.get("release_with_new_code", False)
    if type(release) is not bool:
        raise ValueError(f"{case.name}: release_with_new_code must be a boolean")
    _hermetic_environment(monkeypatch, clean_root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=release)
    exec_root = (
        Path("\\\\?\\" + str(clean_root))
        if os.name == "nt" and (len(str(clean_root)) >= 115
                              or case.name in {*LIVE3_TICKETS, "gao-lut-product-review-stall"})
        else clean_root
    )
    entry, = load_queue(exec_root)
    slug = entry.slug
    project = exec_root / "projects" / slug
    blocked = exec_root / "topics/logs" / slug / "blocked.txt"
    initial = blocked.read_text(encoding="utf-8").strip() if blocked.is_file() else ""
    initial = initial or "blocked.txt không có nội dung"
    manifest = runner.resolve_project_layout(project).manifest
    brief = json.dumps({"title": entry.title, "question": entry.question,
                        "doctor_note": entry.doctor_note}, sort_keys=True)
    calls: Counter[tuple[str, str]] = Counter()
    safety_errors = _offline(monkeypatch, clean_root, stubs)
    _relocate_fingerprints(monkeypatch, clean_root, metadata)
    _prepare_synthetic(case, exec_root, project, brief)
    previous = _failure_hashes(exec_root, slug, manifest.active_revision)

    invoked = []
    hiv_pending = []
    revision = runner.resolve_project_layout(project).artifact_root
    guidance_path = blocked.with_name("leader-guidance.yaml")
    old_guidance = guidance_path.read_bytes() if case.name == "vitamin-c-revise-product-ticket" else None
    hiv_original = {}
    if case.name == "hiv-credit-card-ticket":
        hiv_original = {p.name: p.read_bytes() for p in (revision / "storyboard/parts").glob("*.yaml")}
        # Captured pre-3D.24 HIV snapshot predates the 2D anatomy topic check and pre-3D.35 shot rules.
        _pin_pre_3d24_2d_anatomy(monkeypatch)
        _pin_pre_3d35_r5_shot_checks(monkeypatch)

    def invoke(slots, _prompt, *, log_dir, step, **_kwargs):
        invoked.append((step, _kwargs.get("role"), _prompt))
        if case.name == "hiv-credit-card-ticket" and step == "storyboard_design":
            pending = {
                sid for sid, status in storyboard_parts.part_status(revision).items() if status != "ok"
            }
            hiv_pending.append(pending)
            if pending == {"S89"}:
                part_path = revision / "storyboard/parts/S89.yaml"
                part = files.read_yaml(part_path)
                first, = part["shots"]
                split = {"kind": "phrase", "line_id": part["script_line_id"], "phrase": "lời khuyên y khoa"}
                first.update(kind="recap", component="StoryShot", text_windows=[])
                second = {**first, "id": "S89_SH02", "start": split}
                first["end"] = split
                part["shots"].append(second)
                part.pop("validation_error")
                part["status"] = "ok"
                files.write_yaml_atomic(part_path, part)
        digest = production_retry.agent_fingerprint(exec_root, project, step, brief)
        calls[step, digest] += 1
        return AgentResult(slots[0].cli, True, False, log_dir / "stub.log", model=slots[0].model)

    def produce(path):
        incident = production_retry.production_incident(exec_root, slug, project_dir=path)
        if incident:
            digest = production_retry._target_hash(path, incident)
        else:
            digest = production_retry.production_fingerprint(exec_root, path, factory_deps.read_state(path))
        calls["produce", digest] += 1
        if case.name == "xuong-ca-produce-loop-ticket":
            return production.produce_project(
                path, SimpleNamespace(provider_name="replay"), factory_deps._run_render_argv, dry_run=False,
                hold_for_product_review=True,
            )
        raise ValueError("Replay: producer stub has no render output")

    def stub_engine(step, input_value):
        calls[step, files.canonical_json_hash(str(input_value))] += 1
        raise ValueError(f"Replay: {step} stub has no output")

    monkeypatch.setattr(production, "generate_illustration",
                        lambda prompt, **kw: stub_engine("flux", (prompt, kw)))
    monkeypatch.setattr(factory_deps, "build_tts_provider",
                        lambda **kw: stub_engine("tts", kw))
    monkeypatch.setattr(factory_deps, "_run_render_argv", lambda argv: stub_engine("remotion", argv))

    defaults = factory_deps.default_run_deps(exec_root)
    company_path = exec_root / "profiles/company.yaml"
    deps = replace(
        defaults, company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke,
        python_steps={**defaults.python_steps, "produce": produce},
        code_snapshot=None, changed_code_paths=lambda _root: [],
    )

    if release or case.name in {"diagnosis-needs-asset", "released-ticket-old-hold"}:
        # Production runs repair in a separate service. Give it one turn
        # before scanning the queue to pick up the handoff or ticket release.
        repair_service.repair_once(exec_root, slug, invoke=invoke)
    if case.name == "vitamin-c-revise-product-ticket":
        released_action = decision.next_action(exec_root, slug, now=captured_at)
        assert released_action.step == "produce" and not released_action.forced, released_action

    for _ in range(MAX_TICKS):
        runner.run_queue(exec_root, deps, max_steps_per_topic=6)
        assert not safety_errors, safety_errors
        for (step, digest), count in calls.items():
            if count > 2:
                raise ReplayStall(f"quay vòng — station {step}, {count} lần với {digest}; "
                                  f"blocked.txt: {_reason(exec_root, slug, initial)}")
        manifest = runner.resolve_project_layout(project).manifest
        outcome = _exit(exec_root, slug, project, manifest, calls, previous, captured_at)
        if outcome and (not calls or case.name in LIVE3_TICKETS):
            break
    if case.name in LIVE3_TICKETS:
        suffix = LIVE3_TICKETS[case.name]
        assert incidents.read_ticket(exec_root, f"{slug}-{suffix}")["status"] == "fixed"
        action = decision.next_action(exec_root, slug, now=captured_at)
        if case.name == "xuong-ca-produce-loop-ticket":
            assert sum(n for (step, _), n in calls.items() if step == "produce") == 1
            assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'storyboard_director'), action
            assert action.incident is not None and action.incident.code == 'r5.presentation'
            assert action.scenes and action.shots
            assert action.ticket_id != f'{slug}-{suffix}'
            assert doctor_questions.open_question(exec_root, slug) is None
        elif case.name == "hiv-credit-card-ticket":
            assert hiv_pending == [{"S89"}], hiv_pending
            assert any(step == "storyboard_design" and role == "fixer" and "S89:" in prompt
                       for step, role, prompt in invoked)
            assert storyboard_parts.part_status(revision)["S89"] == "ok"
            assert files.read_yaml(revision / "storyboard/parts/S89.yaml")["shots"][0]["component"] == "StoryShot"
            assert all((revision / "storyboard/parts" / name).read_bytes() == raw
                       for name, raw in hiv_original.items() if name != "S89.yaml")
            runner.run_queue(exec_root, deps, max_steps_per_topic=6)
            assert hiv_pending == [{"S89"}], hiv_pending
            assert decision.next_action(exec_root, slug, now=captured_at).kind != "await_dev"
        else:
            assert runner._active_leader_guidance(exec_root, project) is None
            assert guidance_path.read_bytes() == old_guidance
            assert all("production_in_progress, library" not in prompt for _, _, prompt in invoked)
            assert [step for (step, _), n in calls.items() for _ in range(n)] == ["produce"]
            history = incidents._read_journal(blocked.with_name("holds.yaml"))["incidents"]
            assert any(
                row["incident"] and row["incident"]["station"] == "produce"
                and row["incident"]["code"] == "dispatch"
                and row["incident"]["target"]["file"] == "storyboard/storyboard.yaml"
                for row in history
            )
        assert not safety_errors, safety_errors
        assert outcome, action
        return outcome, calls
    if case.name == "gao-lut-product-review-stall":
        assert any(step == "product_review" for step, _, _ in invoked), decision.next_action(exec_root, slug)
    if case.name == "hiv":
        assert "8fe5113d601553dcf180b0081aba7349023b4fbc6e49bf0da6b5ec1f3e1a8c90" in previous["storyboard_design"]
        assert any(step == "storyboard_design" and role == "fixer" and "S89" in prompt
                   for step, role, prompt in invoked)
        assert all(role == "fixer" for step, role, _ in invoked if step == "storyboard_design")
    if (case.name == "released-ticket-old-hold" or release) and calls:
        assert sum(count for (step, _), count in calls.items() if step == "produce") == 1
        assert any(item.get("dispatched_at")
                   for row in incidents._read_journal(blocked.with_name("holds.yaml"))["incidents"]
                   for item in row["releases"] if item["why"] == "ticket_fixed")
        return "Đã dựng đúng một lượt nhờ phiếu", calls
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
    outcome = _exit(exec_root, slug, project, manifest, calls, previous, captured_at)
    if outcome:
        return outcome, calls
    reason = _reason(exec_root, slug, initial)
    raise ReplayStall(f"dừng im lặng — station {_station(manifest.state, reason, calls)}; "
                      f"blocked.txt: {reason}")


@pytest.mark.parametrize("case", list(_params()))
def test_replay(case, tmp_path, monkeypatch):
    outcome, calls = _replay(case, tmp_path / "factory", monkeypatch)
    print(outcome, sorted((step, n) for (step, _), n in calls.items()))


@pytest.mark.parametrize('can_release', [True, False], ids=['dispatch', 'ticket'])
def test_replay_vitamin_c_existing_asset_live4(tmp_path, monkeypatch, can_release):
    case = CASES / LIVE4_ASSET_CASE
    root = tmp_path / 'factory'
    metadata, stubs = _restore(case, root.resolve())
    captured_at, version = _capture_context(case, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=False)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)
    if os.name == 'nt':
        root = Path('\\\\?\\' + str(root))
    entry, = load_queue(root)
    ticket = root / 'topics/dev-tickets' / f'{entry.slug}-f91d43e4a5ce.yaml'
    observed = files.read_yaml(ticket)
    assert observed['code'] == 'decision.no_exit'
    # Reconstruct the dispatch window from the observed incident and the post-answer capture.
    ticket.unlink()
    project = root / 'projects' / entry.slug
    ledger = root / 'topics/logs' / entry.slug / 'holds.yaml'
    ledger.with_name('leader-guidance.yaml').unlink()
    question = next(row for row in doctor_questions.history(root, entry.slug) if row['id'] == 'dq-ebf49e1335bf')
    answered = incidents.incident_by_key(root, entry.slug, question['incident_key'])
    failure = replace(answered, klass='content_quality', input_hash=production_retry._target_hash(project, answered))
    assert failure.key() == observed['input_hash']
    incidents.write_blocked(ledger, failure.message, failure)
    data = files.read_yaml(ledger)
    data['repair']['phase'] = 'needs_attention'
    files.write_yaml_atomic(ledger, data)
    action = decision.next_action(root, entry.slug, now=captured_at)
    assert (action.kind, action.step) == ('run', 'repair'), action
    if not can_release:
        def fail_release(*_args):
            raise ValueError('Cần mở lại cổng y khoa.')

        monkeypatch.setattr(repair_service, '_release', fail_release)
    action = runner._queue_action(root, entry.slug, runner.RunReport(), factory_deps.default_run_deps(root),
                                  '', WorkflowState.PRODUCTION_IN_PROGRESS)
    if can_release:
        assert (action.kind, action.step, action.role) == ('run', 'revise_product', 'fixer'), action
        scenes, whole = runner._allowed_revise_product_scope(root, project)
        assert scenes == set(data['repair']['needs_asset_scenes']) and len(scenes) == 30 and not whole
    else:
        assert doctor_questions.open_question(root, entry.slug) is None
        opened_ticket, = incidents.open_tickets(root)
        assert opened_ticket['klass'] == 'content_quality'
        assert 'Cần mở lại cổng y khoa.' in opened_ticket['cause']
        assert action.kind != 'await_dev'
    assert not safety_errors, safety_errors
    assert not ticket.exists()


def test_replay_gaolut_blank_conference_answer(tmp_path, monkeypatch):
    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / LIVE5_CONFERENCE_CASE, root)
    captured_at, version = _capture_context(CASES / LIVE5_CONFERENCE_CASE, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=False)
    safety_errors = _offline(monkeypatch, root, stubs)
    if os.name == 'nt':
        root = Path('\\\\?\\' + str(root))
    entry, = load_queue(root)
    project = root / 'projects' / entry.slug
    ticket = root / 'topics/dev-tickets' / f'{entry.slug}-43562fc69171.yaml'
    observed = files.read_yaml(ticket)
    assert observed['code'] == 'conference.unresolved'
    assert observed['input_hash'] == '28dc81da9341bfab'
    assert doctor_questions.answered_for_fingerprint(root, entry.slug, observed['input_hash'])['answer']['text'] == ''
    with_legacy_ticket = decision.next_action(root, entry.slug, now=captured_at)
    # Replay the dispatch before the observed bad ticket was written.
    ticket.unlink()
    action = decision.next_action(root, entry.slug, now=captured_at)
    assert action.step == 'conference_followup', action
    assert with_legacy_ticket.step == 'conference_followup', with_legacy_ticket
    deps = factory_deps.default_run_deps(root)
    assert runner._run_topic(root, deps, entry, runner.RunReport(), once=True)
    action = decision.next_action(root, entry.slug, now=captured_at)
    assert doctor_questions.open_question(root, project.name) is None
    assert action.kind == 'await_dev' or action.role == 'storyboard_director', action
    assert not ticket.exists()
    assert not safety_errors, safety_errors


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
    for mutated in (ticket_path, repair_path, journal_path):
        rel = mutated.relative_to(case).as_posix()
        metadata.setdefault("digests", {})[rel] = sha256(mutated.read_bytes()).hexdigest()
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    root = tmp_path / "factory"
    with monkeypatch.context() as replay_env:
        if release:
            _, calls = _replay(case, root, replay_env)
            assert sum(calls.values()) == 1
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


@pytest.mark.parametrize("name", LIVE7_CASES)
def test_live7_dispatch(name, tmp_path, monkeypatch):
    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / name, root)
    _hermetic_environment(monkeypatch, root, metadata)
    now = datetime(2026, 12, 3, 13, tzinfo=UTC)
    _pin_runtime(monkeypatch, now, metadata['code_version'], release=False)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)
    if os.name == 'nt':
        root = Path('\\\\?\\' + str(root))
    entry, = load_queue(root)
    # The captures include the later operator pause. Replay the preceding dispatch.
    (root / 'topics/logs' / entry.slug / runner.PAUSED_FILE).unlink(missing_ok=True)
    action = decision.prepare_action(root, entry.slug, now=now, model_now=now)
    if name == 'live7-hiv':
        assert action.kind == 'await_dev', action
        ticket = incidents.read_ticket(root, action.ticket_id)
        assert ticket['code'] == incidents.AGENT_LOOP_CODE
        assert any('20261203T123602311180-agy.log' in item for item in ticket['evidence'])
    else:
        assert (action.kind, action.step) == ('run', 'produce'), action
        assert not (root / 'topics/logs' / entry.slug / 'leader-guidance.yaml').exists()
        assert decision.next_action(root, entry.slug, now=now, model_now=now).step != 'revise_product'
    assert not safety_errors


def test_live8_vitamin_c_ticket_replacement_replay(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from healthvideo.cli import app
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows import gate_review, visual_review

    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / LIVE8_CASE, root)
    captured_at, version = _capture_context(CASES / LIVE8_CASE, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=False)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)

    orig_copy_atomic = visual_review._copy_file_atomic
    orig_valid_png = visual_review._valid_illustration_png

    def copy_with_stubs(source: Path, destination: Path) -> None:
        src_win = _windows_path(source)
        stub = stubs.get(_clean_path(src_win.resolve()))
        orig_copy_atomic(src_win, _windows_path(destination))
        dst_win = _windows_path(destination)
        if stub is not None and src_win.stat().st_size == 0 and src_win.stat().st_mtime_ns == stub[1]:
            stubs[_clean_path(dst_win.resolve())] = (stub[0], dst_win.stat().st_mtime_ns)

    def valid_with_stubs(path: Path, width: int, height: int) -> bool:
        win_path = _windows_path(path)
        if not win_path.is_file():
            return False
        stub = stubs.get(_clean_path(win_path.resolve()))
        if stub is not None and win_path.stat().st_size == 0 and win_path.stat().st_mtime_ns == stub[1]:
            return True
        return orig_valid_png(win_path, width, height)

    monkeypatch.setattr(visual_review, '_copy_file_atomic', copy_with_stubs)
    monkeypatch.setattr(visual_review, '_valid_illustration_png', valid_with_stubs)

    exec_root = Path('\\\\?\\' + str(root)) if os.name == 'nt' else root
    entry, = load_queue(exec_root)
    slug = entry.slug
    project = exec_root / 'projects' / slug
    rev = runner.resolve_project_layout(project).artifact_root
    ticket_id = f'{slug}-729bcbdab10a'
    ticket = incidents.read_ticket(exec_root, ticket_id)
    expected_shas = {
        path: row['png'] for path, row in ticket['asset_fix_evidence'].items()
    }
    assert len(expected_shas) == 3

    manifest_path = rev / 'assets/asset-manifest.yaml'
    manifest_bytes_before = manifest_path.read_bytes()
    medical_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )
    production._ensure_v2_medical_approval_current(rev)

    # Observed live failure: official PNGs were overwritten by FLUX and candidates.yaml lost ticket_replacement_sha256.
    before_candidates = files.read_yaml(rev / visual_review.CANDIDATES)
    assert all('ticket_replacement_sha256' not in a for a in before_candidates['assets'])
    assert all(visual_review.sha256_file(rev / path) != sha for path, sha in expected_shas.items())

    # Remove old archived candidate folders for round-0 replacements to force lookup from cache/flux-retry/.
    for slot in ('asset-03', 'asset-04', 'asset-05'):
        shutil.rmtree(_windows_path(rev / 'reviews/visual' / slot), ignore_errors=True)

    # Requeue assets via CLI using ticket evidence + cache/flux-retry/.
    cli = CliRunner()
    res = cli.invoke(app, ['ticket', 'requeue-assets', ticket_id, '--root', str(exec_root)])
    assert res.exit_code == 0, res.output

    board = Storyboard.model_validate(
        files.read_yaml(rev / 'storyboard/storyboard.yaml'),
        context={'allow_legacy_render_parity': True},
    )
    manifest = load_asset_manifest(manifest_path)

    def forbid_flux(*_args, **_kwargs):
        pytest.fail('FLUX must not run when ticket replacement is valid')

    data = visual_review.ensure_candidates(rev, board, manifest, generate=forbid_flux)
    for asset in data['assets']:
        want = expected_shas[asset['path']]
        assert asset.get('ticket_replacement_sha256') == want
        assert [c['sha256'] for c in asset['candidates']] == [want]
        assert visual_review.sha256_file(rev / asset['path']) == want

    monkeypatch.setattr(production, 'generate_illustration', forbid_flux)
    monkeypatch.setattr(
        production, 'validate_illustration_png',
        lambda p, w, h: None if valid_with_stubs(p, w, h) else pytest.fail(f'invalid png {p}'),
    )
    rights = production._prepare_illustrations(rev, board, manifest, generate=True)
    assert {r.path: r.sha256 for r in rights} == expected_shas
    rights_dry = production._prepare_illustrations(rev, board, manifest, generate=False)
    assert {r.path: r.sha256 for r in rights_dry} == expected_shas

    # Overwrite official PNGs again AND trigger a recipe/scene change: replacement mark and SHA backup must survive.
    for path in expected_shas:
        overwritten = _windows_path(rev / path)
        overwritten.write_bytes(b'overwritten-by-stale-step')
    first_scene = board.scenes[0].model_copy(update={'narration': board.scenes[0].narration + ' (chỉnh nhịp)'})
    changed_board = board.model_copy(update={'scenes': (first_scene, *board.scenes[1:])})

    data_after_change = visual_review.ensure_candidates(rev, changed_board, manifest, generate=forbid_flux)
    for asset in data_after_change['assets']:
        want = expected_shas[asset['path']]
        assert asset.get('ticket_replacement_sha256') == want
        assert [c['sha256'] for c in asset['candidates']] == [want]
        assert visual_review.sha256_file(rev / asset['path']) == want

    # Medical gate hashes and asset-manifest.yaml remain 100% untouched (except our synthetic changed_board in memory).
    assert manifest_path.read_bytes() == manifest_bytes_before
    assert gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    ) == medical_hashes_before
    production._ensure_v2_medical_approval_current(rev)

    action = decision.prepare_action(exec_root, slug, now=captured_at, model_now=captured_at)
    assert (action.kind, action.step) == ('run', 'produce'), action
    assert not safety_errors, safety_errors


def _pin_pre_3d24_2d_anatomy(monkeypatch) -> None:
    from healthvideo.domain import quality_standards
    from healthvideo.render import quality as render_quality

    orig = quality_standards.scene_anatomy_topic_findings

    def _legacy_3d_only(scene, *, repo=None, include_2d=False, topic_domains=None):
        return orig(scene, repo=repo, include_2d=False, topic_domains=topic_domains)

    monkeypatch.setattr(quality_standards, "scene_anatomy_topic_findings", _legacy_3d_only)
    monkeypatch.setattr(render_quality, "scene_anatomy_topic_findings", _legacy_3d_only)


def _pin_pre_3d35_r5_shot_checks(monkeypatch) -> None:
    from healthvideo.domain import quality_standards

    monkeypatch.setattr(quality_standards, "scene_r5_shot_findings", lambda *_a, **_kw: [])
    monkeypatch.setattr(quality_standards, "illustration_integrity_findings", lambda *_a, **_kw: [])
    monkeypatch.setattr(quality_standards, "render_input_presentation_findings", lambda *_a, **_kw: [])


def _pin_pre_3d44_render_aware_d1(monkeypatch) -> None:
    """Pin pre-3D.44 D1 text counting for historical snapshots captured before PresentationPage."""
    from healthvideo.render import quality as render_quality

    def _legacy_d1_segments(resolved, denominator):
        segments = []
        for scene in resolved.scenes:
            for shot in scene.resolved_shots:
                for window in shot.text_windows:
                    if window.kind not in {"label", "scale_bar"}:
                        ws = scene.start_frame + window.start_frame
                        we = scene.start_frame + window.end_frame
                        if 0 <= ws < we <= denominator:
                            segments.append(
                                render_quality.ScreenTextSegment(f"window:{window.kind}", (scene.id,), ws, we)
                            )
        return segments

    monkeypatch.setattr(render_quality, "_screen_text_only_segments_from_resolved", _legacy_d1_segments)


def _pin_pre_3d52_motion_estimate(monkeypatch) -> None:
    """Pin pre-3D.52 motion estimate for historical snapshots captured before PresentationPage."""
    from healthvideo.render import motion_estimate

    monkeypatch.setattr(motion_estimate, "motion_findings", lambda *_a, **_kw: [])


def test_live9_hiv_mascot_pose_unlock_and_assemble(tmp_path, monkeypatch):
    import importlib

    importlib.import_module('healthvideo.assets')
    importlib.import_module('healthvideo.domain.asset_manifest')
    from healthvideo.workflows import draft, storyboard_design, voice_preview

    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / LIVE9_HIV_CASE, root)
    captured_at, version = _capture_context(CASES / LIVE9_HIV_CASE, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=True)
    # Captured pre-3D.24 HIV snapshot predates 2D anatomy, 3D.35 shot rules, 3D.44 PresentationPage D1, and 3D.52 motion.
    _pin_pre_3d24_2d_anatomy(monkeypatch)
    _pin_pre_3d35_r5_shot_checks(monkeypatch)
    _pin_pre_3d44_render_aware_d1(monkeypatch)
    _pin_pre_3d52_motion_estimate(monkeypatch)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)
    monkeypatch.setattr(draft, 'validate_render_inputs', lambda *_a, **_kw: [])
    exec_root = Path('\\\\?\\' + str(root)) if os.name == 'nt' else root
    # FX.12 checks the full staged path. Charge the captured checkout prefix, not pytest's temp tree.
    prefix_delta = len(str(exec_root.resolve())) - len(metadata['source_root'])
    monkeypatch.setattr(production, 'MAX_STAGED_PATH', production.MAX_STAGED_PATH + prefix_delta)

    entry, = load_queue(exec_root)
    slug = entry.slug
    project = exec_root / 'projects' / slug
    rev = runner.resolve_project_layout(project).artifact_root
    measured_line_ms = {
        part['script_line_id']: max(1, round((part['duration_frames'] - timing.PAD_FRAMES) * 1000 / 30))
        for p in sorted((rev / 'storyboard/parts').glob('*.yaml'))
        if (part := files.read_yaml(p)).get('script_line_id')
    }
    monkeypatch.setattr(voice_preview, 'draft_line_ms', lambda _proj, _script: measured_line_ms)
    ticket_id = f'{slug}-c571921c8823'

    # Pre-fix captured state: open agent_loop ticket, S30 locked in parts ('ok', no mascot_pose),
    # and parts-validation.yaml carried target.scene=None.
    captured_ticket = incidents.read_ticket(exec_root, ticket_id)
    assert captured_ticket['status'] == 'open'
    assert captured_ticket['code'] == incidents.AGENT_LOOP_CODE
    assert captured_ticket['target']['scene'] is None
    assert 'Scene S30 (đầu chương CH02)' in captured_ticket['cause']
    s30_before = files.read_yaml(rev / 'storyboard/parts/S30.yaml')
    assert s30_before.get('mascot_pose') is None
    assert s30_before.get('status') == 'ok'
    verified_parts = files.read_yaml(rev / 'storyboard/parts-checkpoint.yaml')['verified_parts']
    assert 'S30' in verified_parts
    assert files.read_yaml(rev / 'storyboard/parts-validation.yaml')['incident']['target']['scene'] is None
    locked_line = storyboard_parts.prompt_context(rev).split('Cảnh đã khoá, không sửa: ')[1].splitlines()[0]
    assert locked_line.split(', ') == verified_parts

    original_parts = {
        p.name: p.read_bytes() for p in sorted((rev / 'storyboard/parts').glob('*.yaml'))
    }

    # Auto-release the agent_loop ticket under new code.
    repair_service.repair_once(exec_root, slug, invoke=lambda *a, **kw: pytest.fail('no diagnosis invoke'))
    assert incidents.read_ticket(exec_root, ticket_id)['status'] == 'fixed'

    # ScaleChain actions outside CUE_ACTIONS still block assembly. Since FX.5 the
    # StoryShot share is advisory, so scenes flagged only for share stay locked.
    expected_action_cue = {
        'S09', 'S10', 'S11', 'S12', 'S14', 'S15', 'S16', 'S17', 'S18', 'S19',
        'S30', 'S31', 'S32', 'S33', 'S34', 'S35', 'S36', 'S37', 'S39',
    }
    expected_pending = {'S30'} | expected_action_cue

    observed_pending: list[set[str]] = []
    observed_prompts: list[tuple[str, str]] = []

    def invoke(slots, prompt, *, log_dir, step, role=None, **_kwargs):
        if step == 'storyboard_design':
            pending = {
                sid for sid, st in storyboard_parts.part_status(rev).items() if st != 'ok'
            }
            observed_pending.append(pending)
            observed_prompts.append((role, prompt))
            validation = files.read_yaml(rev / 'storyboard/parts-validation.yaml')
            findings = validation['incident']['details']['findings']
            assert {(row['rule'], sid) for row in findings for sid in row['scenes']} == {
                ('style_a.mascot_pose', 'S30'),
                *(('component.ScaleChain.action_cue', sid) for sid in expected_action_cue),
            }
            assert pending == expected_pending
            assert 'S30' in pending and 'S01' not in pending
            locked_line = prompt.split('Cảnh đã khoá, không sửa: ')[1].splitlines()[0]
            assert 'S30' not in locked_line.split(', ')
            assert 'S01' in locked_line.split(', ')
            assert set(locked_line.split(', ')) == set(verified_parts) - expected_pending
            # Agent fixes S30 (mascot_pose + ScaleChain cue), resolves the other invalid cues,
            # and attempts an out-of-scope edit on locked S01.
            for sid in sorted(expected_pending):
                part_path = rev / f'storyboard/parts/{sid}.yaml'
                part = files.read_yaml(part_path)
                part.pop('validation_error', None)
                if sid == 'S30':
                    part['mascot_pose'] = 'explain'
                if sid in expected_action_cue:
                    for shot in part.get('shots') or ():
                        if shot.get('component') == 'ScaleChain':
                            shot['actions'] = []
                part['status'] = 'ok'
                files.write_yaml_atomic(part_path, part)
            s01_path = rev / 'storyboard/parts/S01.yaml'
            s01_path.write_bytes(original_parts['S01.yaml'] + b'# unauthorized edit\n')
        return AgentResult(slots[0].cli, True, False, log_dir / f'{step}.log', model=slots[0].model)

    defaults = factory_deps.default_run_deps(exec_root)
    company_path = exec_root / 'profiles/company.yaml'
    deps = replace(
        defaults,
        company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke,
        code_snapshot=None,
        changed_code_paths=lambda _root: [],
    )
    runner.run_queue(exec_root, deps, max_steps_per_topic=1)

    assert observed_pending == [expected_pending]
    assert observed_prompts and observed_prompts[0][0] == 'fixer'
    s30_after = files.read_yaml(rev / 'storyboard/parts/S30.yaml')
    assert s30_after.get('mascot_pose') == 'explain'
    assert s30_after.get('status') == 'ok'
    assert 'validation_error' not in s30_after
    # Every locked part (including S01 where an unauthorized edit was attempted) stays untouched.
    assert all(
        (rev / 'storyboard/parts' / name).read_bytes() == raw
        for name, raw in original_parts.items()
        if name.removesuffix('.yaml') not in expected_pending
    )
    board = files.read_yaml(rev / 'storyboard/storyboard.yaml')
    s30_board = next(scene for scene in board['scenes'] if scene['id'] == 'S30')
    assert s30_board.get('mascot_pose') == 'explain'
    assert not (rev / 'storyboard/parts-validation.yaml').exists()
    assert storyboard_design.storyboard_failure(project) is None
    assert not safety_errors, safety_errors


@pytest.mark.parametrize('art_decision', ['select', 'reject'])
def test_live9_vitamin_c_replacement_visual_review_and_exhaustion(tmp_path, monkeypatch, art_decision):
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows import gate_review, holds, visual_review

    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / LIVE9_VITAMIN_C_CASE, root)
    captured_at, version = _capture_context(CASES / LIVE9_VITAMIN_C_CASE, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=False)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)

    orig_copy_atomic = visual_review._copy_file_atomic
    orig_valid_png = visual_review._valid_illustration_png

    def copy_with_stubs(source: Path, destination: Path) -> None:
        src_win = _windows_path(source)
        stub = stubs.get(_clean_path(src_win.resolve()))
        orig_copy_atomic(src_win, _windows_path(destination))
        dst_win = _windows_path(destination)
        if stub is not None and src_win.stat().st_size == 0 and src_win.stat().st_mtime_ns == stub[1]:
            stubs[_clean_path(dst_win.resolve())] = (stub[0], dst_win.stat().st_mtime_ns)

    def valid_with_stubs(path: Path, width: int, height: int) -> bool:
        win_path = _windows_path(path)
        if not win_path.is_file():
            return False
        stub = stubs.get(_clean_path(win_path.resolve()))
        if stub is not None and win_path.stat().st_size == 0 and win_path.stat().st_mtime_ns == stub[1]:
            return True
        return orig_valid_png(win_path, width, height)

    monkeypatch.setattr(visual_review, '_copy_file_atomic', copy_with_stubs)
    monkeypatch.setattr(visual_review, '_valid_illustration_png', valid_with_stubs)

    exec_root = Path('\\\\?\\' + str(root)) if os.name == 'nt' else root
    entry, = load_queue(exec_root)
    slug = entry.slug
    project = exec_root / 'projects' / slug
    rev = runner.resolve_project_layout(project).artifact_root
    no_exit_ticket_id = f'{slug}-f91d43e4a5ce'

    # Pre-fix captured state: erroneous no_exit ticket + stale repair needs_attention
    # while replacement candidates + contact sheets are ready for visual_review.
    captured_ticket = incidents.read_ticket(exec_root, no_exit_ticket_id)
    assert captured_ticket['status'] == 'open'
    assert captured_ticket['code'] == 'decision.no_exit'
    assert captured_ticket['cause'].startswith('needs_asset.visual_exhausted: S01, S02, S08')
    repair_before = holds.read_repair(holds.path_for(exec_root, slug))
    assert repair_before.get('phase') == 'needs_attention'
    assert len(repair_before.get('needs_asset_scenes', ())) == 30
    assert visual_review.review_pending(project)
    assert visual_review.has_pending_replacements(rev)

    manifest_path = rev / 'assets/asset-manifest.yaml'
    manifest_bytes_before = manifest_path.read_bytes()
    medical_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )

    # Also verify that even with a stale needs_asset.visual_exhausted production hold on disk
    # (the exact 00:38:53Z window), next_action routes to visual_review instead of no_exit.
    holds_path = holds.path_for(exec_root, slug)
    stale_inc = incidents.incident_by_key(exec_root, slug, captured_ticket['input_hash'])
    assert stale_inc is not None and stale_inc.code == 'needs_asset.visual_exhausted'
    holds.set_section(holds_path, 'production', {
        'fingerprint': stale_inc.key(),
        'kind': 'validation',
        'attempts': 7,
        'reason': stale_inc.message,
        'retry_after': None,
        'incident': {
            'revision': stale_inc.revision, 'station': stale_inc.station, 'code': stale_inc.code,
            'target': {'file': stale_inc.target.file, 'scene': None, 'shot': None, 'clip': None, 'field': None},
            'input_hash': stale_inc.input_hash, 'klass': stale_inc.klass, 'message': stale_inc.message,
            'evidence': list(stale_inc.evidence), 'details': None,
        },
        'observed_hash': stale_inc.input_hash,
    })

    action = decision.next_action(exec_root, slug, now=captured_at, model_now=captured_at)
    assert (action.kind, action.step, action.role) == ('run', 'visual_review', 'art_director'), action

    assert repair_service.repair_once(exec_root, slug) == 'idle'
    assert incidents.read_ticket(exec_root, no_exit_ticket_id)['status'] == 'obsolete'
    assert 'phase' not in holds.read_repair(holds_path)
    holds.set_section(holds_path, 'production', None)

    invoked_steps: list[tuple[str, str]] = []

    def invoke(slots, _prompt, *, log_dir, step, role=None, **_kwargs):
        invoked_steps.append((step, role))
        if step == 'visual_review':
            cands = files.read_yaml(rev / visual_review.CANDIDATES)
            cand_sha = visual_review.sha256_file(rev / visual_review.CANDIDATES)
            sheets = [s['path'] for s in cands.get('contact_sheets', ())]
            inspected = sorted({
                *sheets,
                *(c['path'] for a in cands['assets'] for c in a['candidates']),
            })
            scenes_rows = []
            for asset in cands['assets']:
                cand_path = asset['candidates'][0]['path']
                for sc in asset['scenes']:
                    if art_decision == 'select':
                        scenes_rows.append({
                            'scene': sc,
                            'decision': 'select',
                            'selected': cand_path,
                            'reason': 'Hình thay thế khớp phong cách phẳng PYH.',
                            'layout_issues': [],
                        })
                    else:
                        scenes_rows.append({
                            'scene': sc,
                            'decision': 'reject',
                            'selected': None,
                            'reason': 'Ảnh thay thế vẫn lệch bố cục.',
                            'layout_issues': ['style_palette: nền chưa đúng off-white'],
                            'new_prompt': 'Flat matte off-white vector composition without gradients or shadows.',
                        })
            files.write_yaml_atomic(rev / visual_review.REPORT, {
                'candidate_index_sha256': cand_sha,
                'inspected_images': inspected,
                'passed': art_decision == 'select',
                'scenes': scenes_rows,
            })
        return AgentResult(slots[0].cli, True, False, log_dir / f'{step}.log', model=slots[0].model)

    def produce_stub(path: Path):
        from healthvideo.visuals import flux

        board = Storyboard.model_validate(
            files.read_yaml(rev / 'storyboard/storyboard.yaml'),
            context={'allow_legacy_render_parity': True},
        )
        manifest = load_asset_manifest(manifest_path)
        visual_review.ensure_candidates(
            rev, board, manifest,
            provider=flux,  # Recorded pre-3D.53 candidate review.
            generate=lambda *a, **kw: pytest.fail('FLUX must not run during replacement review'),
        )

    defaults = factory_deps.default_run_deps(exec_root)
    company_path = exec_root / 'profiles/company.yaml'
    deps = replace(
        defaults,
        company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke,
        python_steps={**defaults.python_steps, 'produce': produce_stub},
        code_snapshot=None,
        changed_code_paths=lambda _root: [],
    )

    runner.run_queue(exec_root, deps, max_steps_per_topic=1)
    assert invoked_steps == [('visual_review', 'art_director')]

    if art_decision == 'select':
        assert visual_review.review_complete(rev)
        assert not incidents.open_tickets(exec_root)
        assert doctor_questions.open_question(exec_root, slug) is None
    else:
        runner.run_queue(exec_root, deps, max_steps_per_topic=1)
        after = decision.next_action(exec_root, slug, now=captured_at, model_now=captured_at)
        assert doctor_questions.open_question(exec_root, slug) is None
        assert not any(t.get('klass') == 'code_defect' for t in incidents.open_tickets(exec_root))
        assert after.kind != 'await_dev' and after.step in {'revise_product', 'repair'}, after

    assert manifest_path.read_bytes() == manifest_bytes_before
    assert gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    ) == medical_hashes_before
    production._ensure_v2_medical_approval_current(rev)
    assert not safety_errors, safety_errors


def _restore_live10_fishbone_revise_product(tmp_path: Path, monkeypatch):
    from healthvideo.workflows import holds

    root = (tmp_path / 'factory').resolve()
    metadata, stubs = _restore(CASES / LIVE10_FISHBONE_CASE, root)
    captured_at, version = _capture_context(CASES / LIVE10_FISHBONE_CASE, metadata)
    _hermetic_environment(monkeypatch, root, metadata)
    _pin_runtime(monkeypatch, captured_at, version, release=False)
    # Captured pre-3D.44 fishbone snapshot predates 3D.35/3D.42/3D.44/3D.52 presentation checks.
    _pin_pre_3d35_r5_shot_checks(monkeypatch)
    _pin_pre_3d44_render_aware_d1(monkeypatch)
    _pin_pre_3d52_motion_estimate(monkeypatch)
    safety_errors = _offline(monkeypatch, root, stubs)
    _relocate_fingerprints(monkeypatch, root, metadata)
    exec_root = Path('\\\\?\\' + str(root)) if os.name == 'nt' else root

    entry, = load_queue(exec_root)
    slug = entry.slug
    project = exec_root / 'projects' / slug
    rev = runner.resolve_project_layout(project).artifact_root
    logs = exec_root / 'topics/logs' / slug

    # Remove the later-opened ticket (02:56Z) and clear ticket/block holds so the workspace
    # replays the 01:18Z-02:55Z revise_product state with active repair-needs-asset guidance.
    (exec_root / 'topics/dev-tickets' / f'{slug}-075104f7c4fa.yaml').unlink()
    holds_path = holds.path_for(exec_root, slug)
    holds.set_section(holds_path, 'dispatch', None)
    holds.set_section(holds_path, 'block', None)
    holds.set_section(holds_path, 'production', None)
    repair_rec = holds.read_repair(holds_path)
    repair_rec.pop('dev_ticket', None)
    repair_rec.pop('attention_reason', None)
    repair_rec['phase'] = 'retry_requested'
    holds.write_repair(holds_path, repair_rec)
    (logs / 'blocked.txt').unlink(missing_ok=True)
    return exec_root, slug, project, rev, logs, captured_at, safety_errors


def test_live10_fishbone_replacement_succeeds_and_produce_advances(tmp_path, monkeypatch):
    from healthvideo.assets import referenced_storyboard_assets
    from healthvideo.domain.asset_manifest import load_asset_manifest
    from healthvideo.domain.storyboard import Storyboard
    from healthvideo.workflows import gate_review, visual_review

    exec_root, _slug, project, rev, logs, _captured_at, safety_errors = _restore_live10_fishbone_revise_product(
        tmp_path, monkeypatch,
    )
    guide = files.read_yaml(logs / 'leader-guidance.yaml')
    assert guide['source'] == 'repair-needs-asset'
    assert guide['step'] == 'revise_product'
    candidates_before = files.read_yaml(rev / visual_review.CANDIDATES)
    assert all(asset.get('needs_asset') for asset in candidates_before['assets'])

    manifest_path = rev / 'assets/asset-manifest.yaml'
    manifest_bytes_before = manifest_path.read_bytes()
    medical_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )

    assigned_scenes = list(guide['scenes'])
    assert len(assigned_scenes) == 17
    invoked_steps: list[tuple[str, str | None]] = []
    checked_repair_calls: list[bool] = []
    produce_calls: list[Path] = []

    orig_check_repair = product_review.check_repair

    def spy_check_repair(proj: Path, before: dict[str, bytes], *, guidance_brief: str | None = None) -> None:
        orig_check_repair(proj, before, guidance_brief=guidance_brief)
        checked_repair_calls.append(True)

    monkeypatch.setattr(product_review, 'check_repair', spy_check_repair)

    def invoke(slots, _prompt, *, log_dir, step, role=None, **_kwargs):
        invoked_steps.append((step, role))
        sb_path = rev / 'storyboard/storyboard.yaml'
        before_bytes = sb_path.read_bytes()
        replaced_bytes, count = re.subn(
            rb'  - path: assets/illustrations/(?:dining-table-rice|clinic-visit-desk)\.png\r?\n'
            rb'    role: whiteboard\r?\n(?:    pose: null\r?\n)?',
            b'',
            before_bytes,
        )
        assert count == len(assigned_scenes)
        sb_path.write_bytes(replaced_bytes)
        return AgentResult(slots[0].cli, True, False, log_dir / f'{step}.log', model=slots[0].model)

    def produce_stub(path: Path) -> None:
        produce_calls.append(path)
        board = Storyboard.model_validate(
            files.read_yaml(rev / 'storyboard/storyboard.yaml'),
            context={'allow_legacy_render_parity': True},
        )
        manifest = load_asset_manifest(manifest_path)
        referenced_storyboard_assets(
            rev, board, visual_review.manifest_for_storyboard(rev, board, manifest),
        )
        visual_review.ensure_candidates(
            rev, board, manifest,
            generate=lambda *a, **kw: pytest.fail('FLUX must not run after replacing exhausted illustrations'),
        )

    defaults = factory_deps.default_run_deps(exec_root)
    company_path = exec_root / 'profiles/company.yaml'
    deps = replace(
        defaults,
        company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke,
        python_steps={**defaults.python_steps, 'produce': produce_stub},
        code_snapshot=None,
        changed_code_paths=lambda _root: [],
    )

    runner.run_queue(exec_root, deps, max_steps_per_topic=1)

    assert invoked_steps == [('revise_product', 'fixer')]
    assert checked_repair_calls == [True]
    assert produce_calls == [project]
    assert (rev / visual_review.RETIRED_NEEDS_ASSETS).is_file()
    assert not (rev / visual_review.CANDIDATES).exists()
    assert not incidents.open_tickets(exec_root)
    assert manifest_path.read_bytes() == manifest_bytes_before
    medical_hashes_after = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )
    assert {k: v for k, v in medical_hashes_after.items() if k != 'storyboard/storyboard.yaml'} == {
        k: v for k, v in medical_hashes_before.items() if k != 'storyboard/storyboard.yaml'
    }
    production._ensure_v2_medical_approval_current(rev)
    assert not safety_errors, safety_errors


def test_live10_fishbone_no_change_and_scope_expansion_open_dev_ticket(tmp_path, monkeypatch):
    from healthvideo.workflows import gate_review, holds

    # Sub-scenario A: scope-expansion no_change on active repair-needs-asset guidance
    exec_root, slug, _project, rev, _logs, captured_at, safety_errors = _restore_live10_fishbone_revise_product(
        tmp_path / 'scope', monkeypatch,
    )
    manifest_path = rev / 'assets/asset-manifest.yaml'
    manifest_bytes_before = manifest_path.read_bytes()
    medical_hashes_before = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )

    invoke_calls: list[str] = []
    produce_calls: list[Path] = []

    def invoke_scope_expansion(slots, _prompt, *, log_dir, step, **_kwargs):
        invoke_calls.append(step)
        log_path = log_dir / f'{step}.log'
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            'tokens used\n'
            '40,087\n'
            'Tệp đã sửa: Không có. Trả điều phối viên: thay hai ảnh ở đủ 17 cảnh sẽ khiến '
            'hai mục trong assets/asset-manifest.yaml:3 mất tham chiếu. '
            'Cần mở phạm vi sửa đồng thời storyboard và manifest.\n',
            encoding='utf-8',
        )
        return AgentResult(slots[0].cli, True, False, log_path, model=slots[0].model)

    defaults = factory_deps.default_run_deps(exec_root)
    company_path = exec_root / 'profiles/company.yaml'
    deps = replace(
        defaults,
        company=load_company(company_path) if company_path.is_file() else defaults.company,
        invoke=invoke_scope_expansion,
        python_steps={**defaults.python_steps, 'produce': lambda p: produce_calls.append(p)},
        code_snapshot=None,
        changed_code_paths=lambda _root: [],
    )

    runner.run_queue(exec_root, deps, max_steps_per_topic=1)

    assert invoke_calls == ['revise_product']
    assert produce_calls == []
    ledger = runner.read_fix_ledger(exec_root, slug)
    assert ledger[-1]['outcome'] == 'no_change'
    assert doctor_questions.open_question(exec_root, slug) is None
    action = decision.next_action(exec_root, slug, now=captured_at, model_now=captured_at)
    assert action.kind != 'await_dev'
    opened_ticket, = incidents.open_tickets(exec_root)
    assert opened_ticket['klass'] == 'content_quality'
    assert 'storyboard' in opened_ticket['cause']
    assert manifest_path.read_bytes() == manifest_bytes_before
    medical_hashes_after = gate_review.hash_reviewed_artifacts(
        gate_review.medical_reviewed_paths(rev), revision_root=rev,
    )
    assert {k: v for k, v in medical_hashes_after.items() if k != 'storyboard/storyboard.yaml'} == {
        k: v for k, v in medical_hashes_before.items() if k != 'storyboard/storyboard.yaml'
    }
    production._ensure_v2_medical_approval_current(rev)
    assert not safety_errors, safety_errors

    # Sub-scenario B: silent no_change (without scope-expansion wording, non-asset guidance)
    # records no_change (never accepted) and stops with ask_doctor at N=3.
    exec_root_b, slug_b, _project_b, rev_b, logs_b, captured_b, safety_b = _restore_live10_fishbone_revise_product(
        tmp_path / 'silent', monkeypatch,
    )
    (logs_b / 'leader-guidance.yaml').unlink(missing_ok=True)
    files.write_yaml_atomic(
        logs_b / 'leader-guidance.yaml',
        {
            'guidance_version': 1,
            'revision': '002',
            'role': 'editor',
            'step': 'revise_product',
            'source': 'repair',
            'scenes': ['S01'],
            'brief': 'Chỉnh lại nhịp trình bày cảnh S01.',
            'at': captured_b.isoformat(),
        },
    )
    files.write_yaml_atomic(runner.fix_ledger_path(exec_root_b, slug_b), {'version': 1, 'entries': []})

    silent_calls: list[str] = []
    silent_produce: list[Path] = []

    def invoke_silent_no_change(slots, _prompt, *, log_dir, step, **_kwargs):
        silent_calls.append(step)
        log_path = log_dir / f'{step}-{len(silent_calls)}.log'
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            'tokens used\n512\nTệp đã sửa: Không có. Vẫn chưa đổi được nhịp cảnh S01.\n',
            encoding='utf-8',
        )
        return AgentResult(slots[0].cli, True, False, log_path, model=slots[0].model)

    defaults_b = factory_deps.default_run_deps(exec_root_b)
    company_b = exec_root_b / 'profiles/company.yaml'
    deps_b = replace(
        defaults_b,
        company=load_company(company_b) if company_b.is_file() else defaults_b.company,
        invoke=invoke_silent_no_change,
        python_steps={**defaults_b.python_steps, 'produce': lambda p: silent_produce.append(p)},
        code_snapshot=None,
        changed_code_paths=lambda _root: [],
    )

    for turn in range(1, 4):
        if turn > 1:
            holds.set_section(holds.path_for(exec_root_b, slug_b), 'production', None)
            files.write_yaml_atomic(
                logs_b / 'leader-guidance.yaml',
                {
                    'guidance_version': 1,
                    'revision': '002',
                    'role': 'editor',
                    'step': 'revise_product',
                    'source': 'repair',
                    'scenes': ['S01'],
                    'brief': f'Chỉnh lại nhịp trình bày cảnh S01 (vòng {turn}).',
                    'at': (captured_b + timedelta(seconds=turn)).isoformat(),
                },
            )
            pr_log_path = rev_b / product_review.LOG
            pr_log = files.read_yaml(pr_log_path)
            if pr_log.get('rounds'):
                pr_log['rounds'][-1].pop('fix_attempted', None)
                pr_log['rounds'][-1].pop('fix_attempts', None)
                files.write_yaml_atomic(pr_log_path, pr_log)
        runner.run_queue(exec_root_b, deps_b, max_steps_per_topic=1)
        ledger_b = runner.read_fix_ledger(exec_root_b, slug_b)
        assert len(ledger_b) == turn
        assert all(row['outcome'] == 'no_change' for row in ledger_b)
        assert all(row['outcome'] != 'accepted' for row in ledger_b)
        if turn < 3:
            assert doctor_questions.open_question(exec_root_b, slug_b) is None

    assert len(silent_calls) == 3
    assert len(silent_produce) == 2
    assert doctor_questions.open_question(exec_root_b, slug_b) is None
    action_b = decision.next_action(exec_root_b, slug_b, now=captured_b, model_now=captured_b)
    assert action_b.kind == 'await_dev'
    assert incidents.read_ticket(exec_root_b, action_b.ticket_id)['status'] == 'open'
    assert not safety_b, safety_b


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


def test_replay_hermetic_across_roots_and_homes(tmp_path, monkeypatch):
    home_a = tmp_path / "poisoned-home-alpha"
    (home_a / ".codex/pyh").mkdir(parents=True)
    (home_a / ".codex/pyh/omniroute-key").write_text("leaked-omniroute-key\n", encoding="utf-8")
    (home_a / ".omniroute").mkdir(parents=True)
    (home_a / ".omniroute/config.json").write_text('{"port": 20128}\n', encoding="utf-8")
    (home_a / ".healthvideo").mkdir(parents=True)
    (home_a / ".healthvideo/approver-pin.json").write_text('{"pin": "leaked"}\n', encoding="utf-8")
    (home_a / "agent-quota.yaml").write_text(
        "version: 1\nentries:\n  - cli: codex\n    model: '*'\n    resting_until: '2099-01-01T00:00:00+00:00'\n"
        "    reason: host quota leak\n",
        encoding="utf-8",
    )
    home_b = tmp_path / "clean-home-bravo"
    home_b.mkdir(parents=True)

    environments = (
        (
            tmp_path / "short-a" / "ws",
            home_a,
            {
                "VIBI_API_KEY": "IncidentError",
                "PYH_AGENT_IDLE_TIMEOUT_S": "5",
                "TZ": "America/Los_Angeles",
            },
        ),
        (
            tmp_path / "bravo-nested" / "ws-two",
            home_b,
            {
                "ELEVENLABS_API_KEY": "needs_asset",
                "HEALTHVIDEO_TTS_PYTHON": str(home_b / "missing-python"),
                "TZ": "Asia/Tokyo",
            },
        ),
    )

    orig_retry_status = runner.agent_retry_status
    hiv_runs = []
    dispatch_runs = []
    for root_dir, fake_home, extra_env in environments:
        seen_fingerprints: list[tuple[str, str]] = []

        def spy_retry_status(r, project_dir, step, fingerprint, _seen=seen_fingerprints, **kwargs):
            _seen.append((step, fingerprint))
            return orig_retry_status(r, project_dir, step, fingerprint, **kwargs)

        with monkeypatch.context() as env:
            env.setenv("HOME", str(fake_home))
            env.setenv("USERPROFILE", str(fake_home))
            env.setenv("APPDATA", str(fake_home / "AppData/Roaming"))
            env.setenv("LOCALAPPDATA", str(fake_home / "AppData/Local"))
            env.setenv("CODEX_HOME", str(fake_home / ".codex"))
            for key, value in extra_env.items():
                env.setenv(key, value)
            env.setattr(runner, "agent_retry_status", spy_retry_status)
            env.setattr(production_retry, "agent_retry_status", spy_retry_status)
            outcome, calls = _replay(CASES / "hiv", root_dir / "hiv", env)
            hiv_runs.append((outcome, calls, list(seen_fingerprints)))

        with monkeypatch.context() as env:
            env.setenv("HOME", str(fake_home))
            env.setenv("USERPROFILE", str(fake_home))
            env.setenv("APPDATA", str(fake_home / "AppData/Roaming"))
            env.setenv("LOCALAPPDATA", str(fake_home / "AppData/Local"))
            env.setenv("CODEX_HOME", str(fake_home / ".codex"))
            for key, value in extra_env.items():
                env.setenv(key, value)
            dispatch_runs.append(_replay(CASES / "diagnosis-needs-asset", root_dir / "diag", env))

    assert hiv_runs[0] == hiv_runs[1]
    assert any(step == "storyboard_design" for step, _ in hiv_runs[0][2])
    assert dispatch_runs[0] == dispatch_runs[1]
