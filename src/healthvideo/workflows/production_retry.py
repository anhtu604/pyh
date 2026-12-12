"""Classify production failures and bound automatic retries per input fingerprint."""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.failures import MAX_FILE_LOCK_FAILURES
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
)
from healthvideo.workflows import holds, incidents

MAX_TRANSIENT_ATTEMPTS = 3
TRANSIENT_BACKOFF_SECONDS: dict[int, int] = {
    1: 120,
    2: 600,
}
_SECRET_ENV_KEYS = (
    "VIBI_API_KEY",
    "ELEVENLABS_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "YOUTUBE_API_KEY",
    "NCBI_API_KEY",
)
_WINDOWS_TRANSIENT_UNLINK_ERRORS = frozenset({5, 32, 33})
_CODE_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_SKIP_CODE_WALK_DIRS = frozenset({
    "__pycache__", ".git", "node_modules", ".venv", "venv", "dist", "build",
    "out", ".pytest_cache", ".ruff_cache",
})



def _effective_fingerprint(record: dict) -> str:
    return record.get("scoped_fingerprint") or record["fingerprint"]


def anchor_legacy_fingerprints(path: Path, data: dict) -> None:
    """Preserve old holds on import and compare against a station-scoped baseline thereafter."""
    from healthvideo.storage.project_layout import resolve_project_layout
    from healthvideo.workflows.decision import _brief

    slug = path.parent.name
    root = path.parents[3]
    project = root / "projects" / slug
    if not (project / "project.yaml").is_file():
        return
    try:
        brief = _brief(root, slug)
        layout = resolve_project_layout(project)
        agents = data.get("agents")
        if isinstance(agents, dict) and isinstance(agents.get("steps"), dict):
            for step, record in agents["steps"].items():
                if (step in _AGENT_INPUTS and isinstance(record, dict) and record.get("fingerprint")
                        and record.get("revision") in {None, layout.manifest.active_revision}):
                    record["scoped_fingerprint"] = agent_fingerprint(root, project, step, brief)
        resume = data.get("model_resume")
        if isinstance(resume, dict) and resume.get("step") in _AGENT_INPUTS and resume.get("fingerprint"):
            resume["scoped_fingerprint"] = agent_fingerprint(root, project, resume["step"], brief)
        production = data.get("production")
        if isinstance(production, dict) and production.get("fingerprint") and "incident" not in production:
            production["scoped_fingerprint"] = production_fingerprint(root, project, layout.manifest.state)
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
        # Keep the original data available for diagnosis when inputs cannot be read.
        pass


def _is_transient_production_error(error: Exception) -> bool:
    return incidents.classify_exception(error, revision="", station="produce").klass == "transient"


def _retryable_os_error(error: OSError) -> bool:
    return (getattr(error, "winerror", None) in _WINDOWS_TRANSIENT_UNLINK_ERRORS
            or isinstance(error, (BlockingIOError, ConnectionError, TimeoutError)))


def _unlink_with_retry(path: Path) -> None:
    for delay in (0.0, 0.01, 0.03, 0.08):
        if delay:
            time.sleep(delay)
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in _WINDOWS_TRANSIENT_UNLINK_ERRORS:
                raise
    path.unlink(missing_ok=True)


def _now() -> datetime:
    return datetime.now(UTC)


def _retry_path(root: Path, slug: str) -> Path:
    return holds.path_for(root, slug)


def _hash_path(path: Path, *, cacheable: bool) -> str:
    if not cacheable:
        return sha256_file(path)
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _CODE_HASH_CACHE.get(key)
    if cached is None:
        cached = sha256_file(path)
        _CODE_HASH_CACHE[key] = cached
    return cached


def _hash_cached_entry(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _CODE_HASH_CACHE.get(key)
    if cached is None:
        try:
            cached = sha256_file(path)
        except OSError:
            return None
        _CODE_HASH_CACHE[key] = cached
    return cached


_CODE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "profiles": (".yaml",),
    "tools": (".py",),
    "video/src": (".ts", ".tsx"),
}


# Paths relative to src/healthvideo. Each station owns the code it actually runs.
STATION_MODULES = {
    "research": ("workflows/expert.py", "workflows/evidence.py"),
    "draft": ("workflows/draft.py",),
    "revise_medical": ("workflows/draft.py", "workflows/expert.py"),
    "script_review": ("workflows/script_review.py", "workflows/review_budget.py"),
    "storyboard_design": (
        "workflows/storyboard_design.py", "workflows/storyboard_parts.py",
        "domain/storyboard.py", "domain/asset_manifest.py",
    ),
    "voice_prep": ("workflows/voice_prep.py",),
    "shorts_plan": ("workflows/shorts_plan.py",),
    "visual_review": ("workflows/visual_review.py", "workflows/review_budget.py"),
    "posts": ("workflows/package.py",),
    "produce": (
        "workflows/produce.py", "workflows/long_form.py", "workflows/factory_deps.py",
        "workflows/visual_assets.py", "render/input.py", "domain/asset_manifest.py",
    ),
    "product_review": ("workflows/product_review.py", "workflows/review_budget.py"),
    "revise_product": ("workflows/product_review.py", "render/input.py"),
    "revise_production": ("workflows/produce.py", "render/input.py"),
}


def station_code_paths(station: str, *, include_agent_inputs: bool) -> tuple[str, ...]:
    paths = tuple("src/healthvideo/" + path for path in STATION_MODULES.get(station, ()))
    if station == "produce":
        paths += ("profiles/voice.yaml", "video/src/Root.tsx")
    if include_agent_inputs:
        paths += (f"src/healthvideo/prompts/{station}.md",)
        if station in {"draft", "revise_medical", "script_review"}:
            paths += ("src/healthvideo/prompts/style_examples.vi.md",
                      "src/healthvideo/prompts/ai_writing_signs.vi.md")
    return paths


def _collect_code_hashes(
    files: dict[str, Any], root: Path, project_dir: Path, *,
    include_agent_inputs: bool, station: str = "produce",
) -> None:
    code_root = Path(__file__).resolve().parents[3]
    for name in station_code_paths(station, include_agent_inputs=include_agent_inputs):
        for base in dict.fromkeys((root, code_root)):
            digest = _hash_cached_entry(base / name)
            if digest is not None:
                files[name] = digest
                break

    if include_agent_inputs and station in _AGENT_INPUTS:
        for base in dict.fromkeys((root, code_root)):
            profile = base / "profiles/company.yaml"
            if profile.is_file():
                files["profiles/company.yaml"] = _company_digest(profile, station)
                break


def _company_digest(path: Path, station: str) -> str:
    from healthvideo.company import FIXER_ROLE, load_company

    try:
        company = load_company(path)
        role = company.scope_role_for_step(station)
        fingerprints = [role.model_dump(mode="json"), [slot.model_dump(mode="json") for slot in company.chain(role.id)]]
        if FIXER_ROLE in company.roles and station in {
            "draft", "storyboard_design", "revise_medical", "revise_product", "revise_production",
            "shorts_plan", "voice_prep",
        }:
            fingerprints.extend([company.fixer_role().model_dump(mode="json"),
                                 [slot.model_dump(mode="json") for slot in company.chain(FIXER_ROLE)]])
        return canonical_json_hash(fingerprints)
    except (ValueError, KeyError, TypeError, yaml.YAMLError):
        return sha256_file(path)


def production_fingerprint(root: Path, project_dir: Path, state: WorkflowState) -> str:
    """Ignore generated audio/renders/logs; retry validation only after an input fix."""
    paths = {project_dir / "project.yaml"}
    for folder in ("script", "storyboard", "evidence", "explainer", "assets", "posts"):
        paths.update((project_dir / "revisions").glob(f"*/{folder}/**/*.yaml"))
    paths.update((project_dir / "revisions").glob("*/assets/**/*"))
    for relative in (
        "reviews/visual-review.yaml",
        "reviews/visual/candidates.yaml",
        "reviews/medical-approval.yaml",
        "reviews/changes/*requested.yaml",
    ):
        paths.update((project_dir / "revisions").glob(f"*/{relative}"))
    files: dict[str, str] = {}
    for path in sorted(paths):
        if not path.is_file():
            continue
        resolved = path.resolve()
        files[path.relative_to(project_dir).as_posix()] = _hash_path(resolved, cacheable=False)
    _collect_code_hashes(files, root, project_dir, include_agent_inputs=False)
    guidance = root / "topics/logs" / project_dir.name / "leader-guidance.yaml"
    if guidance.is_file():
        resolved = guidance.resolve()
        files["leader-guidance.yaml"] = _hash_path(resolved, cacheable=False)
    return canonical_json_hash({"state": state.value, "files": files})


def _sanitize_reason(error: BaseException) -> str:
    text = " ".join(f"{type(error).__name__}: {error}".split())
    for env_key in _SECRET_ENV_KEYS:
        secret = os.environ.get(env_key, "").strip()
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(
        r"(?i)\b(xi-api-key|api[_-]?key|token|secret|password|authorization|pin)\s*([:=])\s*\S+",
        r"\1\2[REDACTED]",
        text,
    )
    return text or type(error).__name__


def _read_retry_yaml(path: Path) -> dict[str, Any]:
    """Retry short file locks, preserving OSError if still unavailable.

    Never mistake unreadable metadata for corrupt metadata, or reset its budget.
    The runner can try again on its next scan; no paid work runs without a read.
    """
    for attempt, delay in enumerate((0.0, 0.01, 0.03, 0.08, 0.15)):
        if delay:
            time.sleep(delay)
        try:
            return read_yaml(path)
        except OSError as error:
            if not _retryable_os_error(error) or attempt == 4:
                raise
    raise AssertionError('unreachable')


def _read_retry_record(path: Path) -> dict[str, Any] | None:
    try:
        data = holds.read(path.with_name(holds.FILE), "production")
        if data is None:
            return None
        fingerprint = data.get("fingerprint")
        kind = data.get("kind")
        attempts = data.get("attempts")
        reason = data.get("reason")
        retry_after = data.get("retry_after")
    except OSError as error:
        if _retryable_os_error(error):
            raise
        raise ValueError(f"Invalid production retry record in {path}") from error
    except (ValueError, TypeError, AttributeError, yaml.YAMLError) as error:
        raise ValueError(
            f"Invalid production retry record in {path}; restore or remove it before retrying"
        ) from error
    if (
        type(fingerprint) is not str
        or not fingerprint.strip()
        or kind not in {"validation", "transient"}
        or type(attempts) is not int
        or attempts < 1
        or type(reason) is not str
        or not reason.strip()
    ):
        raise ValueError(
            f"Invalid production retry record in {path}; restore or remove it before retrying"
        )
    if retry_after is not None:
        if type(retry_after) is not str:
            raise ValueError(
                f"Invalid production retry record in {path}; restore or remove it before retrying"
            )
        try:
            parsed = datetime.fromisoformat(retry_after)
        except ValueError as error:
            raise ValueError(
                f"Invalid production retry record in {path}; restore or remove it before retrying"
            ) from error
        if parsed.tzinfo is None:
            raise ValueError(
                f"Invalid production retry record in {path}; restore or remove it before retrying"
            )
    if (kind == "transient" and "incident" not in data
            and attempts < MAX_TRANSIENT_ATTEMPTS and retry_after is None):
        raise ValueError(
            f"Invalid production retry record in {path}; restore or remove it before retrying"
        )
    if "incident" in data:
        try:
            incident = incidents.incident_from_data(data["incident"])
            if incident.key() != fingerprint or not isinstance(data.get("observed_hash"), str):
                raise ValueError("incident key or observed hash does not match")
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Invalid production incident in {path}") from error
    return {
        "fingerprint": fingerprint,
        "kind": kind,
        "attempts": attempts,
        "reason": reason,
        "retry_after": retry_after,
        **{key: data[key] for key in ("incident", "observed_hash", "scoped_fingerprint") if key in data},
    }


def production_incident(root: Path, slug: str, *, project_dir: Path | None = None) -> incidents.Incident | None:
    path = _retry_path(root, slug)
    record = _read_retry_record(path) or {}
    if "incident" not in record:
        return None
    failure = incidents.incident_from_data(record["incident"])
    if (project_dir is not None and failure.klass != "code_defect"
            and not incidents.production_ticket_retry_pending(root, slug, failure.key())):
        current = _target_hash(project_dir, failure)
        if current != record["observed_hash"]:
            return replace(failure, input_hash=current)
    return failure


def _revision(project_dir: Path) -> str:
    path = project_dir / "project.yaml"
    manifest = read_yaml(path) if path.is_file() else {}
    current = manifest.get("active_revision", manifest.get("revision", "001"))
    revision = f"{current:03d}" if type(current) is int else str(current)
    if not re.fullmatch(r"\d{3}", revision):
        raise ValueError("Invalid active_revision for production retry")
    return revision


def legacy_render_target(detail: str) -> incidents.Target | None:
    """Compatibility for the offline replay tool reading unstructured historical logs."""
    legacy = incidents.legacy_incident(detail)
    return legacy.target if legacy.code == "r5.presentation" and legacy.target.file else None


def _target_hash(project_dir: Path, incident: incidents.Incident) -> str:
    revision = project_dir / "revisions" / incident.revision
    target = incident.target
    if target.file and not target.file.startswith(("src/", "tools/", "video/", "renders/")):
        path = (revision / target.file).resolve()
        if path.is_relative_to(revision.resolve()) and path.is_file():
            if (target.scene or target.shot or target.clip or target.field) and path.suffix == ".yaml":
                try:
                    data = read_yaml(path)
                    for collection, ident in (("scenes", target.scene), ("shots", target.shot),
                                              ("clips", target.clip)):
                        if ident and isinstance(data, dict):
                            rows = data.get(collection) or []
                            data = next((row for row in rows if isinstance(row, dict)
                                         and row.get("id") == ident), data)
                    if target.field:
                        field = data
                        for part in re.findall(r"[^.\[\]]+", target.field):
                            if isinstance(field, dict) and part in field:
                                field = field[part]
                            elif (isinstance(field, list) and part.isascii() and part.isdecimal()
                                  and int(part) < len(field)):
                                field = field[int(part)]
                            else:
                                break
                        else:
                            data = field
                    return canonical_json_hash(data)
                except (ValueError, TypeError, yaml.YAMLError):
                    pass  # Invalid YAML is itself an input; hash its bytes until repaired.
            return sha256_file(path)
        return ""
    # Legacy errors without a target can depend on the active production package.
    paths = (path for folder in ("script", "storyboard", "assets", "posts", "evidence", "explainer")
             for path in (revision / folder).rglob("*")
             if path.is_file() and path.resolve().is_relative_to(revision.resolve()))
    return canonical_json_hash({path.relative_to(revision).as_posix(): sha256_file(path) for path in paths})


def _production_status(root: Path, project_dir: Path, state: WorkflowState, *,
                       now: datetime | None = None) -> dict[str, Any]:
    """Return whether production may run without making any network calls."""
    path = _retry_path(root, project_dir.name)
    record = _read_retry_record(path)
    if record is None:
        return {
            "allowed": True,
            "kind": None,
            "attempts": 0,
            "reason": None,
            "retry_after": None,
        }
    if "incident" in record:
        incident = incidents.incident_from_data(record["incident"])
        if incident.revision == _revision(project_dir):
            if incident.code in {"needs_asset.visual_exhausted", "needs_new_visual.exhausted"}:
                from healthvideo.workflows import visual_review

                rev = project_dir / "revisions" / incident.revision
                if (rev / visual_review.CANDIDATES).is_file() and not visual_review.has_exhausted_assets(rev):
                    return {"allowed": True, "kind": None, "attempts": 0, "reason": None, "retry_after": None}
            current_hash = _target_hash(project_dir, incident)
            changed = (incident.klass != "code_defect" and current_hash != record["observed_hash"]
                       and not incidents.production_ticket_retry_pending(root, project_dir.name, incident.key()))
            current = replace(incident, input_hash=current_hash) if changed else incident
            decision = incidents.preview_decision(root, project_dir.name, current, now=now or _now(),
                                                  production_dispatch=True)
            allowed = decision.action == "run"
            return {"allowed": allowed, "kind": record["kind"],
                    "attempts": 0 if allowed and changed else record["attempts"],
                    "reason": record["reason"],
                    "retry_after": decision.retry_at.isoformat() if decision.retry_at else None}
        return {"allowed": True, "kind": None, "attempts": 0, "reason": None, "retry_after": None}
    current_fp = production_fingerprint(root, project_dir, state)
    if _effective_fingerprint(record) != current_fp:
        return {
            "allowed": True,
            "kind": None,
            "attempts": 0,
            "reason": None,
            "retry_after": None,
        }
    if record["kind"] == "validation" or record["attempts"] >= MAX_TRANSIENT_ATTEMPTS:
        return {
            "allowed": False,
            "kind": record["kind"],
            "attempts": record["attempts"],
            "reason": record["reason"],
            "retry_after": None,
        }
    retry_after_dt = datetime.fromisoformat(record["retry_after"])
    return {
        "allowed": (now or _now()) >= retry_after_dt,
        "kind": "transient",
        "attempts": record["attempts"],
        "reason": record["reason"],
        "retry_after": record["retry_after"],
    }


def retry_status(root: Path, project_dir: Path, state: WorkflowState) -> dict[str, Any]:
    """Compatibility view for explicit production retry operations."""
    return _production_status(root, project_dir, state)


def record_failure(
    root: Path, project_dir: Path, state: WorkflowState, error: Exception
) -> None:
    """Persist validation hold or bounded transient retry metadata atomically."""
    path = _retry_path(root, project_dir.name)
    existing = _read_retry_record(path)
    incident = incidents.exception_incident(error, revision=_revision(project_dir), station="produce")
    observed = _target_hash(project_dir, incident)
    if not incident.input_hash:
        incident = replace(incident, input_hash=observed)
    fingerprint = incident.key()
    kind: Literal["validation", "transient"] = (
        "transient" if incident.klass == "transient" else "validation"
    )
    if (
        existing is not None
        and existing["fingerprint"] == fingerprint
        and existing["kind"] == kind
    ):
        attempts = existing["attempts"] + 1
    else:
        attempts = 1
    now = _now()
    incidents._record_attempt_at(root, project_dir.name, incident, "failed", now)
    decision = incidents.preview_decision(root, project_dir.name, incident, now=now)
    from healthvideo.workflows.gate_review import presentation_warning_only

    # The repair worker owns unexpected failures once the runner has published the hold.
    if (
        decision.action == "ticket"
        and not incident.code.startswith("unclassified.")
        and not presentation_warning_only(incident)
    ):
        incidents.open_ticket(root, project_dir.name, incident, cause=incident.message or incident.code)
    holds.set_section(
        path, "production",
        {
            "fingerprint": fingerprint,
            "kind": kind,
            "attempts": attempts,
            "reason": _sanitize_reason(error),
            "retry_after": decision.retry_at.isoformat() if decision.retry_at else None,
            "incident": {**asdict(incident), "evidence": list(incident.evidence)},
            "observed_hash": observed,
        },
    )


def clear_retry(root: Path, slug: str) -> None:
    """Remove only the production retry record, preserving unrelated block notes."""
    path = _retry_path(root, slug)
    if path.parent.is_dir():
        holds.set_section(path, "production", None)


# Agent budgets are independent of the existing production budget. Only a clearly
# classified transient CLI failure can spend another automatic attempt.
_AGENT_FAILURE_KINDS = {"transient", "validation", "configuration", "agent_error"}
_AGENT_INPUTS = {
    "research": ("script/questions.yaml", "script/script.yaml"),
    "draft": ("evidence/**", "explainer/**", "script/questions.yaml", "reviews/script-review-log.yaml"),
    "storyboard_design": ("script/script.yaml", "script/outline.yaml", "explainer/**", "evidence/**"),
    "voice_prep": ("script/script.yaml",),
    "revise_medical": ("evidence/**", "explainer/**", "script/questions.yaml"),
    "script_review": ("script/**", "storyboard/**", "evidence/**", "explainer/**", "assets/*.yaml"),
    "posts": ("script/**", "storyboard/**", "evidence/**"),
    "shorts_plan": ("script/**", "storyboard/**", "evidence/**"),
    "visual_review": ("storyboard/**", "assets/*.yaml", "reviews/visual/candidates.yaml",
                      "posts/shorts-plan.yaml"),
    "produce": ("script/**", "storyboard/**", "evidence/**", "explainer/**", "assets/**", "posts/**",
                "reviews/visual-review.yaml", "reviews/medical-approval.yaml"),
    "product_review": ("script/**", "storyboard/**", "posts/**", "renders/render-manifest.json",
                       "renders/scene-timing.json", "renders/render-input.json", "reviews/video-qa.json"),
    "revise_product": ("script/**", "storyboard/**", "evidence/**", "explainer/**",
                       "reviews/product-review-log.yaml", "renders/render-input*.json"),
    # The shorts plan is checked, not written, by revise_production: a repair by shorts_producer
    # is a new input (PYH-001 2026-12-12 looped on the same-input rule).
    "revise_production": ("script/**", "evidence/**", "explainer/**", "posts/shorts-plan.yaml"),
}


def agent_fingerprint(root: Path, project_dir: Path, step: str, prompt: str) -> str:
    """Hash consumed inputs, excluding the step's own mutable output and logs.

    A research retry must not receive a fresh budget for writing a partial ledger;
    similarly a writer's partial script is an output, not a new writing brief.
    Questions are normalized because the expert writes their answer in that file.
    """
    manifest = project_dir / "project.yaml"
    revision = str(read_yaml(manifest).get("active_revision", "001")) if manifest.exists() else "001"
    if not re.fullmatch(r"\d{3}", revision):
        raise ValueError("Invalid active_revision for agent retry fingerprint")
    revision_dir = project_dir / "revisions" / revision
    paths: set[Path] = set()
    for pattern in _AGENT_INPUTS.get(step, ()):
        # pathlib's terminal ** matches directories; append * to include all files.
        paths.update(revision_dir.glob(pattern + "/*" if pattern.endswith("/**") else pattern))
    for pattern in ("reviews/**/*rejected*.yaml", "reviews/**/*reopened*.yaml",
                    "reviews/changes/*requested.yaml", "workflow.yaml"):
        paths.update(revision_dir.glob(pattern))
    files: dict[str, Any] = {}
    for path in sorted(paths):
        if not path.is_file():
            continue
        if path == revision_dir / "script/questions.yaml" and step in {"research", "draft", "revise_medical"}:
            data = read_yaml(path)
            questions = data.get("questions", [])
            if not isinstance(questions, list) or not all(isinstance(q, dict) for q in questions):
                raise ValueError("Invalid writer questions for agent retry fingerprint")
            if step == "research":
                questions = [{key: value for key, value in question.items()
                              if key not in {"answer", "claim_ids"}} for question in questions]
            else:
                questions = [question for question in questions if str(question.get("answer") or "").strip()]
            # An absent questions file and no consumed questions are equivalent.
            if questions:
                files[path.relative_to(revision_dir).as_posix()] = questions
        elif path == revision_dir / "workflow.yaml":
            reason = read_yaml(path).get("reason")
            if reason:
                files[path.relative_to(revision_dir).as_posix()] = {"reason": reason}
        elif path in {revision_dir / "reviews/product-review-log.yaml",
                      revision_dir / "reviews/script-review-log.yaml"}:
            rounds = read_yaml(path).get("rounds", [])
            if not isinstance(rounds, list) or not all(isinstance(item, dict) for item in rounds):
                raise ValueError("Invalid product review history for agent retry fingerprint")
            if rounds:
                files[path.relative_to(revision_dir).as_posix()] = {key: value for key, value in rounds[-1].items()
                                             if key != "fix_attempted"}
        else:
            files[path.relative_to(revision_dir).as_posix()] = _hash_path(path, cacheable=False)
    _collect_code_hashes(files, root, project_dir, include_agent_inputs=True, station=step)
    guidance = root / "topics/logs" / project_dir.name / "leader-guidance.yaml"
    if guidance.is_file():
        resolved = guidance.resolve()
        files["leader-guidance.yaml"] = _hash_path(resolved, cacheable=False)
    return canonical_json_hash({"step": step, "revision": revision, "prompt": prompt, "files": files})


def _agent_path(root: Path, slug: str) -> Path:
    return holds.path_for(root, slug)


def _agent_records(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = holds.read(path.with_name(holds.FILE), "agents")
        return _validate_agent_records(data)
    except OSError as exc:
        if _retryable_os_error(exc):
            raise
        raise ValueError(f"Invalid retry record in {path}") from exc
    except (ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        raise ValueError(f"Invalid agent retry record in {path}; restore or remove it before retrying") from exc


def _validate_agent_records(data) -> dict[str, dict[str, Any]]:
    if data is None:
        return {}
    steps = data["steps"]
    if data.get("version") != 1 or not isinstance(steps, dict):
        raise ValueError("invalid agent retry schema")
    for step, record in steps.items():
        if step not in _AGENT_INPUTS or not isinstance(record, dict):
            raise ValueError("invalid agent retry step")
        if (not isinstance(record.get("fingerprint"), str) or not record["fingerprint"]
                or record.get("kind") not in _AGENT_FAILURE_KINDS
                or type(record.get("attempts")) is not int or record["attempts"] < 1
                or not isinstance(record.get("reason"), str) or not record["reason"]):
            raise ValueError("invalid agent retry record")
        consecutive = record.get("consecutive_failures", 1)
        if type(consecutive) is not int or consecutive < 1:
            raise ValueError("invalid consecutive failure count")
        deadline = record.get("retry_after")
        if deadline is not None and (not isinstance(deadline, str)
                                     or datetime.fromisoformat(deadline).tzinfo is None):
            raise ValueError("invalid agent retry deadline")
        if (record["kind"] == "transient" and record["attempts"] < MAX_TRANSIENT_ATTEMPTS
                and deadline is None):
            raise ValueError("missing agent retry deadline")
        if "incident" in record:
            incidents.incident_from_data(record["incident"])
    return steps


def agent_records(root: Path, slug: str) -> dict[str, dict[str, Any]]:
    return _agent_records(_agent_path(root, slug))


def agent_retry_status(root: Path, project_dir: Path, step: str, fingerprint: str, *,
                       now: datetime | None = None) -> dict[str, Any]:
    """Read a persisted budget before invoking a paid agent; corrupt records hold."""
    records = _agent_records(_agent_path(root, project_dir.name))
    record = records.get(step)
    if record is None or _effective_fingerprint(record) != fingerprint:
        return {"allowed": True, "kind": None, "attempts": 0, "reason": None, "retry_after": None}
    allowed = (record["kind"] == "transient" and record["attempts"] < MAX_TRANSIENT_ATTEMPTS
               and (now or _now()) >= datetime.fromisoformat(record["retry_after"]))
    if not allowed:
        if ("incident" in record
                and incidents.ticket_retry_pending(
                    root, project_dir.name, incidents.incident_from_data(record["incident"])
                )):
            allowed = True
        else:
            rev = record.get("revision") or (record.get("incident") or {}).get("revision")
            if not rev and (project_dir / "project.yaml").is_file():
                try:
                    rev = _revision(project_dir)
                except ValueError:
                    rev = None
            if rev and incidents.station_ticket_retry_pending(root, project_dir.name, str(rev), step):
                allowed = True
    return {**record, "allowed": allowed}


def record_agent_failure(root: Path, project_dir: Path, step: str, fingerprint: str,
                         kind: str | None, error: Exception, *,
                         observed_fingerprint: str | None = None,
                         failure: incidents.Incident | None = None) -> None:
    path = _agent_path(root, project_dir.name)
    with holds.edit(path) as ledger:
        records = _validate_agent_records(ledger.get("agents"))
        previous = records.get(step)
        attempts = (previous["attempts"] if previous and _effective_fingerprint(previous) == fingerprint else 0) + 1
        reason = _sanitize_reason(error)
        from healthvideo.workflows.external_revision import external_revision_id

        revision = external_revision_id(project_dir)
        failure = failure or incidents.exception_incident(
            error, revision=revision or _revision(project_dir), station=step, input_hash=fingerprint,
        )
        previous_key = (incidents.incident_from_data(previous["incident"]).key()
                        if previous and "incident" in previous else None)
        consecutive = (previous.get("consecutive_failures", 1)
                       if previous and _effective_fingerprint(previous) == fingerprint
                       and previous_key == failure.key() else 0) + 1
        kind = kind if kind in _AGENT_FAILURE_KINDS else "agent_error"
        if failure.code == "agent.file_contention" and consecutive >= MAX_FILE_LOCK_FAILURES:
            kind = "configuration"
            failure = replace(failure, klass="code_defect")
        deadline = None
        if kind == "transient" and attempts < MAX_TRANSIENT_ATTEMPTS:
            deadline = (_now() + timedelta(seconds=TRANSIENT_BACKOFF_SECONDS[attempts])).isoformat()
        records[step] = {"fingerprint": observed_fingerprint or fingerprint, "kind": kind, "attempts": attempts,
                         "reason": reason, "retry_after": deadline, "consecutive_failures": consecutive,
                         "incident": asdict(failure)}
        if revision is not None:
            records[step]['revision'] = revision
        ledger["agents"] = {"version": 1, "steps": records}


def outstanding_agent_retry(root: Path, project_dir: Path,
                            brief_context: str, *, now: datetime | None = None) -> tuple[str, dict[str, Any]] | None:
    """Guard a failed step before its partial outputs can select a different role."""
    for step in _agent_records(_agent_path(root, project_dir.name)):
        fingerprint = agent_fingerprint(root, project_dir, step, brief_context)
        status = agent_retry_status(root, project_dir, step, fingerprint, now=now)
        if status["kind"] is not None:
            return step, status
    return None


def _model_resume_path(root: Path, slug: str) -> Path:
    return holds.path_for(root, slug)


def model_resume_step(root: Path, project_dir: Path, brief_context: str) -> str | None:
    """Bind quota resumption to the original task without spending a retry."""
    path = _model_resume_path(root, project_dir.name)
    try:
        data = holds.read(path, "model_resume")
        if data is None:
            return None
        step, fingerprint = data["step"], data["fingerprint"]
        if (data.get("version") != 1 or step not in _AGENT_INPUTS
                or not isinstance(fingerprint, str) or not fingerprint):
            raise ValueError("invalid model resumption")
    except OSError as exc:
        if _retryable_os_error(exc):
            raise
        raise ValueError(f"Invalid retry record in {path}") from exc
    except (ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        raise ValueError(f"Invalid model resume record in {path}; restore or remove it before retrying") from exc
    if agent_fingerprint(root, project_dir, step, brief_context) != _effective_fingerprint(data):
        return None
    return step


def record_model_resume(root: Path, project_dir: Path, step: str, brief_context: str, *,
                        until: datetime | None = None) -> None:
    """Observe quota-attempt writes while keeping an existing budget unchanged."""
    model_resume_step(root, project_dir, brief_context)  # corrupt metadata always fails closed
    fingerprint = agent_fingerprint(root, project_dir, step, brief_context)
    path = _agent_path(root, project_dir.name)
    with holds.edit(path) as ledger:
        records = _validate_agent_records(ledger.get("agents"))
        if step in records:
            records[step]["fingerprint"] = fingerprint
            records[step].pop("scoped_fingerprint", None)
        ledger["model_resume"] = {"version": 1, "step": step, "fingerprint": fingerprint}
        if until is not None:
            ledger["model_until"] = until.isoformat()


def clear_model_resume(root: Path, slug: str) -> None:
    path = _model_resume_path(root, slug)
    if path.parent.is_dir():
        with holds.edit(path) as ledger:
            ledger.pop("model_resume", None)
            ledger.pop("model_until", None)


def clear_agent_retry(root: Path, slug: str, step: str) -> None:
    path = _agent_path(root, slug)
    if path.parent.is_dir():
        with holds.edit(path) as ledger:
            records = _validate_agent_records(ledger.get("agents"))
            records.pop(step, None)
            if records:
                ledger["agents"] = {"version": 1, "steps": records}
            else:
                ledger.pop("agents", None)


def retry_deadlines(root: Path, slug: str, *, reported_blocked: bool = False) -> list[datetime]:
    """Wake at the effective deadline or retain a retry hint for the scan that just failed."""
    from healthvideo.workflows.decision import next_action

    try:
        action = next_action(root, slug)
        if action.retry and action.until:
            return [action.until]
        if reported_blocked and action.kind == "run":
            now = _now()
            records = [*agent_records(root, slug).values(), _read_retry_record(_retry_path(root, slug)) or {}]
            return [moment for record in records if record.get("retry_after")
                    and (moment := datetime.fromisoformat(record["retry_after"])) > now]
    except (OSError, ValueError):
        return []
    return []
